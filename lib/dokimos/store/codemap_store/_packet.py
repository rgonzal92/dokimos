"""Read ranked Pages, keyword matches and reviewed evidence from a validated Workspace."""

import sqlite3
from collections.abc import Callable, Iterable
from functools import partial
from itertools import chain

import msgspec

from dokimos.core.config import WorkspaceConfig
from dokimos.core.obligations import TicketTerms
from dokimos.core.sanitize import cap_lines, shown
from dokimos.store import db, navigation
from dokimos.store.codemap_store import _base, _batch, _graph, _queries
from dokimos.store.codemap_store._evidence import GENERATION, Entry, read_entries
from dokimos.store.codemap_store._impact import ImpactSearch, SearchState
from dokimos.store.codemap_store._impact_scope import Scope
from dokimos.store.codemap_store._pages import Impact, ImpactedPage, Window, page_components
from dokimos.store.codemap_store._sources import excluded_alias_followup, source_notice


class IncompatibleMap(ValueError):
    """The saved map cannot be read with this Workspace."""


def _keyword_matches(conn: sqlite3.Connection, query: str, limit: int = 12) -> tuple[list[str], bool]:
    """Files with the best-ranked matching name or UI Text first."""
    sql = """SELECT repo_id||':'||rel_path FROM code_fts JOIN code_nodes ON node_id=code_fts.rowid
             WHERE code_fts MATCH ? AND kind!='unresolved'
             GROUP BY repo_id,rel_path ORDER BY min(rank) LIMIT ?"""
    files = [r[0] for r in conn.execute(sql, (query, limit + 1))]
    return files[:limit], len(files) > limit


def _strong_match(conn: sqlite3.Connection, words: tuple[str, ...]) -> str:
    """Promote only a unique leader with at least two matching words on the Page itself."""
    sql = """WITH hits AS MATERIALIZED (
        SELECT term.value word,n.node_id,n.kind,n.repo_id,n.rel_path
        FROM json_each(?) term CROSS JOIN code_fts f JOIN code_nodes n ON n.node_id=f.rowid
        WHERE code_fts MATCH 'name:"'||term.value||'"' AND n.kind IN ('component','ui_text','route')
    ), sites AS (
        SELECT pn.page_id,pn.node_id route,c.node_id component,c.repo_id,c.rel_path
        FROM page_nodes pn JOIN code_edges e ON pn.node_id=e.src AND e.kind='render'
        JOIN code_nodes c ON c.node_id=e.dst
    ), matched AS (
        SELECT page_id,word FROM sites JOIN hits ON hits.node_id IN (route,component)
        UNION SELECT page_id,word FROM sites JOIN hits USING(repo_id,rel_path) WHERE hits.kind='ui_text'
    )
    SELECT route_pattern,count(*) score FROM matched JOIN pages USING(page_id)
    GROUP BY page_id HAVING score>=2 ORDER BY score DESC LIMIT 2"""
    best = conn.execute(sql, (msgspec.json.encode(words),)).fetchall()
    return best[0][0] if best and (len(best) == 1 or best[0][1] > best[1][1]) else ""


def _named_pages(conn: sqlite3.Connection, terms: TicketTerms) -> tuple[dict[str, str], int, set[str]]:
    """Match an entire route, rendered component or distinctive UI phrase, never its router file.

    One word of UI Text counts only when the ticket names it outright and a single Page shows it.
    Return each Page and phrase site, the unresolved count and the literal routes found.
    """
    names = (*terms.explicit, *terms.words)
    paths = {
        name: navigation.mapped_route(conn, name, ignore_case=True) for name in names if name.startswith("/")
    }
    keys = {name.casefold() for name in names if name not in paths}
    routes = sorted({path for path in paths.values() if path})
    if not keys and not routes:
        return {}, len(paths), set()
    sql = """WITH terms AS (SELECT value FROM json_each(?)), explicit AS (SELECT value FROM json_each(?)),
        routes AS (SELECT value FROM json_each(?)),
        words AS (SELECT lower(t.name) FROM pages p JOIN page_nodes pn USING(page_id)
            JOIN code_edges e ON pn.node_id=e.src AND e.kind='render' JOIN code_nodes c ON c.node_id=e.dst
            JOIN code_nodes t ON t.repo_id=c.repo_id AND t.rel_path=c.rel_path AND t.kind='ui_text'
            WHERE instr(t.name,' ')=0 AND lower(t.name) IN explicit
            GROUP BY lower(t.name) HAVING count(DISTINCT p.page_id)=1)
        SELECT DISTINCT p.route_pattern, t.line, t.repo_id, t.rel_path
        FROM pages p LEFT JOIN page_nodes pn USING(page_id)
        LEFT JOIN code_edges e ON pn.node_id=e.src AND e.kind='render'
        LEFT JOIN code_nodes c ON c.node_id=e.dst
        LEFT JOIN code_nodes t ON t.repo_id=c.repo_id AND t.rel_path=c.rel_path AND t.kind='ui_text'
            AND (instr(t.name,' ')>0 AND lower(t.name) IN terms OR lower(t.name) IN words)
        WHERE p.route_pattern IN routes OR (pn.node_id IS NOT NULL AND
            (lower(p.route_pattern) IN terms OR lower(substr(p.route_pattern,2)) IN terms
             OR lower(c.name) IN terms OR t.node_id IS NOT NULL))
        ORDER BY p.route_pattern, t.line"""
    result: dict[str, str] = {}
    explicit = sorted({name.casefold() for name in terms.explicit})
    for route, line, repo, path in conn.execute(
        sql, tuple(map(msgspec.json.encode, (sorted(keys), explicit, routes)))
    ):
        result.setdefault(route, shown(f"{repo}:{path}:{line}") if line else "")
    return result, sum(path not in result for path in paths.values()), result.keys() & set(routes)


class PageLead(msgspec.Struct, frozen=True):
    """An affected Page, where its component is defined, and what led to it.

    `ticket_site` is where the ticket's phrase was found, or "" for a name. `git_reason` is set when Git
    history led to the Page, with how it did when the ticket names the Page too.
    """

    page: ImpactedPage
    component: str = ""
    ticket_site: str | None = None
    git_reason: str | None = None

    @property
    def reason(self) -> str:
        parts = [self.page.reason]
        if self.git_reason is not None:
            parts.insert(0, f"Git lead {self.git_reason}".rstrip())
        if self.ticket_site is not None:
            parts.insert(0, f"phrase lead ({self.ticket_site})" if self.ticket_site else "ticket name")
        return " · ".join(parts)


class PacketPages(msgspec.Struct, frozen=True):
    """What one Context Packet shows from the Source Map."""

    targets: list[str] = []
    leads: tuple[PageLead, ...] = ()
    impact: Impact = Impact()
    prerequisites: tuple[str, ...] = ()
    notice: str = ""
    saved_ms: int | None = None
    notes: tuple[str, ...] = ()
    keyword: bool = False


type _Fit = Callable[[tuple[PageLead, ...], tuple[str, ...]], int]
type _Origins = dict[str, tuple[str | None, str | None]]


def _rank(
    conn: sqlite3.Connection, top: int, fit: _Fit | None, targets: list[str], origins: _Origins, ordered: bool
) -> tuple[PacketPages, ImpactSearch]:
    """`ordered` targets list the most relevant first, and Pages reached from them rank higher."""
    search = SearchState(conn, targets, Window(top), ordered).result()
    sites = page_components(conn, (p.page_id for p in search.pages))
    leads = tuple(
        PageLead(p, sites.get(p.page_id, ""), ticket_site=site, git_reason=git)
        for p in search.pages
        for site, git in [origins.get(p.route_pattern, (None, None))]
    )
    return PacketPages(targets, leads[: fit(leads, search.more)] if fit else leads), search


def tentative_pages(routes: Iterable[str]) -> tuple[str, ...]:
    names = tuple(dict.fromkeys(routes))
    if not names:
        return ()
    preview = ", ".join(cap_lines(shown(route), max_chars=100) for route in names[:5])
    more = f" and {len(names) - 5} more" if len(names) > 5 else ""
    return (f"Note: Tentative Pages not seeded: {preview}{more}.",)


def find_pages(
    conn: sqlite3.Connection,
    targets: list[str],
    terms: TicketTerms,
    *,
    top: int = 10,
    fit: _Fit | None = None,
    inventory: bool = False,
) -> tuple[PacketPages, ImpactSearch]:
    """Find the Pages behind these targets, or behind the ticket's own words, under the caller's snapshot."""
    named, missing, literal = _named_pages(conn, terms) if terms.explicit or terms.words else ({}, 0, set())
    rank = partial(_rank, conn, top, fit)
    found, search = rank(targets, {}, ordered=False)
    notes: tuple[str, ...] = ()
    keyword = False
    if inventory and literal and not targets:
        notes = tentative_pages(route for route in named if route not in literal)
        named = {route: site for route, site in named.items() if route in literal}
    if terms.query and not search.pages and not literal:
        if len(terms.words) > 1 and (strong := _strong_match(conn, terms.words)):
            named.setdefault(strong, "")
        matches, more = _keyword_matches(conn, terms.query)
        if matches:
            targets, keyword = matches, True
            omitted = ("Gap: additional keyword matches omitted",) if more else ()
            label = "Note: " if inventory else ""
            notes = (f"{label}Keyword matches only. Impact is tentative.", *omitted)
            if not named or _graph.words(terms.query) - {"or"} - _graph.words(" ".join(named)):
                nearby, ranked = rank(targets, {}, ordered=True)
                if inventory:
                    routes = chain((page.route_pattern for page in ranked.pages), ranked.more)
                    notes += tentative_pages(route for route in routes if route not in named)
                else:
                    found, search = nearby, ranked
                    shown = {lead.page.route_pattern for lead in found.leads}
                    named = {route: site for route, site in named.items() if route not in shown}
    if named:
        pages = [] if keyword else [lead.page for lead in found.leads]
        git = {p.route_pattern: p.reason if p.route_pattern in named else "" for p in pages}
        origins = {route: (named.get(route), git.get(route)) for route in named | git}
        extra = [] if keyword and (inventory or not search.pages) else targets
        found, search = rank([*named, *extra], origins, ordered=keyword)
    gap = f"Gap: {missing} ticket route{'s' if missing > 1 else ''} unresolved. Run trace." if missing else ""
    return msgspec.structs.replace(found, targets=targets, keyword=keyword, notes=notes, notice=gap), search


def compute_impact(
    conn: sqlite3.Connection,
    cfg: WorkspaceConfig,
    target: str | list[str],
    top: int = 10,
    *,
    after: str | None = None,
) -> Impact:
    if top < 1:
        raise ValueError("Expected a positive page limit")
    generation, _ = _queries.check_workspace(conn, cfg)
    database = conn.execute("PRAGMA database_list").fetchone()[2]
    scope = db.fingerprint(database, cfg.app.base_url, cfg.repos, target, top)
    window = Window(top, scope, generation[:24], after)
    targets = [target] if isinstance(target, str) else target
    impact = Scope(conn, SearchState(conn, targets, window, by_order=False).result(), None, ()).impact()
    gaps = tuple(filter(None, (source_notice(conn, cfg), *impact.gaps)))
    cursors = tuple(window.after(shown) for shown in range(1, len(impact.pages) + 1))
    return msgspec.structs.replace(impact, gaps=gaps, restarted=window.restarted, cursors=cursors)


def read_evidence(
    conn: sqlite3.Connection, cfg: WorkspaceConfig, synced: _batch.SyncResult | None = None
) -> tuple[list[tuple[Entry, str]], str]:
    """Validate the map under the caller's snapshot, then return its declarations and any notice."""
    publication = synced.publication if synced else None
    published = None
    try:
        if publication and publication.generation == db.meta(conn, GENERATION):
            roots, published = publication.roots, publication.active
        else:
            _, roots = _queries.check_workspace(conn, cfg)
    except _base.MapRefreshRequired:
        raise
    except (ValueError, OSError, sqlite3.Error) as exc:
        if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT:
            raise
        raise IncompatibleMap("No compatible saved map") from exc
    try:
        entries, gaps = read_entries(conn, cfg, roots, published=published)
        notice = "Gap: Workspace evidence incomplete. Run trace." if gaps else ""
    except (ValueError, OSError):
        entries, notice = [], "Gap: Workspace evidence unavailable. Declarations unreadable. Run trace."
    return entries, "\n".join(filter(None, (source_notice(conn, cfg), notice)))


def read_packet(
    conn: sqlite3.Connection,
    cfg: WorkspaceConfig,
    targets: list[str],
    *,
    keywords: TicketTerms = TicketTerms(),  # noqa: B008 - frozen value
    synced: _batch.SyncResult | None = None,
    fit: _Fit | None = None,
) -> PacketPages:
    """Read everything one Context Packet shows, under the caller's snapshot.

    `fit` gets the ranked Pages with the routes already left out, and returns how many Pages to keep.
    """
    entries, notice = read_evidence(conn, cfg, synced)
    found, search = find_pages(conn, targets, keywords, fit=fit)
    count = len(found.leads)
    whole = count == len(search.pages) and not search.more
    scope = Scope(conn, search, None if whole else count, cfg.map.permission_helpers)
    impact = scope.impact()
    if None in search.page_nodes and (check := excluded_alias_followup(conn, cfg)):
        impact = msgspec.structs.replace(impact, notes=(check, *impact.notes))
    return msgspec.structs.replace(
        found,
        impact=impact,
        prerequisites=scope.prerequisites(entries),
        notice="\n".join(filter(None, (notice, found.notice))),
        saved_ms=saved_ms(conn),
    )


def saved_ms(conn: sqlite3.Connection) -> int | None:
    stamp: int | None = conn.execute(
        """SELECT max(last_synced_ms) FROM (
               SELECT last_synced_ms FROM indexed_files UNION ALL SELECT last_synced_ms FROM repos
           ) WHERE typeof(last_synced_ms)='integer' AND last_synced_ms BETWEEN 0 AND ?""",
        (_base.MAX_SAVED_MS,),
    ).fetchone()[0]
    return stamp
