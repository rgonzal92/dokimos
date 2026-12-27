"""Find Pages and definitions by route, name or words. SourceGraph hands these lookups to Trace."""

import re
import sqlite3
from collections.abc import Callable, Iterator, Sequence
from typing import Any

import msgspec

from dokimos.store import db
from dokimos.store.codemap_store import _base

_ROOTS = "SELECT DISTINCT node_id FROM pages JOIN page_nodes USING(page_id) WHERE route_pattern"
_NAMES = msgspec.json.Decoder(list[str])


class TraceQueries:
    """Read-only lookups in one saved map. `check` stops a long read by raising."""

    def __init__(self, conn: sqlite3.Connection, check: Callable[[], None]) -> None:
        self._conn, self._check = conn, check
        self._guards: dict[int, dict[str, int]] = {}

    def _rows(self, sql: str, params: tuple[object, ...]) -> Iterator[Any]:
        for idx, row in enumerate(db.tuple_cursor(self._conn).execute(sql, params)):
            if idx & 127 == 0:
                self._check()
            yield row

    def route_roots(self, route: str) -> set[int]:
        """Up to 101 declarations of exactly this route."""
        return {r[0] for r in self._conn.execute(_ROOTS + "=? LIMIT 101", (route,))}

    def sample_roots(self, path: str, route: str) -> set[int]:
        """Up to 101 declarations of the path, of its mapped route or of a route it was a sample of."""
        sql = """ IN (SELECT route_pattern FROM route_samples WHERE sample_path=?
                      UNION ALL SELECT ? UNION ALL SELECT ?) LIMIT 101"""
        return {r[0] for r in self._conn.execute(_ROOTS + sql, (path, path, route))}

    def pages(self, limit: int) -> list[tuple[str, int]]:
        """Saved routes and their Page IDs, declared or not."""
        sql = "SELECT route_pattern,page_id FROM pages ORDER BY route_pattern LIMIT ?"
        return db.tuple_cursor(self._conn).execute(sql, (limit,)).fetchall()

    def endpoints(self, path: str) -> list[int]:
        found = _base.matching_endpoints(db.tuple_cursor(self._conn), [path], check=self._check)
        return [node for node, _ in found]

    def definitions_named(self, name: str, kinds: Sequence[str], limit: int) -> set[int]:
        # Punctuation and Unicode names may not produce a searchable token.
        sql = "SELECT n.node_id FROM code_nodes n WHERE "
        if re.fullmatch(r"[A-Za-z0-9]+", name):
            sql = """SELECT n.node_id FROM code_fts JOIN code_nodes n ON n.node_id=code_fts.rowid
                     WHERE code_fts MATCH 'name:"' || ?1 || '"' AND """
        sql += "n.name=?1 AND n.kind IN (SELECT value FROM json_each(?2)) LIMIT ?3"
        params = name, msgspec.json.encode(kinds).decode(), limit
        return {r[0] for r in self._conn.execute(sql, params)}

    def matching_components(self, query: str) -> Iterator[tuple[int, str, str, str]]:
        """The ID, source, path and name of each component a full-text query finds."""
        sql = """SELECT n.node_id,n.repo_id,n.rel_path,n.name
                 FROM code_fts JOIN code_nodes n ON n.node_id=code_fts.rowid
                 WHERE code_fts MATCH ? AND n.kind='component'"""
        return self._rows(sql, (query,))

    def matching_definitions(self, query: str) -> Iterator[tuple[int, str, str, str, str, list[str]]]:
        """The ID, source, path, kind, name and aliases of each definition a full-text query finds."""
        sql = """SELECT n.node_id,n.repo_id,n.rel_path,n.kind,n.name,
                        CASE WHEN instr(n.attrs,'"aliases"')>0 AND length(n.attrs) BETWEEN 1 AND ?
                             THEN json_extract(n.attrs,'$.aliases') END
                 FROM code_fts JOIN code_nodes n ON n.node_id=code_fts.rowid
                 WHERE code_fts MATCH ? AND n.kind NOT IN (SELECT value FROM json_each(?))"""
        for *found, aliases in self._rows(sql, (_base.MAX_SUMMARY, query, _base.UNLINKED_JSON)):
            node, repo, path, kind, name = found
            yield node, repo, path, kind, name, _NAMES.decode(aliases) if aliases else []

    def controls(self, limit: int) -> Iterator[tuple[str, str, str | None, str | None]]:
        """The route, intent, test ID and accessible name of each Intent Locator."""
        sql = """SELECT route_pattern,intent,test_id,aria_name FROM pages p
            CROSS JOIN locator_cache l ON l.page_id=p.page_id ORDER BY route_pattern,intent LIMIT ?"""
        return db.tuple_cursor(self._conn).execute(sql, (limit,))

    def unresolved_files(self, nodes: set[int]) -> list[tuple[str, str]]:
        """Up to nine files that define these nodes and hold a reference no file matched."""
        sql = """SELECT DISTINCT w.repo_id,w.rel_path FROM code_nodes n
            JOIN code_nodes w ON w.repo_id=n.repo_id AND w.rel_path=n.rel_path AND w.kind='unresolved'
            WHERE n.node_id IN (SELECT value FROM json_each(?)) LIMIT 9"""
        return db.tuple_cursor(self._conn).execute(sql, (_base.ids(nodes),)).fetchall()

    def guard_lines(self, node: int) -> dict[str, int]:
        """Saved condition text and source line of each `if` inside one definition."""
        sql = """SELECT n.name, min(n.line) FROM code_edges e JOIN code_nodes n ON n.node_id=e.dst
            WHERE e.src=? AND e.kind='guard' GROUP BY n.name"""
        if node not in self._guards:
            self._guards[node] = dict(self._conn.execute(sql, (node,)))
        return self._guards[node]
