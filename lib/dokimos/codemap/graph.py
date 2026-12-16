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
from dokimos.core.endpoints import matches as endpoint_matches
from dokimos.core.models import Effect, Symbol, package_import
from dokimos.store import bindings, db, evidence

FOCUS = {"fragment", "component", "store", "operation", "symbol", "function"}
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
 (SELECT CAST(value AS INTEGER) FROM meta WHERE key='knowledge:jump:' || e.src
 AND e.src NOT IN (SELECT value FROM json_each(?))), e.dst)""",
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
    generation = evidence.meta(conn, evidence.GENERATION)
    if not generation or evidence.meta(conn, "knowledge:revision") != str(evidence.REVISION):
        raise ValueError("Refresh application extraction")
    return generation, roots


def ids(values: Iterable[int]) -> str:
    return msgspec.json.encode(list(values)).decode()


class Graph:
    def __init__(
        self,
        conn: sqlite3.Connection,
        cfg: WorkspaceConfig,
        start: float,
        gaps: set[str],
        *,
        continuing: bool = False,
    ) -> None:
        self.conn = conn
        self.budget = 1.0 if continuing else 0.25
        self.deadline = start + self.budget
        self.generation, roots = check_workspace(conn, cfg)
        self.gaps = gaps
        if any(not p.is_dir() for p in roots.values()):
            gaps.add("Historical only. Source offline.")
        self.stage = "lookup"
        self.kept: list[str] = []
        self.headers: set[int] = set()
        self.unavailable: dict[int, str] = {}
        if evidence.meta(conn, "knowledge:gaps") not in ("", "[]"):
            self.gaps.add("Missing or stale evidence input. Check declarations.")
        self.entries = evidence.read_entries(
            conn,
            roots,
            cfg.knowledge,
            self.gaps,
            {repo.id: Path(repo.root).expanduser() for repo in cfg.repos},
        )
        self.compress = True
        self.jumps: dict[int, int] = {}
        self.nodes: dict[int, Node] = {}
        self.out: dict[int, list[tuple[str, int]]] = defaultdict(list)
        self.parents: dict[int, list[tuple[str, int]]] = defaultdict(list)
        self.loaded: set[int] = set()
        self.count = 0
        self.contested: set[int] = set()
        self.tentative: set[tuple[int, str, int]] = set()
        self.alternatives: dict[int, set[int]] = defaultdict(set)
        self.wrapped: dict[int, set[tuple[str, str]]] = defaultdict(set)
        self.unmatched: dict[int, set[str]] = defaultdict(set)

    def check(self) -> None:
        if time.monotonic() > self.deadline:
            raise Partial(f"{int(self.budget * 1000)} ms deadline")

    def get(self, keys: Iterable[int], *, headers: bool = False) -> None:
        """Resolve sibling names without decoding their effects. Upgrade headers on demand."""
        wanted = set(keys)
        missing = wanted - self.nodes.keys()
        if not headers:
            missing.update(wanted & self.headers)
        if not missing:
            return
        total = len(self.nodes) - len(self.headers) + len(missing)
        if not headers and total > 8000:
            raise Partial(f"nodes {total} > 8000")
        self.check()
        for idx, repo, path, kind, name, line, size, data, methods in self.conn.execute(
            """
            SELECT node_id,repo_id,rel_path,kind,name,line,length(attrs),
              CASE WHEN length(attrs)<=65536 AND attrs<>'' THEN
                CASE WHEN ? THEN coalesce(json_extract(attrs,'$.aliases'),'[]') ELSE attrs END
              END,
              CASE WHEN ? AND kind='api' AND length(attrs) BETWEEN 1 AND 65536 THEN
                (SELECT json_group_array(json(value)) FROM json_each(attrs,'$.effects')
                 WHERE json_extract(value,'$.action')='handles')
              END
            FROM code_nodes WHERE node_id IN (SELECT value FROM json_each(?))""",
            (headers, headers, ids(missing)),
        ):
            if kind in EXCLUDED:
                raise ValueError("Invalid node")
            if not data:
                item = Symbol(kind, name, line or 1, ambiguous=True)
                # These two extractor aliases are determined entirely by the header.
                if kind in {"symbol", "store"} and name.startswith("use"):
                    item.aliases.append(name[3:])
                elif kind == "operation":
                    item.aliases.append(name + "Document")
                self.unavailable[idx] = (
                    f"oversized summary {size} > 65536 chars" if size else "missing summary"
                )
            elif headers:
                item = Symbol(kind, name, line or 1, aliases=msgspec.json.decode(data, type=list[str]))
                if methods:
                    item.effects = msgspec.json.decode(methods, type=list[Effect])
            else:
                item = msgspec.json.decode(data, type=Symbol)
                if (item.name, item.kind) != (name, kind):
                    raise ValueError("Invalid node")
            self.nodes[idx] = Node(idx, repo, path, item)
            if len(self.nodes) % 128 == 0:
                self.check()
        if missing - self.nodes.keys():
            raise ValueError("Missing node")
        if headers:
            self.headers.update(missing)
        else:
            self.headers.difference_update(missing)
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
            if self.count % 128 == 0:
                self.check()
            if self.count > 32000:
                raise Partial("links 32001 > 32000")
            raw[src][kind].add(self.jumps.get(src, dst))
        self.get((d for group in raw.values() for dests in group.values() for d in dests), headers=True)
        metadata = bindings.load(self.conn, sources)
        for src in sources:
            self.check()
            owner = self.nodes[src]
            if src in self.jumps and src not in self.unavailable:
                dest = self.jumps[src]
                self.out[src].append(("call", dest))
                self.parents[dest].append(("call", src))
                continue
            if src in self.unavailable:
                # Raw links are leads only. Never propagate a caller guard through this record.
                self.contested.add(src)
                for kind, targets in raw[src].items():
                    for dst in sorted(targets):
                        self.out[src].append((kind, dst))
                        self.parents[dst].append((kind, src))
                        self.tentative.add((src, kind, dst))
                continue
            facts = metadata.get(src)
            chosen: set[tuple[str, int]] = set()
            if facts:
                self.unmatched[src].update(facts.issues)
                for dst, (line, wrapper) in facts.wrapped.items():
                    if dst in raw[src].get("render", ()):
                        self.wrapped[src].add(
                            (
                                bindings.wrapper(wrapper),
                                f"{self.nodes[dst].repo}:{self.nodes[dst].path}:{line}",
                            )
                        )
                if facts.resolvers:
                    accepted, leads, rejected = bindings.selected(facts, self.unavailable.keys())
                    chosen.update(("resolver", i) for i in accepted & raw[src]["resolver"])
                    self.tentative.update((src, "resolver", i) for i in leads)
                    if rejected and any(
                        not accepted.intersection(group) for group in facts.resolvers.values()
                    ):
                        self.unmatched[src].add(bindings.UNVERIFIED)
                        self.alternatives[src].update(rejected & raw[src]["resolver"])
                    if any(not group for group in facts.resolvers.values()):
                        self.unmatched[src].add("unresolved resolver")
            chosen.update(("fragment", i) for i in raw[src].get("fragment", ()))
            unknown_aliases: dict[str, set[int]] = defaultdict(set)
            by_name: dict[tuple[str, str], set[int]] = defaultdict(set)
            for edge, targets in raw[src].items():
                for dst in targets:
                    item = self.nodes[dst].item
                    if dst in self.unavailable and item.kind in {
                        "api",
                        "resolver",
                        "handler",
                        "validator",
                        "operation",
                        "fragment",
                    }:
                        unknown_aliases[edge].add(dst)
                    for alias in (
                        (item.name,)
                        if item.kind in {"component", "function", "symbol"}
                        else (item.name, *item.aliases)
                    ):
                        by_name[edge, alias.lower()].add(dst)
            for kind, target in set(owner.item.refs):
                if kind == "resolver" and facts and facts.resolvers:
                    continue
                if kind in EXCLUDED or kind in {"import", "inner"}:
                    continue
                self.check()
                if kind == "api":
                    candidates = {
                        i
                        for i in raw[src].get("api", ())
                        if endpoint_matches(self.nodes[i].item.name, target)
                    }
                else:
                    candidates = self.resolve(owner, target, by_name[kind, target.rpartition("#")[2].lower()])
                # Endpoint aliases are action names and cannot match URL paths.
                if kind in unknown_aliases and not (kind == "api" and target.startswith("/")):
                    uncertain = self.scoped(owner, target, unknown_aliases[kind] - candidates)
                    if uncertain:
                        self.alternatives[src].update(uncertain | candidates)
                        continue
                # Keep legacy workspace imports in the map. Unmatched library tags add no application gap.
                if kind == "render" and not candidates and package_import(target):
                    continue
                if kind == "api":
                    verbs = {
                        e.value for e in owner.item.effects if e.action == "requests" and e.subject == target
                    }
                    if candidates & self.unavailable.keys():
                        self.alternatives[src].update(candidates)
                        self.unmatched[src].add("endpoint method ambiguous")
                        continue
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
                if kind in {"render", "event", "call", "operation"} and not target.startswith("."):
                    if "#" in target:
                        self.unmatched[src].add("unverified module or member " + kind)
                    for dst in candidates:
                        if (
                            "#" in target
                            or self.nodes[dst].path != owner.path
                            or self.nodes[dst].repo != owner.repo
                        ):
                            self.tentative.add((src, kind, dst))
                if len(candidates) > 1 and kind != "api":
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
        name = ref.rpartition("#")[2]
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
        return self.scoped(owner, ref, candidates)

    def scoped(self, owner: Node, ref: str, candidates: set[int]) -> set[int]:
        module = ref.rpartition("#")[0]
        if module == "./":
            return {
                i for i in candidates if self.nodes[i].repo == owner.repo and self.nodes[i].path == owner.path
            }
        if module.startswith("."):
            base = posixpath.normpath(posixpath.join(posixpath.dirname(owner.path), module))
            if re.search(r"\.[jt]sx?$", base):
                exact = {
                    i for i in candidates if self.nodes[i].repo == owner.repo and self.nodes[i].path == base
                }
                if exact:
                    return exact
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

    def raw(self, sql: str, seeds: set[int], limit: int = 8001, within: set[int] | None = None) -> set[int]:
        self.check()
        params: list[str | int] = [ids(seeds)]
        if sql == COMPRESSED:
            # A previously resolved parent still points at its immediate child.
            params.append(ids(self.loaded - self.jumps.keys()))
        if within is not None:
            constraint = (
                " AND e.src IN (SELECT value FROM json_each(?)) LIMIT ?"
                if sql == BACKWARD
                else " AND e.dst IN (SELECT value FROM json_each(?)) LIMIT ?"
            )
            sql = sql.replace(" LIMIT ?", constraint)
            params.append(ids(within))
        return {r[0] for r in self.conn.execute(sql, (*params, limit))}

    def walk(self, seeds: set[int], reverse: bool = False, render: bool = False) -> set[int]:
        if not seeds:
            return set()
        sql = RENDER if render else BACKWARD if reverse else FORWARD
        fast = self.compress and not reverse
        reach = self.raw(COMPRESSED if fast else sql, seeds)
        self.neighbors(reach, fast)
        return self.bound(seeds, reach, reverse, render)

    def bound(
        self, seeds: set[int], reach: set[int], reverse: bool = False, render: bool = False
    ) -> set[int]:
        # Raw reachability is a superset. Apply scoped bindings before returning any evidence.
        result = seeds & reach
        todo = list(result)
        for node in todo:
            for kind, n in (self.parents if reverse else self.out)[node]:
                if render and kind != "render":
                    continue
                if n in reach and n not in result:
                    result.add(n)
                    todo.append(n)
            if len(result) % 128 == 0:
                self.check()
        self.check()
        return result

    def focus_paths(self, root: int, candidates: set[int], probe: set[int]) -> set[int]:
        """Intersect raw routes and ancestors before loading summaries, then verify bindings."""
        forward = probe if len(probe) <= 64 else None
        parents = self.raw(BACKWARD, candidates, within=forward)
        if len(parents) > 8000:
            forward = self.raw(FORWARD, {root})
            if len(forward) > 8000:
                raise Partial("both directions exceed 8000 nodes")
            parents = self.raw(BACKWARD, candidates & forward, within=forward)
        if root not in parents:
            return set()
        path = self.raw(FORWARD, {root}, within=parents)
        self.neighbors(path, False)
        return self.bound({root}, path)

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

    def guard_sites(self, key: str) -> list[tuple[int, int]]:
        raw = evidence.meta(self.conn, "knowledge:guard:" + key)
        return msgspec.json.decode(raw, type=list[tuple[int, int]]) if raw else []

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
