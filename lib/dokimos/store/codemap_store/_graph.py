"""Bounded, read-only graph of the saved code links, shared by Trace, navigation seeding and Impact."""

import posixpath
import re
import sqlite3
from collections import defaultdict
from collections.abc import Callable, Iterable
from typing import Any, Literal

import msgspec

from dokimos.core.endpoints import matches as endpoint_matches
from dokimos.core.models import Effect, Symbol, package_import
from dokimos.store import db
from dokimos.store.codemap_store import _base

EXCLUDED = {"guard", "query_param", "storage_key", "flag", "unresolved"}
# Bind as `kind NOT IN (SELECT value FROM json_each(?))`.
UNLINKED_JSON = msgspec.json.encode(sorted(EXCLUDED | _base.SEARCH_ONLY_KINDS)).decode()
_NON_EDGE = "e.kind NOT IN ('guard','flag','storage_key','query_param','import','inner')"
_WALK = (
    "WITH RECURSIVE walk(id) AS (SELECT value FROM json_each(?) "
    "UNION SELECT {} FROM walk JOIN code_edges e ON {}=walk.id WHERE {} LIMIT ?) SELECT id FROM walk"
)
_JUMP = (
    "coalesce((SELECT CAST(value AS INTEGER) FROM meta WHERE key='knowledge:jump:' || e.src "
    "AND e.src NOT IN (SELECT value FROM json_each(?))), e.dst)"
)
_WALK_SQL = {
    "forward": _WALK.format("e.dst", "e.src", _NON_EDGE),
    "compressed": _WALK.format(_JUMP, "e.src", _NON_EDGE),
    "backward": _WALK.format("e.src", "e.dst", _NON_EDGE),
    "render": _WALK.format("e.src", "e.dst", "e.kind='render'"),
}
VARIANTS = {
    "clicking": "click",
    "opening": "open",
    "selecting": "select",
    "viewing": "view",
    "signals": "signal",
    "saving": "save",
    "deleting": "delete",
    "submitting": "submit",
}


class Partial(Exception):
    """Do not promote a truncated candidate set to a unique match."""


class Node(msgspec.Struct):
    id: int
    repo: str
    path: str
    item: Symbol
    readers: dict[int, str] = {}

    @property
    def key(self) -> str:
        return f"{self.repo}:{self.path}#{self.item.name}"

    @property
    def site(self) -> str:
        return f"{self.repo}:{self.path}:{self.item.line}"


_ALIASED_KINDS = frozenset("api resolver handler consumer validator operation fragment".split())
_METHOD = "endpoint method ambiguous"
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])|(?<=[A-Za-z])(?=\d)")
_WORDS = re.compile(r"[^\W_]+")


def words(value: str) -> set[str]:
    value = _CAMEL.sub(" ", value)

    def singular(w: str) -> str:
        if w in VARIANTS:
            return VARIANTS[w]
        if len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us", "is")):
            return w[:-1]
        return w

    return {singular(w) for w in _WORDS.findall(value.casefold())}


class _Targets(msgspec.Struct):
    """The saved links of one definition, by link kind and by lowercase target name."""

    links: dict[str, set[int]]
    named: dict[tuple[str, str], set[int]]
    unknown: dict[str, set[int]]


class SourceGraph:
    """Read-only bounded view of one committed Source Map."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        generation: str,
        *,
        max_nodes: int,
        max_links: int,
        check: Callable[[], None],
        compress: bool = True,
    ) -> None:
        self._conn = conn
        self.generation = generation
        self.max_nodes = max_nodes
        self.max_links = max_links
        self.check = check
        self.compress = compress
        self.headers, self.loaded, self.contested = (set[int]() for _ in range(3))
        self.unavailable: dict[int, str] = {}
        self.jumps: dict[int, int] = {}
        self.nodes: dict[int, Node] = {}
        self.out, self.parents = (defaultdict[int, list[tuple[str, int]]](list) for _ in range(2))
        self.link_count = self.reached = 0
        self.tentative: set[tuple[int, str, int]] = set()
        self.alternatives: dict[int, set[int]] = defaultdict(set)
        self.wrapped: dict[int, set[tuple[str, str]]] = defaultdict(set)
        self.unmatched: dict[int, set[str]] = defaultdict(set)

    def get(self, keys: Iterable[int], *, headers: bool = False) -> None:
        """Resolve sibling names without decoding their effects. Upgrade headers on demand."""
        wanted = set(keys)
        missing = wanted - self.nodes.keys()
        if not headers:
            missing.update(wanted & self.headers)
        if not missing:
            return
        total = len(self.nodes) - len(self.headers) + len(missing)
        if not headers and total > self.max_nodes:
            raise Partial(f"nodes {total} > {self.max_nodes}")
        self.check()
        for row in self._conn.execute(
            """
            SELECT node_id,repo_id,rel_path,kind,name,line,length(attrs),
              CASE WHEN length(attrs)<=? AND attrs<>'' THEN
                CASE WHEN ? THEN coalesce(json_extract(attrs,'$.aliases'),'[]') ELSE attrs END
              END,
              CASE WHEN ? AND kind='api' AND length(attrs) BETWEEN 1 AND ? THEN
                (SELECT json_group_array(json(value)) FROM json_each(attrs,'$.effects')
                 WHERE json_extract(value,'$.action')='handles')
              END
            FROM code_nodes WHERE node_id IN (SELECT value FROM json_each(?))""",
            (_base.MAX_SUMMARY, headers, headers, _base.MAX_SUMMARY, _base.ids(missing)),
        ):
            self.nodes[row[0]] = self._decode(row, headers)
            if len(self.nodes) % 128 == 0:
                self.check()
        if missing - self.nodes.keys():
            raise ValueError("Missing node")
        if headers:
            self.headers.update(missing)
        else:
            self.headers.difference_update(missing)
        self.check()

    def _decode(self, row: Iterable[Any], headers: bool) -> Node:
        idx, repo, path, kind, name, line, size, data, methods = row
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
                f"oversized summary {size} > {_base.MAX_SUMMARY} chars" if size else "missing summary"
            )
        elif headers:
            item = Symbol(kind, name, line or 1, aliases=msgspec.json.decode(data, type=list[str]))
            if methods:
                item.effects = msgspec.json.decode(methods, type=list[Effect])
        else:
            item = msgspec.json.decode(data, type=Symbol)
            if (item.name, item.kind) != (name, kind):
                raise ValueError("Invalid node")
        return Node(idx, repo, path, item)

    def neighbors(self, keys: set[int], fast: bool) -> None:
        sources = keys - self.loaded
        if not sources:
            return
        self.get(sources)
        if fast:
            self.jumps.update(
                self._conn.execute(
                    """SELECT value.key_id, CAST(m.value AS INTEGER)
                       FROM (SELECT value AS key_id FROM json_each(?)) value
                       JOIN meta m ON m.key='knowledge:jump:' || value.key_id""",
                    (_base.ids(sources),),
                )
            )
        raw = self._saved_links(sources)
        self.get((d for group in raw.values() for dests in group.values() for d in dests), headers=True)
        metadata = _base.load_links(self._conn, sources)
        for src in sources:
            self.check()
            if src in self.unavailable:
                # Raw links are leads only. Never propagate a caller guard through this record.
                self.contested.add(src)
                links = [(kind, dst) for kind, targets in raw[src].items() for dst in sorted(targets)]
                self.tentative.update((src, kind, dst) for kind, dst in links)
            elif src in self.jumps:
                links = [("call", self.jumps[src])]
            else:
                chosen = self._bind(src, raw[src], metadata.get(src) or _base.Links())
                links = sorted(chosen, key=lambda pair: (self.nodes[pair[1]].key, pair[0]))
            for kind, dst in links:
                self.out[src].append((kind, dst))
                self.parents[dst].append((kind, src))
        self.loaded.update(sources)
        self.check()

    def _saved_links(self, sources: set[int]) -> dict[int, dict[str, set[int]]]:
        raw: dict[int, dict[str, set[int]]] = defaultdict(lambda: defaultdict(set))
        remaining = max(0, self.max_links + 1 - self.link_count)
        for src, dst, kind in self._conn.execute(
            """SELECT src,dst,kind FROM code_edges WHERE src IN (SELECT value FROM json_each(?))
               AND kind NOT IN ('guard','flag','storage_key','query_param','import','inner') LIMIT ?""",
            (_base.ids(sources), remaining),
        ):
            self.link_count += 1
            if self.link_count % 128 == 0:
                self.check()
            if self.link_count > self.max_links:
                raise Partial(f"links {self.link_count} > {self.max_links}")
            raw[src][kind].add(self.jumps.get(src, dst))
        return raw

    def _bind(self, src: int, links: dict[str, set[int]], facts: _base.Links) -> set[tuple[str, int]]:
        """Choose the saved links that the definition's own references support."""
        owner = self.nodes[src]
        chosen = self._recorded(src, links, facts)
        chosen.update(("fragment", i) for i in links.get("fragment", ()))
        targets = self._targets(links)
        for kind, ref in set(owner.item.refs):
            if kind in EXCLUDED or kind in {"import", "inner"} or kind == "resolver" and facts.resolvers:
                continue
            self.check()
            chosen.update((kind, dst) for dst in self._referenced(owner, kind, ref, targets))
        if owner.item.ambiguous:
            self.contested.add(src)
            self.unmatched[src].add("merged declarations")
        return chosen

    def _recorded(self, src: int, links: dict[str, set[int]], facts: _base.Links) -> set[tuple[str, int]]:
        """Use the bindings and issues that linking saved for this definition."""
        self.nodes[src].readers = facts.readers
        chosen = {("reader", i) for i in links.get("reader", ())}
        self.unmatched[src].update(facts.issues)
        for dst, (line, wrapper_name) in facts.wrapped.items():
            if dst in links.get("render", ()):
                loc = f"{self.nodes[dst].repo}:{self.nodes[dst].path}:{line}"
                self.wrapped[src].add((_base.wrapper(wrapper_name), loc))
        if facts.resolvers:
            saved = links.get("resolver", set())
            accepted, leads, rejected, unverified = _base.selected(facts, self.unavailable.keys())
            chosen.update(("resolver", i) for i in accepted & saved)
            self.tentative.update((src, "resolver", i) for i in leads)
            if unverified:
                self.unmatched[src].add(_base.UNVERIFIED)
                self.alternatives[src].update(rejected & saved)
            if not all(facts.resolvers.values()):
                self.unmatched[src].add("unresolved resolver")
        return chosen

    def _targets(self, links: dict[str, set[int]]) -> _Targets:
        found = _Targets(links, defaultdict(set), defaultdict(set))
        for kind, targets in links.items():
            for dst in targets:
                item = self.nodes[dst].item
                if dst in self.unavailable and item.kind in _ALIASED_KINDS:
                    found.unknown[kind].add(dst)
                simple = item.kind in {"component", "function", "symbol"}
                for alias in (item.name,) if simple else (item.name, *item.aliases):
                    found.named[kind, alias.lower()].add(dst)
        return found

    def _referenced(self, owner: Node, kind: str, ref: str, targets: _Targets) -> set[int]:
        """Return the definitions one reference reaches, and note why it reaches none or too many."""
        if kind == "api":
            saved = targets.links.get("api", ())
            candidates = {i for i in saved if endpoint_matches(self.nodes[i].item.name, ref)}
        else:
            candidates = self._resolve(owner, ref, targets.named[kind, ref.rpartition("#")[2].lower()])
        # Endpoint aliases are action names and cannot match URL paths.
        if kind in targets.unknown and not (kind == "api" and ref.startswith("/")):
            if uncertain := self._scoped(owner, ref, targets.unknown[kind] - candidates):
                self.alternatives[owner.id].update(uncertain | candidates)
                return set()
        # Keep legacy workspace imports in the map. Unmatched library tags add no application gap.
        if kind == "render" and not candidates and package_import(ref):
            return set()
        if kind == "api":
            return self._methods(owner, ref, candidates)
        if kind in {"render", "event", "call", "operation"} and not ref.startswith("."):
            self._mark_name_only(owner, kind, ref, candidates)
        if len(candidates) > 1:
            if kind == "render":
                self.contested.add(owner.id)
            self.unmatched[owner.id].add("ambiguous " + kind)
            self.alternatives[owner.id].update(candidates)
            return set()
        if not candidates and kind in {"render", "operation", "store", "event", "call"}:
            self.unmatched[owner.id].add("unresolved " + kind)
        return candidates

    def _methods(self, owner: Node, path: str, candidates: set[int]) -> set[int]:
        """Keep the endpoints whose only HTTP method is one that the request uses."""
        if candidates & self.unavailable.keys():
            self.alternatives[owner.id].update(candidates)
            self.unmatched[owner.id].add(_METHOD)
            return set()
        verbs = {e.value for e in owner.item.effects if e.action == "requests" and e.subject == path}
        if "?" in verbs or not verbs:
            self.unmatched[owner.id].add(_METHOD)
        else:
            handled = {
                i: {e.value for e in self.nodes[i].item.effects if e.action == "handles"} for i in candidates
            }
            if any(len(methods) != 1 for methods in handled.values()):
                self.unmatched[owner.id].add(_METHOD)
            candidates = {i for i, methods in handled.items() if len(methods) == 1 and methods <= verbs}
        if not candidates:
            self.unmatched[owner.id].add("unresolved api")
        return candidates

    def _mark_name_only(self, owner: Node, kind: str, ref: str, candidates: set[int]) -> None:
        if "#" in ref:
            self.unmatched[owner.id].add("unverified module or member " + kind)
        for dst in candidates:
            node = self.nodes[dst]
            if "#" in ref or (node.repo, node.path) != (owner.repo, owner.path):
                self.tentative.add((owner.id, kind, dst))

    def _resolve(self, owner: Node, ref: str, targets: set[int]) -> set[int]:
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
        return self._scoped(owner, ref, candidates)

    def _scoped(self, owner: Node, ref: str, candidates: set[int]) -> set[int]:
        def same(p: str) -> set[int]:
            return {i for i in candidates if self.nodes[i].repo == owner.repo and self.nodes[i].path == p}

        module = ref.rpartition("#")[0]
        if module == "./":
            return same(owner.path)
        if module.startswith("."):
            base = posixpath.normpath(posixpath.join(posixpath.dirname(owner.path), module))
            if re.search(r"\.[jt]sx?$", base) and (exact := same(base)):
                return exact
            base = re.sub(r"\.[jt]sx?$", "", base)
            return {
                i
                for i in candidates
                if self.nodes[i].repo == owner.repo
                and posixpath.splitext(self.nodes[i].path)[0] in {base, base + "/index"}
            }
        return (same(owner.path) or candidates) if not module else candidates

    def raw(
        self,
        direction: Literal["forward", "compressed", "backward", "render"],
        seeds: set[int],
        limit: int | None = None,
        within: set[int] | None = None,
    ) -> set[int]:
        """Follow saved links. The `+` below stops SQLite rescanning all of `within` at every step."""
        self.check()
        sql = _WALK_SQL[direction]
        params: list[str | int] = [_base.ids(seeds)]
        if direction == "compressed":
            # A previously resolved parent still points at its immediate child.
            params.append(_base.ids(self.loaded - self.jumps.keys()))
        if within is not None:
            sql = sql.replace(" LIMIT ?", " AND +e.dst IN (SELECT value FROM json_each(?)) LIMIT ?")
            if direction == "backward":
                sql = sql.replace("+e.dst", "+e.src")
            params.append(_base.ids(within))
        cap = self.max_nodes + 1 if limit is None else limit
        found = {r[0] for r in self._conn.execute(sql, (*params, cap))}
        self.reached = max(self.reached, len(found))
        return found

    def walk(self, seeds: set[int], reverse: bool = False, render: bool = False) -> set[int]:
        if not seeds:
            return set()
        direction: Literal["forward", "compressed", "backward", "render"] = (
            "render" if render else "backward" if reverse else "forward"
        )
        fast = self.compress and not reverse
        reach = self.raw("compressed" if fast else direction, seeds)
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

    def roots(self, keys: set[int]) -> dict[int, str]:
        routes = {i for i in keys if self.nodes[i].item.kind == "route"}
        if not routes:
            return {}
        return dict(
            self._conn.execute(
                """SELECT pn.node_id,p.route_pattern FROM page_nodes pn JOIN pages p USING(page_id)
                   WHERE pn.node_id IN (SELECT value FROM json_each(?))""",
                (_base.ids(routes),),
            )
        )

    def setting(self, key: str) -> list[tuple[int, str]]:
        raw = db.meta(self._conn, "knowledge:setting:" + key)
        return msgspec.json.decode(raw, type=list[tuple[int, str]]) if raw else []

    def named(self, key: str) -> set[int]:
        file, _, name = key.partition("#")
        repo, _, path = file.partition(":")
        return {
            r[0]
            for r in self._conn.execute(
                "SELECT node_id FROM code_nodes WHERE repo_id=? AND rel_path=? AND name=?"
                " AND kind NOT IN (SELECT value FROM json_each(?))",
                (repo, path, name, UNLINKED_JSON),
            )
        }
