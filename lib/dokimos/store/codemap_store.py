"""Persist extracted facts and resolve references, including imports of changed files."""

import posixpath
import re
import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Mapping

import msgspec

from dokimos.core.models import Locator, Symbol
from dokimos.store import navigation as nav
from dokimos.store.db import now_ms
from dokimos.store.findings import normalize_route

type Seeds = list[tuple[str, Locator]]


def index_file(
    conn: sqlite3.Connection,
    repo: str,
    path: str,
    digest: str,
    lang: str,
    symbols: list[Symbol],
    seeds: Seeds,
) -> None:
    conn.execute(
        "INSERT INTO indexed_files VALUES (?,?,?,?,?,?)",
        (repo, path, digest, lang, now_ms(), msgspec.json.encode(seeds).decode() if seeds else None),
    )
    unique: dict[tuple[str, str], Symbol] = {}
    for item in symbols:
        first = unique.setdefault((item.kind, item.name), item)
        if first is not item:
            first.ambiguous = True
            first.effects.extend(item.effects)
            first.refs.extend(item.refs)
            first.rules.extend(item.rules)
            first.aliases.extend(item.aliases)
    for item in unique.values():
        item.refs = list(dict.fromkeys(item.refs))
        # One representative effect per property and owner, preferring a conditional render.
        representative: dict[str, int] = {}
        for slot, effect in enumerate(item.effects):
            for key in effect.guards:
                if key not in representative or (
                    effect.action == "renders" and item.effects[representative[key]].action != "renders"
                ):
                    representative[key] = slot
            effect.guards = ()
        for key, slot in representative.items():
            item.effects[slot].guards += (key,)
        terms = re.sub(
            r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])|(?<=[A-Za-z])(?=\d)|[_/.-]",
            " ",
            " ".join([path, item.name, *item.aliases]),
        )
        node_id = conn.execute(
            "INSERT INTO code_nodes(repo_id,rel_path,kind,name,terms,line,attrs) VALUES(?,?,?,?,?,?,?)",
            (repo, path, item.kind, item.name, terms, item.line, msgspec.json.encode(item).decode()),
        ).lastrowid
        conn.executemany(
            "INSERT OR IGNORE INTO schema_constraints(node_id,field,rule,value) VALUES(?,?,?,?)",
            ((node_id, *rule) for rule in item.rules),
        )
        if item.kind == "route":
            conn.execute("INSERT INTO page_nodes VALUES(?,?)", (nav.ensure_page(conn, item.name), node_id))


def seed_navigation(conn: sqlite3.Connection) -> int:
    # Retire only untouched seeds. Browser hits and healed locators belong to the user.
    prior = conn.execute("SELECT value FROM meta WHERE key='spec_seeds'").fetchone()
    if prior:
        for seed in msgspec.json.decode(prior[0], type=list[Locator]):
            if nav.get_locator(conn, seed.page_id, seed.intent) == seed:
                conn.execute(
                    "DELETE FROM locator_cache WHERE page_id=? AND intent=? AND hit_count=0 AND heal_count=0",
                    (seed.page_id, seed.intent),
                )
    conn.execute("DELETE FROM route_samples WHERE source='playwright'")
    candidates: dict[tuple[int, str], set[Locator]] = defaultdict(set)
    seeds = []
    for row in conn.execute("SELECT module_json FROM indexed_files WHERE module_json IS NOT NULL ORDER BY 1"):
        for path, locator in msgspec.json.decode(row[0], type=Seeds):
            route = normalize_route(path)
            page_id = nav.ensure_page(conn, route)
            if not locator.intent:
                conn.execute(
                    "INSERT OR IGNORE INTO route_samples VALUES(?,?,'playwright',?)",
                    (route, path, now_ms()),
                )
            else:
                candidates[page_id, locator.intent].add(msgspec.structs.replace(locator, page_id=page_id))
    for (page_id, intent), options in candidates.items():
        if len(options) == 1 and not nav.get_locator(conn, page_id, intent):
            saved = options.pop()
            nav.upsert_locator(conn, saved)
            seeds.append(saved)
    conn.execute("INSERT OR REPLACE INTO meta VALUES('spec_seeds',?)", (msgspec.json.encode(seeds).decode(),))
    return len(seeds)


def paths_from(graph: Mapping[int, Iterable[int]], start: set[int]) -> dict[int, tuple[int, ...]]:
    paths: dict[int, tuple[int, ...]] = {n: (n,) for n in sorted(start)}
    frontier = list(paths)
    for _ in range(6):
        following = []
        for src in frontier:
            for dst in graph.get(src, ()):
                if dst not in paths:
                    paths[dst] = (*paths[src], dst)
                    following.append(dst)
        frontier = following
    return paths


def names_in(conn: sqlite3.Connection, touched: set[tuple[str, str]]) -> set[str]:
    names: set[str] = set()
    for file in touched:
        for (data,) in conn.execute("SELECT attrs FROM code_nodes WHERE repo_id=? AND rel_path=?", file):
            item = msgspec.json.decode(data, type=Symbol)
            names.update(n.lower() for n in (item.name, *item.aliases))
    return names


def forwarding(conn: sqlite3.Connection, nodes: dict[int, Symbol], outgoing: dict[int, set[int]]) -> None:
    """Shortcut only pure pass-through summaries. Proof reads use the original edges."""
    steps = {}
    for src, targets in outgoing.items():
        item = nodes[src]
        if (
            item.kind != "function"
            or not item.forwards
            or item.ambiguous
            or item.rules
            or len(targets) != 1
            or len(item.effects) != 1
        ):
            continue
        call = item.effects[0]
        dest = next(iter(targets))
        if (
            call.action == "calls"
            and not call.when
            and call.value == ", ".join(item.parameters)
            and "?" not in call.value
            and call.subject == nodes[dest].name
            and not nodes[dest].ambiguous
            and any(kind == "call" and ref.startswith(".") for kind, ref in item.refs)
            and all(
                kind in {"call", "import"} and ref.startswith(".") and ref.endswith("#" + call.subject)
                for kind, ref in item.refs
            )
        ):
            steps[src] = dest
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


def link(
    conn: sqlite3.Connection,
    churn: dict[tuple[str, str], int],
    touched: set[tuple[str, str]],
    dirty: set[str],
    full: bool,
    anchors: set[str],
) -> None:
    settings: dict[str, list[tuple[int, str]]] = defaultdict(list)
    guards: dict[str, list[tuple[int, int]]] = defaultdict(list)
    conn.execute("DELETE FROM code_nodes WHERE kind='unresolved' AND name GLOB 'link:*'")
    nodes = {}
    lookup: dict[tuple[str, str], set[int]] = defaultdict(set)
    files: dict[int, tuple[str, str]] = {}
    for row in conn.execute("""SELECT node_id,repo_id,rel_path,attrs FROM code_nodes
        ORDER BY repo_id,rel_path,kind,name"""):
        idx, repo, path, data = row
        item = msgspec.json.decode(data, type=Symbol)
        if item.kind == "unresolved":
            continue
        if (repo, path) in touched:
            dirty.update(n.lower() for n in (item.name, *item.aliases))
        # Never group a forwarding call that has evidence attached to its own definition.
        if item.forwards and f"{repo}:{path}#{item.name}" in anchors:
            item.forwards = False
        for slot, effect in enumerate(item.effects):
            for key in effect.guards:
                hits = guards[key]
                if len(hits) < 5:
                    hits.append((idx, slot))
                elif len(hits) == 5:
                    hits.append((-1, -1))  # An overflow marker, never a candidate.
            if effect.action in {"reads", "writes"} and effect.subject != "?":
                settings[effect.subject].append((idx, effect.action))
        nodes[idx] = item
        files[idx] = repo, path
        for name in (item.name, *item.aliases):
            lookup[item.kind, name.lower()].add(idx)
            if item.kind in ("component", "store", "symbol", "operation", "function"):
                lookup["import", name.lower()].add(idx)
                module = repo + ":" + posixpath.splitext(path)[0]
                lookup[module, name.lower()].add(idx)
                lookup[module.removesuffix("/index"), name.lower()].add(idx)
    conn.execute("DELETE FROM meta WHERE key GLOB 'knowledge:setting:*'")
    conn.executemany(
        "INSERT INTO meta VALUES(?,?)",
        (("knowledge:setting:" + k, msgspec.json.encode(v).decode()) for k, v in settings.items()),
    )
    conn.execute("DELETE FROM meta WHERE key GLOB 'knowledge:guard:*'")
    conn.executemany(
        "INSERT INTO meta VALUES(?,?)",
        (("knowledge:guard:" + k, msgspec.json.encode(v).decode()) for k, v in guards.items()),
    )
    if full:
        conn.execute("DELETE FROM code_edges")
    conn.execute("CREATE INDEX IF NOT EXISTS reverse_edges ON code_edges(dst,src)")
    outgoing: dict[int, set[int]] = defaultdict(set)
    for idx, item in nodes.items():
        repo, path = files[idx]
        changed = (
            full
            or files[idx] in touched
            or any(ref.rpartition("#")[2].lower() in dirty for _, ref in item.refs)
        )
        if changed and not full:
            conn.execute("DELETE FROM code_edges WHERE src=?", (idx,))
        for kind, target in set(item.refs):
            source, _, name = target.rpartition("#")
            if kind == "inner":
                targets = {
                    n
                    for n in lookup.get(("function", name.lower()), set())
                    if files[n] == files[idx] and nodes[n].name == name
                }
            elif source.startswith("."):
                base = posixpath.normpath(posixpath.join(posixpath.dirname(path), source))
                targets = lookup.get((repo + ":" + re.sub(r"\.[jt]sx?$", "", base), name.lower()), set())
                if len(targets) != 1:
                    warning = Symbol("unresolved", "link:" + target, item.line)
                    conn.execute(
                        """INSERT OR IGNORE INTO code_nodes(repo_id,rel_path,kind,name,terms,line,attrs)
                        VALUES(?,?,'unresolved',?,'',?,?)""",
                        (repo, path, warning.name, item.line, msgspec.json.encode(warning).decode()),
                    )
                    continue
            else:
                targets = lookup.get(
                    ("import" if kind in {"render", "event", "call"} else kind, name.lower()), set()
                )
            if not changed:
                continue
            if kind in {"guard", "flag", "storage_key", "query_param"}:
                targets = {n for n in targets if files[n] == files[idx]}
            for dst in targets - {idx}:
                conn.execute("INSERT OR IGNORE INTO code_edges VALUES(?,?,?)", (idx, dst, kind))
    for src, dst in conn.execute("SELECT src,dst FROM code_edges"):
        outgoing[src].add(dst)
    forwarding(conn, nodes, outgoing)
    conn.execute("UPDATE pages SET churn_30d=0")
    for page, start in conn.execute("SELECT page_id,node_id FROM page_nodes"):
        seen = paths_from(outgoing, {start})
        count = sum(churn.get(file, 0) for file in {files[n] for n in seen})
        conn.execute("UPDATE pages SET churn_30d=max(churn_30d,?) WHERE page_id=?", (count, page))
