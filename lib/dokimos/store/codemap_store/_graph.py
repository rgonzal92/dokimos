"""Private SQLite graph, bounded traversal, and candidate discovery inside the Source Map store."""

import heapq
import posixpath
import re
import sqlite3
from collections import defaultdict
from collections.abc import Callable, Iterable
from collections.abc import Set as AbstractSet
from pathlib import Path
from typing import Any, Literal

import msgspec

from dokimos.core.config import WorkspaceConfig
from dokimos.core.endpoints import declared_page_route, normalize_route
from dokimos.core.endpoints import matches as endpoint_matches
from dokimos.core.models import Effect, Symbol, package_import
from dokimos.core.sanitize import shown
from dokimos.store import codemap_store as store
from dokimos.store import db
from dokimos.store import navigation as nav
from dokimos.store.codemap_store import _evidence

type StatusFlag = Literal["offline", "stale", "withheld", "ambiguous", "competing", "conflict"]
type GapTier = Literal[0, 1, 2]
type IssueTag = tuple[str, GapTier, StatusFlag | None]

FOCUS = {"fragment", "component", "store", "operation", "symbol", "function"}
EXCLUDED = {"guard", "query_param", "storage_key", "flag", "unresolved"}
_UNLINKED_JSON = msgspec.json.encode(sorted(EXCLUDED | store._SEARCH_ONLY_KINDS)).decode()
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
_REV_VARIANTS: dict[str, tuple[str, ...]] = {}
for _variant, _stem in VARIANTS.items():
    _REV_VARIANTS[_stem] = (*_REV_VARIANTS.get(_stem, ()), _variant)
_STR_LIST_DECODER = msgspec.json.Decoder(list[str])


class _MaxKey:
    __slots__ = ("key",)

    def __init__(self, key: tuple[Any, ...]) -> None:
        self.key = key

    def __lt__(self, other: "_MaxKey") -> bool:
        return self.key > other.key


def _push_top(heap: list[_MaxKey], key: tuple[Any, ...], limit: int = 101) -> None:
    if len(heap) < limit:
        heapq.heappush(heap, _MaxKey(key))
    elif key < heap[0].key:
        heapq.heapreplace(heap, _MaxKey(key))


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


def classify_saved_issue(message: str, failed_aliases: dict[str, set[str]]) -> IssueTag:
    if message in failed_aliases or message.startswith("configured alias unresolved"):
        return message, 1, None
    if message == "unsupported project config" or message.startswith("wrapped component"):
        return message, 1, None
    if message == "ambiguous project":
        return message, 1, "ambiguous"
    if message in {"ambiguous document", "endpoint method ambiguous"}:
        return message, 2, "ambiguous"
    return message, 2, None


_ALIASED_KINDS = frozenset("api resolver handler validator operation fragment".split())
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


def route_pattern(path: str) -> str:
    if not re.fullmatch(r"/(?!/)[^?\\\s\x00-\x1f\x7f]{0,511}", path):
        raise ValueError("Expected a local pattern")
    return path


def compatible_route(a: str, b: str) -> bool:
    left = a.split("/")
    right = b.split("/")
    return len(left) == len(right) and all(
        x == y or x and y and (x.startswith(":") or y.startswith(":"))
        for x, y in zip(left, right, strict=True)
    )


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
        self.link_count = 0
        self.tentative: set[tuple[int, str, int]] = set()
        self.alternatives: dict[int, set[int]] = defaultdict(set)
        self.wrapped: dict[int, set[tuple[str, str]]] = defaultdict(set)
        self.unmatched: dict[int, set[IssueTag]] = defaultdict(set)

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
        for idx, repo, path, kind, name, line, size, data, methods in self._conn.execute(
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
            (store._MAX_SUMMARY, headers, headers, store._MAX_SUMMARY, store._ids(missing)),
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
                    f"oversized summary {size} > {store._MAX_SUMMARY} chars" if size else "missing summary"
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
                self._conn.execute(
                    """SELECT value.key_id, CAST(m.value AS INTEGER)
                       FROM (SELECT value AS key_id FROM json_each(?)) value
                       JOIN meta m ON m.key='knowledge:jump:' || value.key_id""",
                    (store._ids(sources),),
                )
            )
        raw: dict[int, dict[str, set[int]]] = defaultdict(lambda: defaultdict(set))
        remaining = max(0, self.max_links + 1 - self.link_count)
        for src, dst, kind in self._conn.execute(
            """SELECT src,dst,kind FROM code_edges WHERE src IN (SELECT value FROM json_each(?))
               AND kind NOT IN ('guard','flag','storage_key','query_param','import','inner') LIMIT ?""",
            (store._ids(sources), remaining),
        ):
            self.link_count += 1
            if self.link_count % 128 == 0:
                self.check()
            if self.link_count > self.max_links:
                raise Partial(f"links {self.link_count} > {self.max_links}")
            raw[src][kind].add(self.jumps.get(src, dst))
        self.get((d for group in raw.values() for dests in group.values() for d in dests), headers=True)
        metadata = store._load_links(self._conn, sources)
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
                for issue in facts.issues:
                    self.unmatched[src].add(classify_saved_issue(issue, facts.failed_aliases))
                for dst, (line, wrapper_name) in facts.wrapped.items():
                    if dst in raw[src].get("render", ()):
                        loc = f"{self.nodes[dst].repo}:{self.nodes[dst].path}:{line}"
                        self.wrapped[src].add((store._wrapper(wrapper_name), loc))
                if facts.resolvers:
                    accepted, leads, rejected, unverified = store._selected(facts, self.unavailable.keys())
                    chosen.update(("resolver", i) for i in accepted & raw[src]["resolver"])
                    self.tentative.update((src, "resolver", i) for i in leads)
                    if unverified:
                        self.unmatched[src].add((store._UNVERIFIED, 1, None))
                        self.alternatives[src].update(rejected & raw[src]["resolver"])
                    if any(not group for group in facts.resolvers.values()):
                        self.unmatched[src].add(("unresolved resolver", 2, None))
            chosen.update(("fragment", i) for i in raw[src].get("fragment", ()))
            unknown_aliases: dict[str, set[int]] = defaultdict(set)
            by_name: dict[tuple[str, str], set[int]] = defaultdict(set)
            for edge, targets in raw[src].items():
                for dst in targets:
                    item = self.nodes[dst].item
                    if dst in self.unavailable and item.kind in _ALIASED_KINDS:
                        unknown_aliases[edge].add(dst)
                    names = (
                        (item.name,)
                        if item.kind in {"component", "function", "symbol"}
                        else (item.name, *item.aliases)
                    )
                    for alias in names:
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
                        self.unmatched[src].add(("endpoint method ambiguous", 2, "ambiguous"))
                        continue
                    if "?" in verbs or not verbs:
                        self.unmatched[src].add(("endpoint method ambiguous", 2, "ambiguous"))
                    else:
                        selected = set()
                        for i in candidates:
                            endpoints = {e.value for e in self.nodes[i].item.effects if e.action == "handles"}
                            if len(endpoints) == 1 and endpoints <= verbs:
                                selected.add(i)
                            elif len(endpoints) > 1 or not endpoints:
                                self.unmatched[src].add(("endpoint method ambiguous", 2, "ambiguous"))
                        candidates = selected
                if kind in {"render", "event", "call", "operation"} and not target.startswith("."):
                    if "#" in target:
                        self.unmatched[src].add(("unverified module or member " + kind, 2, None))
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
                    self.unmatched[src].add(("ambiguous " + kind, 2, "ambiguous"))
                    self.alternatives[src].update(candidates)
                    continue
                if not candidates and kind in {"render", "api", "operation", "store", "event", "call"}:
                    self.unmatched[src].add(("unresolved " + kind, 2, None))
                for dst in candidates:
                    chosen.add((kind, dst))
            for kind, dst in sorted(chosen, key=lambda pair: (self.nodes[pair[1]].key, pair[0])):
                self.out[src].append((kind, dst))
                self.parents[dst].append((kind, src))
            if owner.item.ambiguous:
                self.contested.add(src)
                self.unmatched[src].add(("merged declarations", 2, None))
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

    def guard_lines(self, node_id: int) -> dict[str, int]:
        """Saved condition text and source line of each `if` inside one definition."""
        sql = """SELECT n.name, min(n.line) FROM code_edges e JOIN code_nodes n ON n.node_id=e.dst
            WHERE e.src=? AND e.kind='guard' GROUP BY n.name"""
        return dict(self._conn.execute(sql, (node_id,)))

    def raw(
        self,
        direction: Literal["forward", "compressed", "backward", "render"],
        seeds: set[int],
        limit: int | None = None,
        within: set[int] | None = None,
    ) -> set[int]:
        self.check()
        sql = _WALK_SQL[direction]
        params: list[str | int] = [store._ids(seeds)]
        if direction == "compressed":
            # A previously resolved parent still points at its immediate child.
            params.append(store._ids(self.loaded - self.jumps.keys()))
        if within is not None:
            constraint = (
                " AND e.src IN (SELECT value FROM json_each(?)) LIMIT ?"
                if direction == "backward"
                else " AND e.dst IN (SELECT value FROM json_each(?)) LIMIT ?"
            )
            sql = sql.replace(" LIMIT ?", constraint)
            params.append(store._ids(within))
        cap = self.max_nodes + 1 if limit is None else limit
        return {r[0] for r in self._conn.execute(sql, (*params, cap))}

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

    def ancestors_in(
        self, starts: set[int], allowed: set[int], *, stop_kinds: AbstractSet[str] = frozenset()
    ) -> set[int]:
        seen = set(starts)
        pending = list(seen)
        for node in pending:
            if stop_kinds and self.nodes[node].item.kind in stop_kinds:
                continue
            for _, parent in self.parents[node]:
                if parent in allowed and parent not in seen:
                    seen.add(parent)
                    pending.append(parent)
        return seen

    def has_independent_route(self, child: int, excluded: int) -> bool:
        reachable: set[int] = set()
        todo = [child]
        for k in todo:
            if k == excluded or k in reachable:
                continue
            reachable.add(k)
            todo.extend(n for kind, n in self.parents[k] if kind == "render")
        return bool(self.roots(reachable))

    def focus_paths(self, root: int, candidates: set[int], probe: set[int]) -> set[int]:
        """Intersect raw routes and ancestors before loading summaries, then verify bindings."""
        forward = probe if len(probe) <= 64 else None
        parents = self.raw("backward", candidates, within=forward)
        if len(parents) > self.max_nodes:
            forward = self.raw("forward", {root})
            if len(forward) > self.max_nodes:
                raise Partial(f"both directions exceed {self.max_nodes} nodes")
            parents = self.raw("backward", candidates & forward, within=forward)
        if root not in parents:
            return set()
        path = self.raw("forward", {root}, within=parents)
        self.neighbors(path, False)
        return self.bound({root}, path)

    def focus_candidates(self, focus: str, probe: set[int]) -> set[int]:
        if len(probe) <= 64:
            self.get(probe, headers=True)
            options = probe
        elif "#" in focus:
            kind, _, key = focus.partition(":")
            options = self.named(key if kind in FOCUS and ":" in key.partition("#")[0] else focus)
            self.get(options, headers=True)
        else:
            if re.fullmatch(r"[A-Za-z0-9]+", focus):
                sql = (
                    "SELECT n.node_id FROM code_fts JOIN code_nodes n ON n.node_id=code_fts.rowid "
                    "WHERE code_fts MATCH ? AND n.name=? AND n.kind IN "
                    "('component','store','operation','fragment','symbol','function') LIMIT 101"
                )
                rows = self._conn.execute(sql, (f'name:"{focus}"', focus))
            else:
                # Punctuation and Unicode names may not produce a searchable token.
                sql = (
                    "SELECT node_id FROM code_nodes WHERE name=? AND kind IN "
                    "('component','store','operation','fragment','symbol','function') LIMIT 101"
                )
                rows = self._conn.execute(sql, (focus,))
            options = {row[0] for row in rows}
            if len(options) > 100:
                raise Partial("more than 100 names. Qualify the definition")
            self.get(options, headers=True)
        return {
            i
            for i in options
            if (n := self.nodes[i]).item.kind in FOCUS
            and focus in {n.item.name, n.key, f"{n.item.kind}:{n.key}"}
        }

    def unresolved_files(self, keys: set[int]) -> list[tuple[str, str]]:
        if not keys:
            return []
        sql = """SELECT DISTINCT w.repo_id,w.rel_path FROM code_nodes n
            JOIN code_nodes w ON w.repo_id=n.repo_id AND w.rel_path=n.rel_path AND w.kind='unresolved'
            WHERE n.node_id IN (SELECT value FROM json_each(?)) LIMIT 9"""
        return [(r, p) for r, p in self._conn.execute(sql, (store._ids(keys),))]

    def page_memories(self, path: str) -> tuple[list[str], bool]:
        return nav.list_locator_intents(self._conn, path)

    def endpoint_lines(
        self,
        target: str,
        add_gap: Callable[[str, GapTier, StatusFlag | None], None],
        note_unavailable: Callable[[set[int]], None],
    ) -> list[str]:
        matched: list[int] = []
        for idx, name in self._conn.execute(
            "SELECT node_id,name FROM code_nodes WHERE kind='api' ORDER BY name,repo_id,rel_path,line"
        ):
            self.check()
            if endpoint_matches(name, target):
                matched.append(idx)
        self.get(matched)
        lines: list[str] = []
        for idx in matched:
            if len(lines) >= 50:
                add_gap("partial: additional endpoint matches omitted", 0, None)
                break
            endpoint = self.nodes[idx]
            if idx in self.unavailable:
                note_unavailable({idx})
                continue
            lines.append(store._api_label(endpoint.item, shown(endpoint.site)))
            lines.extend(store._api_callers(self._conn, idx, endpoint.item))
        return lines

    def roots(self, keys: set[int]) -> dict[int, str]:
        routes = {i for i in keys if self.nodes[i].item.kind == "route"}
        if not routes:
            return {}
        return dict(
            self._conn.execute(
                """SELECT pn.node_id,p.route_pattern FROM page_nodes pn JOIN pages p USING(page_id)
                   WHERE pn.node_id IN (SELECT value FROM json_each(?))""",
                (store._ids(routes),),
            )
        )

    def setting(self, key: str) -> list[tuple[int, str]]:
        raw = db.meta(self._conn, "knowledge:setting:" + key)
        return msgspec.json.decode(raw, type=list[tuple[int, str]]) if raw else []

    def guard_sites(self, key: str) -> list[tuple[int, int]]:
        raw = db.meta(self._conn, "knowledge:guard:" + key)
        return msgspec.json.decode(raw, type=list[tuple[int, int]]) if raw else []

    def named(self, key: str) -> set[int]:
        file, _, name = key.partition("#")
        repo, _, path = file.partition(":")
        return {
            r[0]
            for r in self._conn.execute(
                "SELECT node_id FROM code_nodes WHERE repo_id=? AND rel_path=? AND name=?"
                " AND kind NOT IN (SELECT value FROM json_each(?))",
                (repo, path, name, _UNLINKED_JSON),
            )
        }

    def find_route(
        self, path: str, add_gap: Callable[[str, GapTier, StatusFlag | None], None]
    ) -> tuple[set[int], list[str]]:
        route_pattern(path)
        notes: list[str] = []

        def page_roots(name: str) -> set[int]:
            return {
                r[0]
                for r in self._conn.execute(
                    """SELECT node_id FROM pages JOIN page_nodes USING(page_id)
                       WHERE route_pattern=? LIMIT 101""",
                    (name,),
                )
            }

        found = page_roots(path)
        if found:
            return found, notes
        normalized = normalize_route(path)
        if "#" in path:
            notes.append("Fragment not mapped separately.")
            path = path.split("#", 1)[0]
            normalized = normalize_route(path)
        candidates = {path, normalized}
        samples = self._conn.execute(
            """SELECT route_pattern,sample_path FROM route_samples
               ORDER BY route_pattern,sample_path LIMIT 2001"""
        ).fetchall()
        if len(samples) > 2000:
            add_gap("partial sample scan", 2, None)
        candidates.update(p for p, sample in samples[:2000] if sample == path)
        for candidate in sorted(candidates):
            found.update(page_roots(candidate))
        if found:
            return found, notes
        rows = self._conn.execute(
            "SELECT route_pattern FROM pages ORDER BY route_pattern LIMIT 2001"
        ).fetchall()
        if len(rows) > 2000:
            add_gap("partial pattern scan", 2, None)
        for (p,) in rows:
            if p == normalized:
                notes.append("Saved Page without a source root. Effects unknown.")
            elif compatible_route(p, normalized):
                notes.append("Possible parameter match " + shown(declared_page_route(p)) + " (separate Page)")
            elif path.endswith(p) and p != "/":
                notes.append("Parent unknown " + shown(declared_page_route(p)))
        return set(), notes

    def search_ids(
        self,
        terms: set[str],
        primary: bool,
        add_gap: Callable[[str, GapTier, StatusFlag | None], None],
    ) -> set[int]:
        # Split names occur in FTS terms along with paths. Score in Python with a bounded 101-item heap.
        query = " OR ".join(f'"{term}"' for term in sorted(terms))
        cur = self._conn.cursor()
        cur.row_factory = None
        if primary:
            heap: list[_MaxKey] = []
            sql = """SELECT n.node_id, n.repo_id, n.rel_path, n.name
                     FROM code_fts JOIN code_nodes n ON code_fts.rowid=n.node_id
                     WHERE code_fts MATCH ? AND n.kind='component'"""
            for idx, (nid, repo, rel, name) in enumerate(cur.execute(sql, (query,))):
                if idx & 127 == 0:
                    self.check()
                if len(words(name) & terms) >= 2:
                    _push_top(heap, (repo, rel, name, nid))
            top = sorted(item.key for item in heap)
            found = [row[3] for row in top]
        else:
            matched: list[_MaxKey] = []
            fallback: list[_MaxKey] = []
            decode_aliases = _STR_LIST_DECODER.decode
            sql = """SELECT n.node_id, n.repo_id, n.rel_path, n.kind, n.name,
                            CASE WHEN instr(n.attrs,'"aliases"')>0 AND length(n.attrs) BETWEEN 1 AND ?
                                 THEN json_extract(n.attrs,'$.aliases') END
                     FROM code_fts JOIN code_nodes n ON code_fts.rowid=n.node_id
                     WHERE code_fts MATCH ?
                       AND n.kind NOT IN (SELECT value FROM json_each(?))"""
            for idx, (nid, repo, rel, kind, name, aliases_json) in enumerate(
                cur.execute(sql, (store._MAX_SUMMARY, query, _UNLINKED_JSON))
            ):
                if idx & 127 == 0:
                    self.check()
                cov = len(words(name) & terms)
                alias_hit = False
                if cov == 0 and aliases_json:
                    for alias in decode_aliases(aliases_json):
                        if words(alias) & terms:
                            alias_hit = True
                            break
                key = (-cov, repo, rel, kind, name, nid)
                if cov > 0 or alias_hit:
                    if not matched and fallback:
                        fallback.clear()
                    _push_top(matched, key)
                elif not matched:
                    _push_top(fallback, key)
            top = sorted(item.key for item in (matched or fallback))
            found = [row[5] for row in top]
        if len(found) > 100:
            add_gap("partial: additional search hits omitted", 0, None)
        return set(found[:100])

    def control_leads(
        self, terms: set[str], add_gap: Callable[[str, GapTier, StatusFlag | None], None]
    ) -> list[str]:
        needles = [tuple({t, *_REV_VARIANTS.get(t, ())}) for t in terms]
        rows = self._conn.execute("""SELECT route_pattern,intent,test_id,aria_name FROM pages p
            CROSS JOIN locator_cache l ON l.page_id=p.page_id ORDER BY route_pattern,intent LIMIT 5001""")
        result = []
        all_pages: list[str] | None = None
        for i, (path, intent, test_id, label) in enumerate(rows):
            if i == 5000:
                add_gap("partial control scan", 2, None)
                break
            raw = f"{intent} {test_id or ''} {label or ''}"
            hay = raw.casefold()
            if not all(any(n in hay for n in group) for group in needles):
                continue
            if terms <= words(raw):
                result.append(shown(declared_page_route(path)) + " Intent Locator, effects unknown")
                if ":" in path:
                    if all_pages is None:
                        sql = "SELECT route_pattern FROM pages ORDER BY route_pattern LIMIT 2000"
                        all_pages = [r[0] for r in self._conn.execute(sql)]
                    for other in all_pages:
                        if other != path and compatible_route(path, other):
                            result.append(shown(declared_page_route(other)) + " parameter-compatible only")
            if len(result) >= 5:
                break
        return result

    def descend_render(self, root: int, allowed: set[int]) -> set[int]:
        seen = {root}
        todo = [root]
        for k in todo:
            for kind, target in self.out[k]:
                if kind == "render" and target in allowed and target not in seen:
                    seen.add(target)
                    todo.append(target)
        return seen


class WorkspaceView(msgspec.Struct, frozen=True):
    graph: SourceGraph
    entries: list[tuple[_evidence.Entry, str]]
    gaps: tuple[IssueTag, ...]


def _declarations(
    conn: sqlite3.Connection, cfg: WorkspaceConfig, roots: dict[str, Path], env: _evidence.WorkspaceEnv
) -> tuple[list[tuple[_evidence.Entry, str]], list[_evidence.EvidenceGap]]:
    configured = {repo.id: Path(repo.root).expanduser() for repo in cfg.repos}
    return _evidence.read_entries(conn, roots, cfg.knowledge, configured, env)


def read_declarations(
    conn: sqlite3.Connection, cfg: WorkspaceConfig, env: _evidence.WorkspaceEnv = _evidence.DEFAULT_ENV
) -> list[tuple[_evidence.Entry, str]]:
    """The published Evidence Declarations Trace would use, each with its label."""
    return _declarations(conn, cfg, store.check_workspace(conn, cfg)[1], env)[0]


def open_workspace(
    conn: sqlite3.Connection,
    cfg: WorkspaceConfig,
    *,
    max_nodes: int,
    max_links: int,
    check: Callable[[], None],
    compress: bool = True,
    env: _evidence.WorkspaceEnv = _evidence.DEFAULT_ENV,
) -> WorkspaceView:
    generation, roots = store.check_workspace(conn, cfg)
    gaps: list[IssueTag] = []
    if any(not p.is_dir() for p in roots.values()):
        gaps.append(("Historical only. Source offline.", 1, "offline"))
    if db.meta(conn, "knowledge:gaps") not in ("", "[]"):
        gaps.append(("Missing or stale evidence input. Check declarations.", 2, "stale"))
    entries, entry_gaps = _declarations(conn, cfg, roots, env)
    gaps.extend((g.text, 1 if g.flag == "withheld" else 2, g.flag) for g in entry_gaps)
    graph = SourceGraph(
        conn, generation, max_nodes=max_nodes, max_links=max_links, check=check, compress=compress
    )
    return WorkspaceView(graph, entries, tuple(gaps))
