"""Rank Pages by directed paths and shared business dependencies inside the Source Map store."""

import sqlite3
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping

import msgspec

from dokimos.core.models import Symbol
from dokimos.core.sanitize import shown
from dokimos.store.codemap_store import _base
from dokimos.store.codemap_store import _impact_edges as edges
from dokimos.store.codemap_store._impact_match import Definition, LinkFacts, Matches, Summaries
from dokimos.store.codemap_store._pages import ImpactedPage, Rank, Window
from dokimos.store.navigation import SAVED_PAGE_WITHOUT_ROOT

_WIDE_LIMIT = 1000
_DIRECT_MAX_HOPS = 16
_DIRECT_NODE_LIMIT = 8000
_Graph = defaultdict[int, list[int]]


def _stopped(reason: str) -> str:
    return f"Gap: partial: {reason}. Paths remaining unknown. Try a focused Find or Trace."


def _link_sources(rows: Iterable[edges.Edge], roots: set[int]) -> set[int]:
    graph: _Graph = defaultdict(list)
    for src, dst, _ in rows:
        graph[src].append(dst)
    return set(_base.reachable(graph, roots, max_hops=_DIRECT_MAX_HOPS))


class StepHint(msgspec.Struct, frozen=True):
    """What the search learned about one definition on a path.

    Each target is a definition it leads to, with the marker and name to show. `declared` means it is the
    only declaration of a requested route.
    """

    marker: str
    targets: tuple[tuple[int, str, str], ...]
    hops: int | None
    named: bool
    endpoint: bool
    declared: bool


class ImpactSearch(msgspec.Struct, frozen=True):
    """The Pages a change can reach, best first, and the code paths that connect them.

    `page_nodes` holds the declaration of each Page, if known.
    """

    pages: tuple[ImpactedPage, ...]
    page_nodes: tuple[int | None, ...]
    direct_routes: frozenset[str]
    more: tuple[str, ...]
    gaps: tuple[str, ...]
    notes: tuple[str, ...]
    visited: int
    graph: Mapping[int, list[int]]
    reachable: Mapping[int, tuple[int, ...]]
    hints: Mapping[int, StepHint]
    root_nodes: Mapping[int, Definition]
    root_symbols: Mapping[int, Symbol]


class SearchState:
    """The working state of one search."""

    def __init__(self, conn: sqlite3.Connection, targets: list[str], window: Window, by_order: bool) -> None:
        self.found = Matches(conn, targets)
        page_sql = "SELECT p.*,pn.node_id FROM pages p LEFT JOIN page_nodes pn USING(page_id)"
        self._rows = conn.execute(page_sql).fetchall()
        self.links = LinkFacts(conn, self.found)
        self.summaries = Summaries(self.found.cur)
        self.graph, self._renders, self._business = (_Graph(list) for _ in range(3))
        self._rev_graph, self._rev_business = (_Graph(list) for _ in range(2))
        self.reasons, self.annotated = (dict[int, str]() for _ in range(2))
        self.reachable: dict[int, tuple[int, ...]] = {}
        self.primary: dict[int, tuple[int, ...]] = {}
        self.chosen: list[sqlite3.Row] = []
        self._direct_routes = frozenset[str]()
        self.capped: set[int] = set()
        self._overflow, self._direct_overflow = (set[int]() for _ in range(2))
        named = [p for p in self._rows if p["route_pattern"] in self.found.names]
        self.roots = {p["node_id"]: p["page_id"] for p in named if p["node_id"]}
        self.declarations = Counter(self.roots.values())
        more: list[str] = []
        if self.found.start or named:
            # A record URL reaches its declared route through the Page, not by the route's written name.
            self.found.start.update(self.roots)
            more = self._search(window, by_order)
        else:
            self.links.note_aliases(self.links.aliases)
        self.more = tuple(dict.fromkeys(more))

    def result(self) -> ImpactSearch:
        found, why = self.found, self.reasons
        pages = tuple(
            ImpactedPage(
                p["page_id"], p["route_pattern"], p["churn_30d"], p["frame_chain"] or "", why[p["page_id"]]
            )
            for p in self.chosen
        )
        gaps = tuple(
            f"Gap: {shown(p['route_pattern'])}. {SAVED_PAGE_WITHOUT_ROOT}"
            for p in self.chosen
            if p["node_id"] is None
        )
        return ImpactSearch(
            pages=pages,
            page_nodes=tuple(p["node_id"] for p in self.chosen),
            direct_routes=self._direct_routes,
            more=self.more,
            gaps=(*gaps, edges.SHARED_GAP) if self.capped else gaps,
            notes=tuple(sorted(found.notes)),
            visited=len(found.labels),
            graph=self.graph,
            reachable=self.reachable,
            hints={n: self._hint(n, path) for n, path in self.reachable.items() if n not in found.hidden},
            root_nodes=self.summaries.nodes,
            root_symbols=self.summaries.symbols,
        )

    def _hint(self, node: int, path: tuple[int, ...]) -> StepHint:
        found, markers, primary = self.found, self.links.markers, self.primary.get(node)
        links = [n for n in self.graph.get(node, ()) if n not in found.hidden]
        return StepHint(
            marker=self.annotated.get(node, markers(primary or path)),
            targets=tuple((n, markers((node, n)), found.labels[n]) for n in links),
            hops=len(primary) if primary else None,
            named=node in found.anchors,
            endpoint=node in found.endpoints,
            declared=node in self.roots and self.declarations[self.roots[node]] == 1,
        )

    def _search(self, window: Window, by_order: bool) -> list[str]:
        walk = edges.Walk(self.found.cur, self.found.start)
        wide = not self._read_nearby(walk)
        rows = self._read_edges(walk, wide)
        self.found.hidden.difference_update(self.found.start)
        self._index(rows)
        self._measure()
        ranked = self._rank(by_order)
        self._direct_routes = frozenset(row[4] for row in ranked if row[0] < 2)
        more, related, relevant = self._choose(window, ranked)
        if not wide and (extra := related - self.found.start) and (added := walk.fetch(extra, cap=None)):
            self.found.hydrate({n for src, dst, _ in added for n in (src, dst)})
            self.links.load(walk.sources, hydrate=True)
            self._index(sorted(walk.allowed(added)), resort=True)
        self.reachable = _base.paths_from(self.graph, related, overflow=self._overflow)
        self._note(walk, relevant | self.reachable.keys())
        self.summaries.load(self.roots)
        for node, page in self.roots.items():
            self.reasons[page] = self._exact(node, page)
        return more

    def _read_nearby(self, walk: edges.Walk) -> bool:
        """Read the links around the targets, or return False when there are too many."""
        start = self.found.start
        if walk.fetch(start, _WIDE_LIMIT) is None:
            return False
        business: _Graph = defaultdict(list)
        for src, dst, kind in walk.edges:
            if kind in edges.BUSINESS:
                business[src].append(dst)
        shared = {n for n in _base.reachable(business, start) if n not in start}
        if walk.fetch(start, _WIDE_LIMIT, reverse=True, hops=_DIRECT_MAX_HOPS + 1) is None:
            return False
        return not shared or walk.fetch(shared, _WIDE_LIMIT, reverse=True, business=True) is not None

    def _read_edges(self, walk: edges.Walk, wide: bool) -> list[edges.Edge]:
        """Return the usable links and load the facts about each source."""
        found, sources = self.found, walk.sources
        roots = {p["node_id"] for p in self._rows if p["node_id"]} if self.links.saved else set()
        if wide:
            found.hydrate()
            rows = walk.all_edges(found.hidden)
            sources = _link_sources(rows, found.start | roots) | found.operations
        else:
            if self.links.saved:
                sources.update(_link_sources(walk.edges, roots & walk.touched))
                resolvers = found.cur.execute(
                    """SELECT DISTINCT src FROM code_edges
                       WHERE dst IN (SELECT value FROM json_each(?)) AND kind='resolver'""",
                    (_base.ids(found.start),),
                )
                operations = {src for (src,) in resolvers}
                sources.update(operations)
                walk.touched.update(operations)
            found.hydrate(walk.touched)
            rows = sorted(walk.allowed(walk.edges))
        self.links.load(sources, hydrate=not wide)
        return rows

    def _index(self, rows: list[edges.Edge], *, resort: bool = False) -> None:
        selected = self.links.selected
        for src, dst, kind in rows:
            if kind in {"call", "event"}:
                self.found.hidden.discard(dst)
            if kind == "resolver" and src in selected and dst not in selected[src]:
                continue
            self.graph[src].append(dst)
            self._rev_graph[dst].append(src)
            if kind == "render" and not self.links.tentative(src, dst):
                self._renders[src].append(dst)
            if kind in edges.BUSINESS:
                self._business[src].append(dst)
                if src not in self.found.start:
                    self._rev_business[dst].append(src)
        for src in {src for src, _, _ in rows} & self.graph.keys() if resort else ():
            self.graph[src].sort()

    def _measure(self) -> None:
        """Find the shortest paths that lead to the targets, directly and through shared code."""
        start, overflow = self.found.start, self._overflow
        self._forward = _base.paths_from(self._business, start, overflow=overflow)
        self.primary = _base.paths_from(self._renders, set(self.roots), overflow=overflow)
        self._callers = _base.reachable(
            self._rev_graph,
            start,
            overflow=self._direct_overflow,
            max_hops=_DIRECT_MAX_HOPS,
            node_limit=_DIRECT_NODE_LIMIT,
        )
        self._sharers = _base.reachable(self._rev_business, self._forward.keys() - start, overflow=overflow)
        self._shared, self.capped = edges.shared_paths(
            self._rows, self._business, self._sharers, self._forward, overflow
        )

    def _choices(self, page: sqlite3.Row) -> list[tuple[int, int, tuple[int, ...], int]]:
        root = page["node_id"]
        paths = (
            _base.paths_from(
                self.graph,
                {root},
                allowed=self._callers,
                overflow=self._direct_overflow,
                max_hops=_DIRECT_MAX_HOPS,
            )
            if root in self._callers
            else {}
        )
        choices = [(1, len(paths[hit]) - 1, paths[hit], hit) for hit in self.found.start & paths.keys()]
        if page["route_pattern"] in self.found.names:
            choices.append((0, 0, (root,) if root else (), root))
        for hit, path in self._shared.get(root, {}).items():
            choices.append((2, len(path) + len(self._forward[hit]) - 2, path, hit))
        return choices

    def _rank(self, by_order: bool) -> list[Rank]:
        order, ranked = self.found.order, []
        for i, page in enumerate(self._rows):
            if not (choices := self._choices(page)):
                continue
            tier, length, steps, via = min(choices)
            # A Page reaching more of the leading ranked targets comes first.
            score: float = 0
            if by_order:
                hits = {order[hit] for kind, _, _, hit in choices if kind == 1 and hit in order}
                score = -sum(1 / (1 + place) for place in hits)
            shared = page["node_id"] in self._shared
            priority = length, not (shared and edges.reader_path(self.links.facts, steps, tier))
            ranked.append((tier, score, priority, -page["churn_30d"], page["route_pattern"], i, steps, via))
        return sorted(ranked)

    def _names(self, nodes: Iterable[int]) -> list[str]:
        return [self.found.labels[n] for n in nodes if n not in self.found.hidden]

    def _choose(self, window: Window, ranked: list[Rank]) -> tuple[list[str], set[int], set[int]]:
        """Keep the top Pages. Return the other routes, the code to expand and every node on a path."""
        related, relevant = set(self.found.start), set(self.found.start)
        more: list[str] = []
        for tier, _, _, _, route, i, steps, via in window.remaining(ranked, self._rows, self.capped):
            page = self._rows[i]["page_id"]
            self.capped.discard(page)
            if page in self.reasons:
                continue
            if len(self.chosen) == window.top:
                more.append(route)
                continue
            self.chosen.append(self._rows[i])
            reason = (
                ("exact route" if steps else "saved route (no source declaration)")
                if not tier
                else edges.reader_path(self.links.facts, steps, tier)
                or " → ".join(self._names(steps[1:]))
                or route
            )
            other = self._forward[via] if tier == 2 else ()
            if tier == 2:
                reason = f"shared {reason} ← {' ← '.join(self._names(reversed(other[:-1])))}"
            prefix = self.links.markers(steps, other)
            relevant.update(steps, other)
            self.reasons[page] = prefix + reason
            if prefix and not self.roots:
                self.annotated.update(dict.fromkeys((*steps, *other), prefix))
            if tier == 1:
                related.add(next((n for n in reversed(steps) if n in self.found.components), via))
        return more, related, relevant

    def _note(self, walk: edges.Walk, relevant: set[int]) -> None:
        notes = self.found.notes
        notes.update(walk.gaps(self.reachable, self._callers | self._sharers, self.found.labels))
        notes.update(note for n in relevant for note in self.links.warnings.get(n, ()))
        if self.links.rejected:
            notes.add(_base.UNVERIFIED)
        if -1 in self._direct_overflow:
            notes.add(_stopped(f"reverse search stopped at {_DIRECT_NODE_LIMIT} nodes"))
        elif self._direct_overflow:
            notes.add(_stopped(f"paths deeper than {_DIRECT_MAX_HOPS} links not checked"))
        if self._overflow:
            notes.add(_stopped("paths deeper than 6 links not checked"))

    def _exact(self, node: int, page: int) -> str:
        symbol = self.summaries.symbols.get(node)
        if not symbol:
            return "exact route (declaration unverified)"
        if self.declarations[page] > 1 or symbol.ambiguous:
            return "exact route (multiple declarations)"
        reason = f"exact route ({self.summaries.nodes[node].anchor()})"
        return reason if self._renders.get(node) else reason + " · rendered component unconfirmed"
