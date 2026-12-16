"""Bounded walks through a single committed map. Identity is local to this read."""

import posixpath
import re
import sqlite3
import time
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path

import msgspec

from dokimos.core.config import WorkspaceConfig
from dokimos.core.models import Symbol, package_import
from dokimos.store import db, evidence

FOCUS = {"component", "store", "operation", "symbol", "function"}
EXCLUDED = {"guard", "query_param", "storage_key", "flag", "unresolved"}
FORWARD = """
WITH RECURSIVE walk(id) AS (
 SELECT value FROM json_each(?)
 UNION SELECT e.dst FROM walk JOIN code_edges e ON e.src=walk.id
 WHERE e.kind NOT IN ('guard','flag','storage_key','query_param','import','inner')
 LIMIT ?
)
SELECT id FROM walk
"""
COMPRESSED = FORWARD.replace(
    "SELECT e.dst",
    """SELECT coalesce(
 (SELECT CAST(value AS INTEGER) FROM meta WHERE key='knowledge:jump:' || e.src), e.dst)""",
)
BACKWARD = """
WITH RECURSIVE walk(id) AS (
 SELECT value FROM json_each(?)
 UNION SELECT e.src FROM walk JOIN code_edges e ON e.dst=walk.id
 WHERE e.kind NOT IN ('guard','flag','storage_key','query_param','import','inner')
 LIMIT ?
)
SELECT id FROM walk
"""
RENDER = """
WITH RECURSIVE walk(id) AS (
 SELECT value FROM json_each(?)
 UNION SELECT e.src FROM walk JOIN code_edges e ON e.dst=walk.id WHERE e.kind='render'
 LIMIT ?
)
SELECT id FROM walk
"""


class Partial(Exception):
    """Do not promote a truncated candidate set to a unique match."""


class Node(msgspec.Struct):
    id: int
    repo: str
    path: str
    item: Symbol

    @property
    def key(self) -> str:
        return f"{self.repo}:{self.path}#{self.item.name}"

    @property
    def site(self) -> str:
        return f"{self.repo}:{self.path}:{self.item.line}"


def check_workspace(conn: sqlite3.Connection, cfg: WorkspaceConfig) -> tuple[str, dict[str, Path]]:
    db.validate_map(conn)
    if not cfg.repos:
        raise ValueError("Configure repositories")
    roots = {repo.id: Path(repo.root).expanduser().resolve() for repo in cfg.repos}
    rows = set(conn.execute("SELECT repo_id,root,role FROM repos"))
    if {(repo.id, str(roots[repo.id]), repo.role) for repo in cfg.repos} != {tuple(row) for row in rows}:
        raise ValueError("Repository drift")
    if evidence.meta(conn, "knowledge:inputs") not in ("", evidence.fingerprint(cfg.knowledge)):
        raise ValueError("Knowledge inputs changed")
    if conn.execute("SELECT 1 FROM code_edges LIMIT 1").fetchone():
        indexes = {row[1] for row in conn.execute("PRAGMA index_list(code_edges)")}
        if "reverse_edges" not in indexes or [
            r[2] for r in conn.execute("PRAGMA index_info(reverse_edges)")
        ] != ["dst", "src"]:
            raise ValueError("Missing edge index")
    return evidence.meta(conn, evidence.GENERATION), roots


def ids(values: Iterable[int]) -> str:
    return msgspec.json.encode(list(values)).decode()


class Graph:
    def __init__(self, conn: sqlite3.Connection, cfg: WorkspaceConfig, start: float) -> None:
        self.conn = conn
        self.deadline = start + 0.25
        self.generation, roots = check_workspace(conn, cfg)
        self.offline = any(not p.is_dir() for p in roots.values())
        if self.generation and evidence.meta(conn, "knowledge:revision") != str(evidence.REVISION):
            raise ValueError("Refresh application extraction")
        self.gaps: set[str] = set()
        self.entries = evidence.read_entries(conn, roots, cfg.knowledge, self.gaps)
        self.compress = not self.entries
        self.jumps: dict[int, int] = {}
        if not self.generation:
            self.gaps.add("Legacy source map. Sync for conditions and current citations.")
        if evidence.meta(conn, "knowledge:gaps") not in ("", "[]"):
            self.gaps.add("Missing or stale evidence input. Check declarations.")
        self.nodes: dict[int, Node] = {}
        self.out: dict[int, list[tuple[str, int]]] = defaultdict(list)
        self.parents: dict[int, list[tuple[str, int]]] = defaultdict(list)
        self.loaded: set[int] = set()
        self.count = 0
        self.contested: set[int] = set()
        self.tentative: set[tuple[int, str, int]] = set()
        self.alternatives: dict[int, set[int]] = defaultdict(set)
        self.unmatched: dict[int, set[str]] = defaultdict(set)

    def check(self) -> None:
        if time.monotonic() > self.deadline:
            raise Partial

    def get(self, keys: Iterable[int]) -> None:
        missing = set(keys) - self.nodes.keys()
        if not missing:
            return
        if len(missing) + len(self.nodes) > 8000:
            raise Partial
        for idx, repo, path, kind, name, data in self.conn.execute(
            """
            SELECT node_id,repo_id,rel_path,kind,name,CASE WHEN length(attrs)<=65536 THEN attrs END
            FROM code_nodes WHERE node_id IN (SELECT value FROM json_each(?))""",
            (ids(missing),),
        ):
            if not data:
                raise Partial
            item = msgspec.json.decode(data, type=Symbol)
            if (item.name, item.kind) != (name, kind) or item.kind in EXCLUDED:
                raise ValueError("Invalid node")
            self.nodes[idx] = Node(idx, repo, path, item)
        if missing - self.nodes.keys():
            raise ValueError("Missing node")
        self.check()

    def neighbors(self, keys: set[int], fast: bool) -> None:
        sources = keys - self.loaded
        if not sources:
            return
        self.get(sources)
        if fast:
            self.jumps.update(
                self.conn.execute(
                    """
                SELECT value.key_id, CAST(m.value AS INTEGER)
                FROM (SELECT value AS key_id FROM json_each(?)) value
                JOIN meta m ON m.key='knowledge:jump:' || value.key_id""",
                    (ids(sources),),
                )
            )
        raw: dict[int, dict[str, set[int]]] = defaultdict(lambda: defaultdict(set))
        for src, dst, kind in self.conn.execute(
            """
            SELECT src,dst,kind FROM code_edges WHERE src IN (SELECT value FROM json_each(?))
            AND kind NOT IN ('guard','flag','query_param','storage_key','import','inner') LIMIT ?""",
            (ids(sources), 32001 - self.count),
        ):
            self.count += 1
            if self.count > 32000:
                raise Partial
            raw[src][kind].add(self.jumps.get(src, dst))
        self.get(d for by_kind in raw.values() for group in by_kind.values() for d in group)
        for src in sources:
            owner = self.nodes[src]
            if src in self.jumps:
                dest = self.jumps[src]
                self.out[src].append(("call", dest))
                self.parents[dest].append(("call", src))
                continue
            chosen: set[tuple[str, int]] = set()
            for kind, target in set(owner.item.refs):
                if kind in EXCLUDED or kind in {"import", "inner"}:
                    continue
                candidates = self.resolve(owner, target, raw[src][kind])
                # Keep legacy workspace imports in the map. Unmatched library tags add no application gap.
                if kind == "render" and not candidates and package_import(target):
                    continue
                if kind == "api":
                    verbs = {
                        e.value for e in owner.item.effects if e.action == "requests" and e.subject == target
                    }
                    if "?" in verbs or not verbs:
                        self.unmatched[src].add("endpoint method ambiguous")
                    else:
                        selected = set()
                        for i in candidates:
                            endpoints = {e.value for e in self.nodes[i].item.effects if e.action == "handles"}
                            if len(endpoints) == 1 and endpoints <= verbs:
                                selected.add(i)
                            elif len(endpoints) > 1 or not endpoints:
                                self.unmatched[src].add("endpoint method ambiguous")
                        candidates = selected
                if kind in {"render", "event", "call"} and not target.startswith("."):
                    if "#" in target:
                        self.unmatched[src].add("unverified module or member " + kind)
                    for dst in candidates:
                        if (
                            "#" in target
                            or self.nodes[dst].path != owner.path
                            or self.nodes[dst].repo != owner.repo
                        ):
                            self.tentative.add((src, kind, dst))
                if len(candidates) > 1:
                    if kind == "render":
                        self.contested.add(src)
                    self.unmatched[src].add("ambiguous " + kind)
                    self.alternatives[src].update(candidates)
                    continue
                if not candidates and kind in {"render", "api", "operation", "store", "event", "call"}:
                    self.unmatched[src].add("unresolved " + kind)
                for dst in candidates:
                    chosen.add((kind, dst))
            for kind, dst in sorted(chosen, key=lambda pair: (self.nodes[pair[1]].key, pair[0])):
                self.out[src].append((kind, dst))
                self.parents[dst].append((kind, src))
            if owner.item.ambiguous:
                self.contested.add(src)
                self.unmatched[src].add("merged declarations")
        self.loaded.update(sources)
        self.check()

    def resolve(self, owner: Node, ref: str, targets: set[int]) -> set[int]:
        module, _, name = ref.rpartition("#")
        candidates = {
            idx
            for idx in targets
            if any(
                name == alias
                or (
                    self.nodes[idx].item.kind in {"resolver", "api", "operation"}
                    and name.lower() == alias.lower()
                )
                for alias in (self.nodes[idx].item.name, *self.nodes[idx].item.aliases)
            )
        }
        if module.startswith("."):
            base = posixpath.normpath(posixpath.join(posixpath.dirname(owner.path), module))
            base = re.sub(r"\.[jt]sx?$", "", base)
            return {
                i
                for i in candidates
                if self.nodes[i].repo == owner.repo
                and posixpath.splitext(self.nodes[i].path)[0] in {base, base + "/index"}
            }
        if not module:
            local = {
                i for i in candidates if self.nodes[i].repo == owner.repo and self.nodes[i].path == owner.path
            }
            if local:
                return local
        return candidates

    def walk(self, seeds: set[int], reverse: bool = False, render: bool = False) -> set[int]:
        if not seeds:
            return set()
        query = RENDER if render else BACKWARD if reverse else FORWARD
        fast = self.compress and not reverse
        if fast:
            query = COMPRESSED
        reach = {r[0] for r in self.conn.execute(query, (ids(seeds), 8001))}
        self.neighbors(reach, fast)
        # Raw reachability is a superset. Apply scoped bindings before returning any evidence.
        result = set(seeds)
        todo = list(seeds)
        for node in todo:
            for kind, n in (self.parents if reverse else self.out)[node]:
                if render and kind != "render":
                    continue
                if n in reach and n not in result:
                    result.add(n)
                    todo.append(n)
        self.check()
        return result

    def roots(self, keys: set[int]) -> dict[int, str]:
        routes = {i for i in keys if self.nodes[i].item.kind == "route"}
        if not routes:
            return {}
        return dict(
            self.conn.execute(
                """
        SELECT n.node_id,p.route_pattern FROM code_nodes n JOIN pages p ON p.route_pattern=n.name
        JOIN page_nodes pn ON pn.page_id=p.page_id AND pn.node_id=n.node_id
        WHERE n.node_id IN (SELECT value FROM json_each(?))""",
                (ids(routes),),
            )
        )

    def setting(self, key: str) -> list[tuple[int, str]]:
        raw = evidence.meta(self.conn, "knowledge:setting:" + key)
        return msgspec.json.decode(raw, type=list[tuple[int, str]]) if raw else []

    def named(self, key: str) -> set[int]:
        file, _, name = key.partition("#")
        repo, _, path = file.partition(":")
        return {
            r[0]
            for r in self.conn.execute(
                """SELECT node_id FROM code_nodes
        WHERE repo_id=? AND rel_path=? AND name=? AND kind NOT IN
        ('unresolved','guard','flag','storage_key','query_param')""",
                (repo, path, name),
            )
        }
