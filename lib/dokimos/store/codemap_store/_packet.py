"""Read ranked Pages, keyword matches and reviewed evidence from a validated Workspace."""

import sqlite3
from collections.abc import Callable

import msgspec

from dokimos.core.config import WorkspaceConfig
from dokimos.core.obligations import TicketTerms
from dokimos.core.sanitize import shown
from dokimos.store import db, navigation
from dokimos.store.codemap_store import _base, _batch, _graph, _queries
from dokimos.store.codemap_store._evidence import GENERATION, Entry, read_entries
from dokimos.store.codemap_store._impact import RankedPages
from dokimos.store.codemap_store._pages import Impact, ImpactedPage, Window
from dokimos.store.codemap_store._sources import source_notice


class IncompatibleMap(ValueError):
    """The saved map cannot be read with this Workspace."""


def _keyword_matches(conn: sqlite3.Connection, query: str, limit: int = 12) -> tuple[list[str], bool]:
    """Files with the best-ranked matching name or UI Text first."""
    sql = """SELECT repo_id||':'||rel_path FROM code_fts JOIN code_nodes ON node_id=code_fts.rowid
             WHERE code_fts MATCH ? AND kind!='unresolved'
             GROUP BY repo_id,rel_path ORDER BY min(rank) LIMIT ?"""
    files = [r[0] for r in conn.execute(sql, (query, limit + 1))]
    return files[:limit], len(files) > limit


def _named_pages(conn: sqlite3.Connection, terms: TicketTerms) -> tuple[dict[str, str], int]:
    """Match an entire route, rendered component or distinctive UI phrase, never its router file.

    One word of UI Text counts only when the ticket names it outright and a single Page shows it.
    Return where each Page's phrase was found, or "" for a name, and how many routes matched no Page.
    """
    names = (*terms.explicit, *terms.words)
    paths = {name: navigation.mapped_route(conn, name) for name in names if name.startswith("/")}
    keys = {name.casefold() for name in names if name not in paths}
    keys.update(path.casefold() for path in paths.values() if path)
    if not keys:
        return {}, len(paths)
    sql = """WITH terms AS (SELECT value FROM json_each(?)), explicit AS (SELECT value FROM json_each(?)),
        words AS (SELECT lower(t.name) FROM pages p JOIN page_nodes pn USING(page_id)
            JOIN code_edges e ON pn.node_id=e.src AND e.kind='render' JOIN code_nodes c ON c.node_id=e.dst
            JOIN code_nodes t ON t.repo_id=c.repo_id AND t.rel_path=c.rel_path AND t.kind='ui_text'
            WHERE instr(t.name,' ')=0 AND lower(t.name) IN explicit
            GROUP BY lower(t.name) HAVING count(DISTINCT p.page_id)=1)
        SELECT DISTINCT p.route_pattern, t.line, t.repo_id, t.rel_path
        FROM pages p JOIN page_nodes pn USING(page_id)
        LEFT JOIN code_edges e ON pn.node_id=e.src AND e.kind='render'
        LEFT JOIN code_nodes c ON c.node_id=e.dst
        LEFT JOIN code_nodes t ON t.repo_id=c.repo_id AND t.rel_path=c.rel_path AND t.kind='ui_text'
            AND (instr(t.name,' ')>0 AND lower(t.name) IN terms OR lower(t.name) IN words)
        WHERE lower(p.route_pattern) IN terms OR lower(substr(p.route_pattern,2)) IN terms
            OR lower(c.name) IN terms OR t.node_id IS NOT NULL
        ORDER BY p.route_pattern, t.line"""
    result: dict[str, str] = {}
    explicit = sorted({name.casefold() for name in terms.explicit})
    for route, line, repo, path in conn.execute(sql, (*map(msgspec.json.encode, (sorted(keys), explicit)),)):
        result.setdefault(route, shown(f"{repo}:{path}:{line}") if line else "")
    return result, sum(path not in result for path in paths.values())


type _Fit = Callable[[RankedPages, dict[str, str]], int]


class PageLookup(msgspec.Struct, frozen=True):
    """The Pages a request reaches, of which the caller has room for the first `count`.

    `labels` says what in the ticket or Git history led to a Page.
    """

    targets: list[str]
    ranked: RankedPages
    labels: dict[str, str]
    count: int
    keyword: bool = False
    notes: tuple[str, ...] = ()
    unresolved: str = ""

    @property
    def pages(self) -> tuple[ImpactedPage, ...]:
        return self.ranked.pages[: self.count]


class _Finder:
    """Rank Pages for one request, for as many as `fit` keeps."""

    def __init__(self, conn: sqlite3.Connection, top: int, fit: _Fit | None) -> None:
        self._conn, self._top, self._fit = conn, top, fit

    def rank(self, targets: list[str], labels: dict[str, str], *, by_order: bool = False) -> PageLookup:
        """`by_order` targets list the most relevant first, and Pages reached from them rank higher."""
        ranked = RankedPages(self._conn, targets, Window(self._top), by_order)
        count = self._fit(ranked, labels) if self._fit else len(ranked.pages)
        return PageLookup(targets, ranked, labels, count)

    def with_named(self, found: PageLookup, named: dict[str, str], keyword: bool) -> PageLookup:
        """Rank again from the Pages the ticket names, saying what led to each Page."""
        labels = {}
        if not keyword:
            for page in found.pages:
                reason = f" {page.reason}" if page.route_pattern in named else ""
                labels[page.route_pattern] = f"Git lead{reason} · "
        for route, site in named.items():
            lead = f"phrase lead ({site})" if site else "ticket name"
            labels[route] = f"{lead} · " + labels.get(route, "")
        extra = found.targets if not keyword or found.ranked.pages else []
        return self.rank([*named, *extra], labels, by_order=keyword)


def find_pages(
    conn: sqlite3.Connection,
    targets: list[str],
    terms: TicketTerms,
    *,
    top: int = 10,
    fit: _Fit | None = None,
) -> PageLookup:
    """Find the Pages behind these targets, or behind the ticket's own words, under the caller's snapshot."""
    named, missing = _named_pages(conn, terms) if terms.explicit or terms.words else ({}, 0)
    finder = _Finder(conn, top, fit)
    found = finder.rank(targets, {})
    notes: tuple[str, ...] = ()
    keyword = False
    if terms.query and not found.ranked.pages:
        matches, more = _keyword_matches(conn, terms.query)
        if matches:
            targets, keyword = matches, True
            omitted = ("Gap: additional keyword matches omitted",) if more else ()
            notes = ("Keyword matches only. Impact is tentative.", *omitted)
            found = msgspec.structs.replace(found, targets=targets)
            if not named or _graph.words(terms.query) - {"or"} - _graph.words(" ".join(named)):
                found = finder.rank(targets, {}, by_order=True)
                shown = {p.route_pattern for p in found.pages}
                named = {route: site for route, site in named.items() if route not in shown}
    if named:
        found = finder.with_named(found, named, keyword)
    gap = f"Gap: {missing} ticket route{'s' if missing > 1 else ''} unresolved. Run trace." if missing else ""
    return msgspec.structs.replace(found, targets=targets, keyword=keyword, notes=notes, unresolved=gap)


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
    impact = RankedPages(conn, targets, window, by_order=False).scope().impact()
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


def saved_ms(conn: sqlite3.Connection) -> int | None:
    stamp: int | None = conn.execute(
        """SELECT max(last_synced_ms) FROM (
               SELECT last_synced_ms FROM indexed_files UNION ALL SELECT last_synced_ms FROM repos
           ) WHERE last_synced_ms BETWEEN 0 AND ?""",
        (_base.MAX_SAVED_MS,),
    ).fetchone()[0]
    return stamp
