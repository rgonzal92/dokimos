"""Link saved symbols: the one reference linker behind every relink."""

import posixpath
import sqlite3
from collections import defaultdict
from collections.abc import Mapping
from functools import lru_cache, partial

import msgspec

from dokimos.core.models import AliasOrigin, Symbol
from dokimos.store import db
from dokimos.store.codemap_store import _applications, _base, _readers
from dokimos.store.codemap_store._lookup import LOCAL_KINDS, LinkState, candidates, load_symbols, rel_module

type _Aliases = dict[tuple[str, str], dict[str, list[AliasOrigin]]]

_CODE_KINDS = frozenset({"render", "event", "call", "import"})
_BINDING_KINDS = _CODE_KINDS | {"operation"}


def _bind_fragments(state: LinkState) -> dict[int, set[int]]:
    nodes, files, links = state.nodes, state.files, state.links
    fragments: dict[int, set[int]] = defaultdict(set)
    for idx, item in nodes.items():
        if not (item.fragments or item.spreads):
            continue
        file = files[idx]
        interpolated = set()
        for ref in item.fragments:
            raw = candidates(state, file, ref, "fragment")
            bound = {n for n in raw if ref.startswith(".") or "#" not in ref and files[n] == file}
            if not bound:
                links[idx].issues.append("unresolved fragment interpolation")
            interpolated.update(bound)
        for spread in set(item.spreads):
            docs = {
                n
                for n in state.lookup["fragment", spread.lower()]
                if nodes[n].name == spread
                and (n in interpolated or files[n] == file and nodes[n].owner == item.owner)
            }
            if len(docs) == 1 and idx not in docs and not nodes[next(iter(docs))].ambiguous:
                fragments[idx].add(next(iter(docs)))
            else:
                links[idx].issues.append("missing, cyclic or ambiguous fragment")
    return fragments


def _link_fragments(state: LinkState) -> set[tuple[int, int, str]]:
    fragments = _bind_fragments(state)
    edges: set[tuple[int, int, str]] = set()
    for src, targets in fragments.items():
        visited: set[int] = set()
        pending = list(targets)
        while pending and len(visited) < 256:
            dest = pending.pop()
            if dest == src:
                state.links[src].issues.append("cyclic fragment")
                break
            if dest not in visited:
                visited.add(dest)
                pending.extend(fragments.get(dest, ()))
        else:
            if pending:
                state.links[src].issues.append("fragment traversal limit")
            else:
                edges.update((src, dest, "fragment") for dest in targets)
    return edges


class _References:
    """Resolve every symbol's references to edges, and classify the ones that cannot be resolved."""

    def __init__(self, conn: sqlite3.Connection, state: LinkState, aliases: _Aliases) -> None:
        self.conn, self.state, self.aliases = conn, state, aliases
        self.edges: set[tuple[int, int, str]] = set()
        self.failures: dict[tuple[str, AliasOrigin], str] = {}
        for file, refs in state.errors.items():
            for ref, reason in refs.items():
                for origin in aliases.get(file, {}).get(ref, []):
                    self.failures[file[0], origin] = reason
        paths = [(r, p) for r, p in conn.execute("SELECT repo_id,rel_path FROM indexed_files")]
        self.inventory = {*paths, *((r, posixpath.splitext(p)[0].removesuffix("/index")) for r, p in paths)}
        self.apps = _applications.Applications(conn, state)
        self.resolve = lru_cache(maxsize=4096)(partial(candidates, state))

    def link(self) -> None:
        for idx, item in self.state.nodes.items():
            references = set(item.refs)
            for kind, target in sorted(references):
                if kind == "import" and ("operation", target) in references:
                    continue
                targets = self._targets(idx, kind, target)
                if targets is None:
                    continue
                if kind in _BINDING_KINDS:
                    self._qualify(idx, target, targets)
                if kind == "resolver":
                    self.state.links[idx].resolvers[target] = dict.fromkeys(targets, "")
                self.edges.update((idx, dst, kind) for dst in targets if dst != idx)

    def _targets(self, idx: int, kind: str, target: str) -> set[int] | None:
        """Every symbol the reference may mean, or None when it is unresolved or needs no link."""
        state, file = self.state, self.state.files[idx]
        source, _, name = target.rpartition("#")
        if kind == "api":
            return self.apps.endpoints(idx, target)
        if kind == "layout":
            return _readers.layout(state, idx, target)
        if kind == "inner":
            return {n for n in state.in_file(file, name, "function") if state.nodes[n].name == name}
        if (
            source.startswith(".")
            or target in state.errors.get(file, {})
            or kind in {"operation", "store"}
            and source
            or kind in _CODE_KINDS
        ):
            return self._imported(idx, kind, target)
        if kind in LOCAL_KINDS:
            return state.local_lookup.get((file, kind, name.lower()), set())
        if kind == "store":
            return state.in_file(file, name, kind)
        return self.apps.named(idx, kind, name)

    def _imported(self, idx: int, kind: str, target: str) -> set[int] | None:
        file = self.state.files[idx]
        error = self.state.errors.get(file, {}).get(target)
        source, _, name = target.rpartition("#")
        relative = source.startswith(".")
        if name == "*" and not error:
            return None
        targets = self.resolve(file, target, kind)
        if not error and (not relative or len(targets) == 1):
            return targets
        if reason := error or self._reason(file, kind, target, targets):
            if self.aliases.get(file, {}).get(target):
                self._failed_alias(idx, target, reason)
            elif relative or error == "ambiguous project":
                _unresolved_link(self.conn, file, target, self.state.nodes[idx].line, reason)
        return None

    def _reason(self, file: tuple[str, str], kind: str, target: str, targets: set[int]) -> str:
        if targets:
            return "multiple candidates"
        # A known value may lack a proven callable body: Trace keeps the unresolved use, so
        # no second failure (test_calling_imported_value_keeps_binding_and_call_uncertainty).
        if kind in {"call", "event", "render"} and len(self.resolve(file, target, "import")) == 1:
            return ""
        base = rel_module(file[1], target.rpartition("#")[0])
        return "exported but unindexed" if (file[0], base) in self.inventory else "no local target"

    def _failed_alias(self, idx: int, target: str, reason: str) -> None:
        repo, path = file = self.state.files[idx]
        links = self.state.links[idx]
        source, _, name = target.rpartition("#")
        for origin in self.aliases[file][target]:
            self.failures[repo, origin] = reason
        notice = "configured alias unresolved — " + reason
        # Retain lookup keys for warning-only searches. Never infer a page from these.
        keys = links.failed_aliases.setdefault(notice, set())
        if name != "*":
            keys.add(name.lower())
        if source.startswith("."):
            module_path = rel_module(path, source)
            keys.update((module_path.lower(), (repo + ":" + module_path).lower()))
        else:
            keys.add(source.lower())
        if notice not in links.issues:
            links.issues.append(notice)

    def _qualify(self, idx: int, target: str, targets: set[int]) -> None:
        """Record wrapped components and name-only bindings, which Trace and Impact mark."""
        state = self.state
        source = target.rpartition("#")[0]
        wrapped = state.nodes[idx].wrapped.get(target)
        for dst in targets:
            if wrapped:
                state.links[idx].wrapped[dst] = wrapped
            if not source.startswith(".") and (source or state.files[dst] != state.files[idx]):
                state.links[idx].tentative.add(dst)


def _unresolved_link(
    conn: sqlite3.Connection, file: tuple[str, str], target: str, line: int, reason: str
) -> None:
    warning = Symbol("unresolved", "link:" + target, line, reason=reason)
    conn.execute(
        """INSERT OR IGNORE INTO code_nodes(repo_id,rel_path,kind,name,terms,line,attrs)
        VALUES(?,?,'unresolved',?,'',?,?)""",
        (*file, warning.name, line, msgspec.json.encode(warning).decode()),
    )


def _save_resolvers(nodes: dict[int, Symbol], links: dict[int, _base.Links]) -> None:
    for i, facts in links.items():
        for group in facts.resolvers.values():
            for dest in group:
                target = nodes[dest]
                compatible = target.category in ("registered", nodes[i].category)
                group[dest] = "marked" if compatible and not target.ambiguous else "conflict"


def _forwards_to(item: Symbol, dest: Symbol) -> bool:
    """Whether a function only passes its own parameters straight to one other definition."""
    if (
        item.kind != "function"
        or not item.forwards
        or item.ambiguous
        or dest.ambiguous
        or item.rules
        or len(item.effects) != 1
    ):
        return False
    call = item.effects[0]
    return (
        call.action == "calls"
        and not call.when
        and call.value == ", ".join(item.parameters)
        and "?" not in call.value
        and call.subject == dest.name
        and any(kind == "call" and ref.startswith(".") for kind, ref in item.refs)
        and all(
            kind in {"call", "import"} and ref.startswith(".") and ref.endswith("#" + call.subject)
            for kind, ref in item.refs
        )
    )


def _forwarding(conn: sqlite3.Connection, nodes: dict[int, Symbol], outgoing: dict[int, set[int]]) -> None:
    """Shortcut only pure pass-through summaries. Proof reads use the original edges."""
    steps = {
        src: dest
        for src, targets in outgoing.items()
        if len(targets) == 1 and _forwards_to(nodes[src], nodes[dest := next(iter(targets))])
    }
    conn.execute("DELETE FROM meta WHERE key GLOB 'knowledge:jump:*'")
    # Resolve shared tails once. A cycle has no eligible terminal.
    ends: dict[int, int | None] = {}
    for start in steps:
        path: set[int] = set()
        cursor = start
        while cursor in steps and cursor not in path and cursor not in ends:
            path.add(cursor)
            cursor = steps[cursor]
        end = None if cursor in path else ends.get(cursor, cursor)
        for member in path:
            ends[member] = end
    conn.executemany(
        "INSERT INTO meta VALUES(?,?)",
        (("knowledge:jump:" + str(src), str(dst)) for src, dst in ends.items() if dst and dst != steps[src]),
    )


def _load_module_aliases_and_errors(
    conn: sqlite3.Connection,
) -> tuple[_Aliases, dict[tuple[str, str], dict[str, str]]]:
    aliases: _Aliases = {}
    errors: dict[tuple[str, str], dict[str, str]] = {}
    for repo, path, raw_aliases, raw_errors in conn.execute(
        """SELECT repo_id,rel_path,
                  json_extract(module_json,'$.aliases'),
                  json_extract(module_json,'$.errors')
           FROM indexed_files
           WHERE module_json LIKE '{%'
             AND (json_type(module_json,'$.aliases') IS NOT NULL
                  OR json_type(module_json,'$.errors') IS NOT NULL)"""
    ):
        if raw_aliases:
            aliases[repo, path] = msgspec.json.decode(raw_aliases, type=dict[str, list[AliasOrigin]])
        if raw_errors:
            errors[repo, path] = msgspec.json.decode(raw_errors, type=dict[str, str])
    return aliases, errors


def _update_churn(
    conn: sqlite3.Connection,
    churn: Mapping[tuple[str, str], int],
    state: LinkState,
    outgoing: dict[int, set[int]],
) -> None:
    conn.execute("UPDATE pages SET churn_30d=0")
    if not churn:
        return
    counts: dict[int, int] = {}
    for page, start in conn.execute("SELECT page_id,node_id FROM page_nodes"):
        reached = {state.files[n] for n in _base.reachable(outgoing, {start})}
        count = sum(churn.get(file, 0) for file in reached)
        if count > counts.get(page, 0):
            counts[page] = count
    conn.executemany("UPDATE pages SET churn_30d=? WHERE page_id=?", ((n, p) for p, n in counts.items()))


def link(
    conn: sqlite3.Connection,
    churn: Mapping[tuple[str, str], int],
    anchors: set[str],
) -> None:
    conn.execute("DELETE FROM code_nodes WHERE kind='unresolved' AND name GLOB 'link:*'")
    aliases, errors = _load_module_aliases_and_errors(conn)
    state = load_symbols(conn, anchors, errors)
    conn.execute("CREATE INDEX IF NOT EXISTS reverse_edges ON code_edges(dst,src)")
    conn.execute("CREATE INDEX IF NOT EXISTS nodes_kind ON code_nodes(kind,repo_id,rel_path)")
    conn.execute("CREATE INDEX IF NOT EXISTS nodes_name_ci ON code_nodes(name COLLATE NOCASE)")
    conn.execute("CREATE INDEX IF NOT EXISTS nodes_rel_path ON code_nodes(rel_path)")
    conn.execute("CREATE INDEX IF NOT EXISTS page_nodes_node ON page_nodes(node_id)")
    # Re-evaluate cross-file evidence but write only the edge delta.
    references = _References(conn, state, aliases)
    references.link()
    edges, failures = references.edges, references.failures
    edges.update(_link_fragments(state))
    edges.update(_readers.link(state))
    _save_resolvers(state.nodes, state.links)
    conn.execute("DELETE FROM meta WHERE key GLOB 'source:links:*'")
    conn.executemany(
        "INSERT INTO meta VALUES(?,?)",
        (("source:links:" + str(i), msgspec.json.encode(v).decode()) for i, v in state.links.items()),
    )
    alias_rows = [(repo, origin.file, reason) for (repo, origin), reason in failures.items()]
    db.put_json(conn, "source:aliases", alias_rows)
    targets = [f"{origin.module}#{origin.key}:{origin.handle}" for _, origin in failures]
    db.put_json(conn, "source:alias-targets", (db.fingerprint(alias_rows), targets))
    existing = set(db.tuple_cursor(conn).execute("SELECT src,dst,kind FROM code_edges"))
    conn.executemany("DELETE FROM code_edges WHERE src=? AND dst=? AND kind=?", existing - edges)
    conn.executemany("INSERT INTO code_edges VALUES(?,?,?)", sorted(edges - existing))
    outgoing: dict[int, set[int]] = defaultdict(set)
    for src, dst, _ in edges:
        outgoing[src].add(dst)
    _forwarding(conn, state.nodes, outgoing)
    _update_churn(conn, churn, state, outgoing)
