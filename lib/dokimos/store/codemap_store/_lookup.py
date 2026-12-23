"""Index saved symbols by name and file, and find the symbols one reference can mean."""

import posixpath
import sqlite3
from collections import defaultdict
from collections.abc import Iterable
from typing import Any

import msgspec

from dokimos.core.models import Symbol, package_import
from dokimos.store import db
from dokimos.store.codemap_store import _base, _sources

_MOD_KINDS = frozenset("component store symbol operation fragment function ts_enum value".split())
LOCAL_KINDS = frozenset("guard flag storage_key query_param".split())
_FILE_ONLY_KINDS = frozenset("component function store symbol ts_enum value".split())
_VALUE_KINDS = frozenset({"ts_enum", "value"})


def _sets() -> Any:
    return msgspec.field(default_factory=lambda: defaultdict(set))


def rel_module(path: str, source: str) -> str:
    return path if source == "./" else posixpath.normpath(posixpath.join(posixpath.dirname(path), source))


class LinkState(msgspec.Struct):
    """Every linkable symbol, with the name indexes that references resolve through."""

    errors: dict[tuple[str, str], dict[str, str]]
    nodes: dict[int, Symbol] = {}
    files: dict[int, tuple[str, str]] = {}
    lookup: dict[tuple[str, str], set[int]] = _sets()
    by_repo_import: dict[tuple[str, str], set[int]] = _sets()
    by_file: dict[str, dict[str, list[int]]] = {}
    local_lookup: dict[tuple[tuple[str, str], str, str], set[int]] = _sets()
    links: dict[int, _base.Links] = msgspec.field(default_factory=lambda: defaultdict(_base.Links))

    def open_file(self, repo: str, path: str) -> dict[str, list[int]]:
        """Start one file's name index, shared by every path that imports can use for it."""
        names: dict[str, list[int]] = defaultdict(list)
        module = repo + ":" + posixpath.splitext(path)[0]
        self.by_file[repo + ":" + path] = names
        self.by_file[module] = names
        if module.endswith("/index"):
            self.by_file[module[:-6]] = names
        return names

    def index_names(self, idx: int, item: Symbol, names: dict[str, list[int]]) -> None:
        kind, file = item.kind, self.files[idx]
        in_mod = kind in _MOD_KINDS
        is_local = kind in LOCAL_KINDS
        in_lookup = not is_local and kind not in _FILE_ONLY_KINDS
        for name in (item.name, *item.aliases):
            low = name.lower()
            if in_lookup:
                self.lookup[kind, low].add(idx)
            elif is_local:
                self.local_lookup[file, kind, low].add(idx)
            if in_mod:
                if kind not in _VALUE_KINDS:
                    self.by_repo_import[file[0], low].add(idx)
                names[low].append(idx)

    def in_file(self, file: tuple[str, str], name: str, kind: str) -> set[int]:
        names = self.by_file.get(":".join(file), {})
        return {n for n in names.get(name.lower(), ()) if self.nodes[n].kind == kind}


class _Conditions(msgspec.Struct):
    """Where each setting and guard is used, saved for Trace."""

    settings: dict[str, list[tuple[int, str]]] = msgspec.field(default_factory=lambda: defaultdict(list))
    guards: dict[str, list[tuple[int, int]]] = msgspec.field(default_factory=lambda: defaultdict(list))

    def note(self, idx: int, item: Symbol) -> None:
        for slot, key in _sources.symbol_guards(item):
            hits = self.guards[key]
            if len(hits) <= 5:
                hits.append((idx, slot) if len(hits) < 5 else (-1, -1))
        for setting, action in _sources.symbol_settings(item):
            self.settings[setting].append((idx, action))

    def save(self, conn: sqlite3.Connection) -> None:
        for prefix, found in (("knowledge:setting:", self.settings), ("knowledge:guard:", self.guards)):
            conn.execute("DELETE FROM meta WHERE key GLOB ?", (prefix + "*",))
            conn.executemany(
                "INSERT INTO meta VALUES(?,?)",
                ((prefix + k, msgspec.json.encode(v).decode()) for k, v in found.items()),
            )


def load_symbols(
    conn: sqlite3.Connection, anchors: set[str], errors: dict[tuple[str, str], dict[str, str]]
) -> LinkState:
    state, conditions = LinkState(errors), _Conditions()
    previous: tuple[str, str] | None = None
    names: dict[str, list[int]] = {}
    cur = db.tuple_cursor(conn)
    decode = _base.SYM_DECODER.decode
    for idx, repo, path, data in cur.execute(
        """SELECT node_id,repo_id,rel_path,attrs FROM code_nodes
           WHERE kind NOT IN (SELECT value FROM json_each(?)) ORDER BY repo_id,rel_path,kind,name""",
        (_base.SEARCH_ONLY_JSON,),
    ):
        item = decode(data)
        # Never group a forwarder with evidence on its own definition (test_forwarding_preserves_evidence).
        if item.forwards and f"{repo}:{path}#{item.name}" in anchors:
            item.forwards = False
        conditions.note(idx, item)
        if item.issues:
            state.links[idx].issues.extend(item.issues)
        file = repo, path
        if previous != file:
            previous = file
            names = state.open_file(repo, path)
        state.nodes[idx] = item
        state.files[idx] = file
        state.index_names(idx, item, names)
    conditions.save(conn)
    return state


def _match_pool(
    nodes: dict[int, Symbol],
    pool: Iterable[int],
    name: str,
    kind: str,
    instance: bool,
    *,
    allow_values: bool,
) -> set[int]:
    matches = set()
    for n in pool:
        dest = nodes[n]
        if instance and dest.kind not in {"component", "store"}:
            continue
        if dest.kind in _VALUE_KINDS and not allow_values:
            continue
        if instance or dest.kind in _VALUE_KINDS:
            if kind == "import" and name == dest.name and not dest.ambiguous:
                matches.add(n)
        elif dest.kind in ("operation", "fragment"):
            if kind in (dest.kind, "import") and name in dest.aliases:
                matches.add(n)
        elif (
            dest.name == name
            and kind not in ("operation", "fragment")
            and (kind != "render" or dest.kind == "component")
        ):
            matches.add(n)
    return matches


def _nearby(state: LinkState, file: tuple[str, str], name: str, kind: str) -> set[int]:
    """Match a name with no import: its own file first, then the whole source."""
    names = state.by_file.get(":".join(file), {})
    low = name.lower()
    return _match_pool(state.nodes, names.get(low, ()), name, kind, False, allow_values=False) or _match_pool(
        state.nodes, state.by_repo_import.get((file[0], low), ()), name, kind, False, allow_values=False
    )


def candidates(state: LinkState, file: tuple[str, str], target: str, kind: str) -> set[int]:
    nodes, files = state.nodes, state.files
    repo, path = file
    source, _, name = target.rpartition("#")
    instance = name.startswith("new ")
    if target in state.errors.get(file, {}) or instance and not source.startswith("."):
        return set()
    name = name.removeprefix("new ")
    if source.startswith("."):
        names = state.by_file.get(repo + ":" + rel_module(path, source), {})
        return _match_pool(nodes, names.get(name.lower(), ()), name, kind, instance, allow_values=True)
    if not source:
        return _nearby(state, file, name, kind)
    if "/" not in source and (source != "member" or kind != "call"):
        return set()
    pool: Iterable[int] = state.by_repo_import.get((repo, name.lower()), ())
    if source != "member":
        # Configured paths already resolved above. Legacy package-like workspace leads
        # need an exported peer, never private or distant UI (test_scoped_package_cannot_borrow_a_widget).
        pool = [n for n in pool if nodes[n].exported and not nodes[n].ambiguous]
        if package_import(target):
            peer = posixpath.join(posixpath.dirname(path), name)
            pool = [n for n in pool if posixpath.splitext(files[n][1])[0] == peer]
    return _match_pool(nodes, pool, name, kind, False, allow_values=False)
