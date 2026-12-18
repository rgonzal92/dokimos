"""Read resolved helper calls and preserve nested declaration ownership in impact paths."""

import sqlite3
from collections import defaultdict
from collections.abc import Iterable

from dokimos.store import codemap_store as store

Edge = tuple[int, int, str]
BUSINESS = frozenset({"render", "store", "operation", "api", "inner", "call", "event"})
_RESOLVED = """NOT EXISTS (
    SELECT 1 FROM meta m, json_each(m.value,'$.tentative') guess
    WHERE m.key='source:links:'||e.src AND guess.value=e.dst)"""
_READ = """SELECT e.src,e.dst,
    CASE WHEN e.kind IN ('call','event') AND d.kind!='function' THEN 'reference' ELSE e.kind END
    FROM code_edges e JOIN code_nodes d ON d.node_id=e.dst
    WHERE CASE WHEN e.kind IN ('call','event') THEN """
_SELECT = _READ + _RESOLVED + " ELSE d.kind!='function' OR e.kind='inner' END"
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
            rows = self.cur.execute(_COMMON, (store._ids(unknown), _LIMIT))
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
            for edge in self.cur.execute(sql, (store._ids(active),)):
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
                    yield f"Gap: {labels[helper]} has more than {_LIMIT} callers. Check it directly."
