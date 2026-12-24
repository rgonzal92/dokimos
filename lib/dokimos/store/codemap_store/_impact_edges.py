"""Read resolved helper calls and preserve nested declaration ownership in impact paths."""

import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Set

from dokimos.core.obligations import PARENT_INPUT_GAP
from dokimos.core.sanitize import shown
from dokimos.store.codemap_store import _base

_SHARED_CONSUMERS = 5
SHARED_GAP = (
    f"Gap: shared dependency with at least {_SHARED_CONSUMERS} consumers. Some Pages omitted. Count unknown."
)
Edge = tuple[int, int, str]
BUSINESS = frozenset({"render", "store", "operation", "api", "inner", "call", "event"})
_RESOLVED = """NOT EXISTS (
    SELECT 1 FROM meta m, json_each(m.value,'$.tentative') guess
    WHERE m.key='source:links:'||e.src AND guess.value=e.dst)"""
_READ = """SELECT e.src,e.dst,
    CASE WHEN e.kind IN ('call','event') AND d.kind!='function' THEN 'reference' ELSE e.kind END
    FROM code_edges e JOIN code_nodes d ON d.node_id=e.dst
    WHERE CASE WHEN e.kind IN ('call','event') THEN """
_SELECT = _READ + _RESOLVED + " ELSE d.kind!='function' OR e.kind IN ('inner','reader') END"
_ALL = _SELECT + " ORDER BY e.src,e.dst"
_IN_LIST = " IN (SELECT value FROM json_each(?))"
_FORWARD = _SELECT + " AND e.src" + _IN_LIST
_BACK = _SELECT + " AND e.dst" + _IN_LIST
_BACKWARD = {
    False: _BACK,
    True: _BACK + " AND e.kind IN ('render','store','operation','api','inner','call','event')",
}
_LIMIT = 10
_CALLERS = """SELECT n.node_id FROM code_nodes n NOT INDEXED
    WHERE n.node_id IN (SELECT value FROM json_each(?)) AND n.kind='function'
    AND EXISTS (SELECT 1 FROM code_edges e WHERE e.dst=n.node_id AND e.kind IN ('call','event') AND """
_COMMON = _CALLERS + _RESOLVED + " GROUP BY e.src LIMIT 1 OFFSET ?)"
_INPUT = """SELECT p.name,p.repo_id,p.rel_path,h.name,
              json_extract(f.value,'$.binding'),json_extract(f.value,'$.line')
       FROM code_edges e JOIN code_nodes p NOT INDEXED ON p.node_id=e.src
       JOIN code_nodes h ON h.node_id=e.dst,
            json_each(p.attrs,'$.effects') f
       WHERE e.dst IN (SELECT value FROM json_each(?)) AND e.kind='call'
         AND p.kind='component' AND length(p.attrs) BETWEEN 1 AND ?
         AND json_extract(f.value,'$.shared_input') AND json_extract(f.value,'$.subject')=h.name AND """
_FIRST_INPUT = _INPUT + _RESOLVED + " ORDER BY p.repo_id,p.rel_path,p.line,f.key LIMIT 2"


def possible_inputs(cur: sqlite3.Cursor, helpers: set[int]) -> set[str]:
    if not helpers:
        return set()
    rows = cur.execute(_FIRST_INPUT, (_base.ids(helpers), _base.MAX_SUMMARY)).fetchall()
    if not rows:
        return set()
    parent, repo, path, helper, binding, line = rows[0]
    anchor = shown(f"{repo}:{path}:{line}")
    notes = {f"Possible input {shown(binding)} from {shown(helper)} in {shown(parent)} ({anchor})"}
    if len(rows) > 1:
        notes.add(PARENT_INPUT_GAP)
    return notes


def reader_path(links: dict[int, _base.Links], steps: tuple[int, ...], tier: int) -> str:
    if tier == 1 and len(steps) >= 2 and (facts := links.get(steps[0])):
        return facts.readers.get(steps[1], "")
    return ""


class Walk:
    def __init__(self, cur: sqlite3.Cursor, start: set[int]) -> None:
        self.cur = cur
        self.sources = set(start)
        self.touched = set(start)
        self.edges: set[Edge] = set()
        self.checked = set(start)
        self.blocked: set[int] = set()
        self.downstream: dict[int, set[int]] = defaultdict(set)
        self.upstream: dict[int, set[int]] = defaultdict(set)

    def check(self, nodes: set[int]) -> None:
        if unknown := nodes - self.checked:
            self.checked.update(unknown)
            rows = self.cur.execute(_COMMON, (_base.ids(unknown), _LIMIT))
            self.blocked.update(node for (node,) in rows)

    def fetch(
        self,
        seeds: set[int],
        cap: int | None,
        *,
        reverse: bool = False,
        business: bool = False,
        hops: int = 7,
    ) -> list[Edge] | None:
        visited = set(seeds)
        frontier = seeds
        added: list[Edge] = []
        sql = _BACKWARD[business] if reverse else _FORWARD
        for _ in range(hops):
            self.check(frontier)
            if not (active := frontier - self.blocked):
                break
            if not reverse:
                self.sources.update(active)
            frontier = set()
            for edge in self.cur.execute(sql, (_base.ids(active),)):
                if edge not in self.edges:
                    self.edges.add(edge)
                    added.append(edge)
                node = edge[0] if reverse else edge[1]
                self.touched.add(node)
                if node not in visited:
                    visited.add(node)
                    frontier.add(node)
                if cap is not None and len(self.touched) > cap:
                    return None
        self.check(frontier)
        return added

    def allowed(self, rows: Iterable[Edge]) -> Iterable[Edge]:
        for src, dst, kind in rows:
            if dst in self.blocked:
                self.downstream[src].add(dst)
            elif src in self.blocked:
                self.upstream[dst].add(src)
            else:
                yield src, dst, kind

    def all_edges(self, helpers: set[int]) -> list[Edge]:
        self.check(helpers)
        rows = self.cur.execute(_ALL)
        return list(self.allowed(rows)) if self.blocked else rows.fetchall()

    def gaps(self, roots: Iterable[int], targets: Iterable[int], labels: dict[int, str]) -> Iterable[str]:
        for ids, links in ((roots, self.downstream), (targets, self.upstream)):
            for node in ids:
                for helper in links.get(node, ()):
                    yield f"Gap: {labels[helper]} has more than {_LIMIT} callers. Remaining unknown."


def shared_paths(
    pages: list[sqlite3.Row],
    business: dict[int, list[int]],
    rev_forward_keys: Set[int],
    forward: dict[int, tuple[int, ...]],
    overflow: set[int],
) -> tuple[dict[int, dict[int, tuple[int, ...]]], set[int]]:
    candidates: dict[int, list[tuple[int, int, tuple[int, ...]]]] = defaultdict(list)
    for page in pages:
        root = page["node_id"]
        if root not in rev_forward_keys:
            continue
        paths = _base.paths_from(business, {root}, allowed=rev_forward_keys, overflow=overflow)
        for hit, path in paths.items():
            if hit in forward:
                candidates[hit].append((root, page["page_id"], path))

    shared: dict[int, dict[int, tuple[int, ...]]] = defaultdict(dict)
    capped = set()
    for hit, routes in candidates.items():
        common = len({page_id for _, page_id, _ in routes}) >= _SHARED_CONSUMERS
        for root, page_id, path in routes:
            if len(path) + len(forward[hit]) > 8:
                continue
            if common:
                capped.add(page_id)
            else:
                shared[root][hit] = path
    return shared, capped
