"""Match Impact targets to saved definitions and record what a lookup learns about each one."""

import sqlite3
from collections import defaultdict

import msgspec

from dokimos.core.endpoints import declared_page_route
from dokimos.core.endpoints import matches as endpoint_matches
from dokimos.core.sanitize import describe_rule, shown
from dokimos.store import navigation
from dokimos.store.codemap_store import _base
from dokimos.store.codemap_store import _impact_edges as edges

# Each takes the summary limit and _base.SEARCH_ONLY_JSON first.
_MATCH_ALL_SQL = (
    "SELECT node_id,kind,name,repo_id,rel_path,line,"
    "CASE WHEN kind='resolver' THEN coalesce(length(attrs),0) NOT BETWEEN 1 AND ? END "
    "FROM code_nodes WHERE kind NOT IN (SELECT value FROM json_each(?))"
)
_IN_LIST = " IN (SELECT value FROM json_each(?))"
_MATCH_NAME_SQL = _MATCH_ALL_SQL + " AND name COLLATE NOCASE" + _IN_LIST
_MATCH_PATH_SQL = _MATCH_ALL_SQL + " AND rel_path" + _IN_LIST
_MATCH_REPO_PATH_SQL = _MATCH_ALL_SQL + " AND repo_id=? AND rel_path=?"
_MATCH_ID_SQL = _MATCH_ALL_SQL + " AND node_id" + _IN_LIST
_DEFINITIONS = frozenset({"store", "value", "symbol", "component", "function"})

type _Row = tuple[int, str, str, str, str, int, int | None]


def label(kind: str, name: str) -> str:
    if kind == "guard":
        return describe_rule("", "guard", name)
    return declared_page_route(name) if kind == "route" else name


class Matches:
    """The definitions named by the targets, plus the label of every definition read since.

    A route names its Page, never a row filed by its old name (test_named_id_route_joins_browser_knowledge).
    """

    def __init__(self, conn: sqlite3.Connection, targets: list[str]) -> None:
        routes = {navigation.mapped_route(conn, x) if x.startswith("/") else x for x in targets}
        self.targets = targets
        self.names = {x for x in routes if x is not None}
        self.cur = conn.cursor()
        self.cur.row_factory = None
        self.lower = {s.lower() for s in self.names}
        self.labels, self.anchors = (dict[int, str]() for _ in range(2))
        # Each start node's earliest target, for ranked targets.
        self.order: dict[int, int] = {}
        self.first = {x.lower(): i for i, x in reversed(list(enumerate(targets)))}
        self.notes = {navigation.AMBIGUOUS_PAGE} if None in routes else set[str]()
        self.start, self.components, self.operations, self.hidden = (set[int]() for _ in range(4))
        self.unavailable, self.endpoints, self.competing = (set[int]() for _ in range(3))
        self._match()

    def _named(self) -> list[_Row]:
        params = (_base.MAX_SUMMARY, _base.SEARCH_ONLY_JSON)
        if all(s.isascii() for s in self.lower):
            names = msgspec.json.encode(sorted(self.lower)).decode()
            rows = self.cur.execute(_MATCH_NAME_SQL, (*params, names)).fetchall()
        else:
            rows = [r for r in self.cur.execute(_MATCH_ALL_SQL, params) if r[2].lower() in self.lower]
        helpers = {r[2].lower() for r in rows if r[1] == "function"}
        exact = helpers.intersection(r[2].lower() for r in rows if r[2] in self.names)
        return [r for r in rows if r[2] in self.names or r[2].lower() not in exact]

    def _in_files(self) -> list[_Row]:
        params = (_base.MAX_SUMMARY, _base.SEARCH_ONLY_JSON)
        paths = [x for x in self.names if not x.startswith("/")]
        rows: list[_Row] = []
        if plain := [x for x in paths if ":" not in x]:
            rows += self.cur.execute(_MATCH_PATH_SQL, (*params, msgspec.json.encode(plain).decode()))
        for path in paths:
            if ":" in path:
                rows += self.cur.execute(_MATCH_REPO_PATH_SQL, (*params, *path.split(":", 1)))
        return rows

    def _match_endpoints(self) -> None:
        if not (paths := [x for x in self.targets if x.startswith("/")]):
            return
        for node, name, prefix in self.cur.execute(
            """SELECT node_id,name,
               CASE WHEN length(attrs) BETWEEN 1 AND ? THEN json_extract(attrs,'$.owner') END
               FROM code_nodes WHERE kind='api'""",
            (_base.MAX_SUMMARY,),
        ):
            if any(endpoint_matches(name, x) or prefix and endpoint_matches(prefix, x) for x in paths):
                self.endpoints.add(node)
                self.start.add(node)
                self.labels[node] = name

    def _match(self) -> None:
        definitions: dict[str, set[int]] = defaultdict(set)
        rows = [*self._named(), *self._in_files()]
        self._match_endpoints()
        for node, kind, name, repo, path, line, missing in dict.fromkeys(rows):
            self._record(node, kind, name, missing)
            low, file = name.lower(), f"{repo}:{path}"
            if low in self.lower and kind in _DEFINITIONS:
                definitions[low].add(node)
                self.anchors[node] = shown(f"{file}:{line}")
            if low in self.lower or path in self.names or file in self.names:
                self.start.add(node)
                keys = (low, path.lower(), file.lower())
                self.order[node] = min(self.first.get(k, len(self.targets)) for k in keys)
        self.notes |= edges.possible_inputs(self.cur, self.hidden)
        self.competing = {i for group in definitions.values() if len(group) > 1 for i in group}
        for node in self.competing:
            self.labels[node] += f" ({self.anchors[node]})"

    def _record(self, node: int, kind: str, name: str, missing: int | None) -> None:
        if missing:
            self.unavailable.add(node)
        if node not in self.competing:
            self.labels[node] = label(kind, name)
        if kind == "function":
            self.hidden.add(node)
        elif kind == "component":
            self.components.add(node)
        elif kind == "operation":
            self.operations.add(node)

    def hydrate(self, nodes: set[int] | None = None) -> None:
        """Read the label of each new node, or of every node."""
        params = (_base.MAX_SUMMARY, _base.SEARCH_ONLY_JSON)
        if nodes is None:
            rows = self.cur.execute(_MATCH_ALL_SQL, params)
        elif missing := nodes - self.labels.keys():
            rows = self.cur.execute(_MATCH_ID_SQL, (*params, _base.ids(missing)))
        else:
            return
        for node, kind, name, *_, unreadable in rows:
            self._record(node, kind, name, unreadable)
