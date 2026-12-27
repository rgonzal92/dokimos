"""Rank the Pages behind a lookup, by its targets, the ticket's names and keyword matches."""

import sqlite3
from collections.abc import Iterable, Sequence
from functools import cached_property
from itertools import chain

import msgspec

from dokimos.core.obligations import KEYWORD_GAP, TicketTerms
from dokimos.core.sanitize import cap_lines, shown
from dokimos.store import navigation
from dokimos.store.codemap_store import _graph
from dokimos.store.codemap_store._impact import ImpactSearch, SearchState
from dokimos.store.codemap_store._pages import ImpactedPage, Window, page_components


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
        name: navigation.mapped_route(conn, name, ignore_case=True, literal_only="?" in name or "*" in name)
        for name in names
        if name.startswith("/")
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
    history led to the Page, with how it did when the ticket names the Page too. A Page that only shares
    code with the targets is tentative, not `direct`. `node` holds its declaration, if known.
    """

    page: ImpactedPage
    component: str = ""
    ticket_site: str | None = None
    git_reason: str | None = None
    direct: bool = True
    node: int | None = None

    @property
    def reason(self) -> str:
        parts = [self.page.reason]
        if self.git_reason is not None:
            parts.insert(0, f"Git lead {self.git_reason}".rstrip())
        if self.ticket_site is not None:
            parts.insert(0, f"phrase lead ({self.ticket_site})" if self.ticket_site else "ticket name")
        return " · ".join(filter(None, parts))


class PageRanking(msgspec.Struct, frozen=True):
    """Pages found, best first, and the routes ranked below the page cap."""

    leads: tuple[PageLead, ...] = ()
    more: tuple[str, ...] = ()


class PacketRanking(msgspec.Struct, frozen=True):
    """The Pages a Context Packet can show.

    `first` ranks the targets alone, when the ticket's names then led to `pages`. `named` holds the Pages
    of a keyword ranking that the ticket names too, with where their phrase was found.
    """

    pages: PageRanking = PageRanking()
    first: PageRanking | None = None
    named: dict[str, str] = {}
    keyword: bool = False

    def candidates(self) -> tuple[PageLead, ...]:
        """Every Page a Context Packet might show, including a named one that `pages` ranked too low."""
        ranked = {lead.page.page_id for lead in self.pages.leads}
        first = self.first.leads if self.first else ()
        named = (lead for lead in first if lead.page.route_pattern in self.named)
        return (*self.pages.leads, *(lead for lead in named if lead.page.page_id not in ranked))


class Ranked(msgspec.Struct, frozen=True):
    pages: PageRanking
    search: ImpactSearch


type _Origins = dict[str, tuple[str | None, str | None]]


def tentative_pages(routes: Iterable[str]) -> tuple[str, ...]:
    names = tuple(dict.fromkeys(routes))
    if not names:
        return ()
    preview = ", ".join(cap_lines(shown(route), max_chars=100) for route in names[:5])
    more = f" and {len(names) - 5} more" if len(names) > 5 else ""
    return (f"Note: Tentative Pages not seeded: {preview}{more}.",)


class PageFinder:
    """Find the Pages behind these targets, or behind the ticket's own words, under the caller's snapshot.

    A Context Packet shows keyword matches as leads. An Obligation Inventory only notes them.
    """

    def __init__(self, conn: sqlite3.Connection, targets: list[str], terms: TicketTerms, top: int) -> None:
        self._conn, self._terms, self._top = conn, terms, top
        self._searches: dict[tuple[bool, tuple[str, ...]], Ranked] = {}
        self._named, missing, self._literal = (
            _named_pages(conn, terms) if terms.explicit or terms.words else ({}, 0, set())
        )
        self.notice = (
            f"Gap: {missing} ticket route{'s' if missing > 1 else ''} unresolved. Run trace."
            if missing
            else ""
        )
        self.targets, self.keyword, self._clipped = targets, False, False
        self._first = self._rank(targets)
        if terms.query and not self._first.search.pages and not self._literal:
            if len(terms.words) > 1 and (strong := _strong_match(conn, terms.words)):
                self._named.setdefault(strong, "")
            matches, self._clipped = _keyword_matches(conn, terms.query)
            if matches:
                self.targets, self.keyword = matches, True

    def _rank(self, targets: Sequence[str], origins: _Origins | None = None) -> Ranked:
        """Keyword matches list the most relevant first, and Pages reached from them rank higher."""
        key = self.keyword, tuple(targets)
        if not (found := self._searches.get(key)):
            search = SearchState(self._conn, list(targets), Window(self._top), self.keyword).result()
            sites = page_components(self._conn, (p.page_id for p in search.pages))
            direct = search.direct_routes
            leads = tuple(
                PageLead(p, sites.get(p.page_id, ""), direct=p.route_pattern in direct, node=node)
                for p, node in zip(search.pages, search.page_nodes, strict=True)
            )
            found = self._searches[key] = Ranked(PageRanking(leads, search.more), search)
        if not origins:
            return found
        labelled = tuple(
            msgspec.structs.replace(lead, ticket_site=site, git_reason=git)
            for lead in found.pages.leads
            for site, git in [origins.get(lead.page.route_pattern, (None, None))]
        )
        return msgspec.structs.replace(found, pages=PageRanking(labelled, found.pages.more))

    @cached_property
    def _nearby(self) -> Ranked | None:
        """The Pages behind the keyword matches, when the names leave part of the ticket unexplained."""
        named, words = self._named, _graph.words
        if self.keyword and (not named or words(self._terms.query) - {"or"} - words(" ".join(named))):
            return self._rank(self.targets)
        return None

    def _keyword_notes(self, label: str = "") -> tuple[str, ...]:
        omitted = (KEYWORD_GAP,) if self._clipped else ()
        return (f"{label}Keyword matches only. Impact is tentative.", *omitted) if self.keyword else ()

    def _with_names(self, named: dict[str, str], extra: Sequence[str]) -> Ranked:
        """Rank the named Pages first, and keep what led to each Page."""
        pages = () if self.keyword else self._first.pages.leads
        git = {p.route_pattern: p.reason if p.route_pattern in named else "" for p in (x.page for x in pages)}
        origins = {route: (named.get(route), git.get(route)) for route in named | git}
        return self._rank([*named, *extra], origins)

    def packet(self) -> tuple[PacketRanking, ImpactSearch, tuple[str, ...]]:
        """The Pages, the search behind them and the notes a Context Packet shows."""
        found, nearby = self._nearby or self._first, self._nearby
        near = {lead.page.route_pattern for lead in nearby.pages.leads} if nearby else set[str]()
        named = {route: site for route, site in self._named.items() if route not in near}
        inside = {route: site for route, site in self._named.items() if route in near}
        first = None
        if named:
            first = found.pages
            found = self._with_names(named, self.targets if found.search.pages or not self.keyword else ())
        return PacketRanking(found.pages, first, inside, self.keyword), found.search, self._keyword_notes()

    def inventory(self) -> tuple[Ranked, tuple[str, ...]]:
        """The Pages an Obligation Inventory covers, and its notes on the ones it leaves out."""
        if self._terms == TicketTerms():
            return self._first, ()
        named, found = self._named, self._first
        notes = self._keyword_notes("Note: ")
        if self._literal and not self.targets:
            notes = tentative_pages(route for route in named if route not in self._literal)
            named = {route: site for route, site in named.items() if route in self._literal}
        if near := self._nearby:
            routes = chain((page.route_pattern for page in near.search.pages), near.search.more)
            notes += tentative_pages(route for route in routes if route not in named)
        if named:
            found = self._with_names(named, () if self.keyword else self.targets)
        return found, notes
