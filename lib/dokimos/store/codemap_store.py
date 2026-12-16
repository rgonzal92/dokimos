"""Persist extracted facts and resolve references, including imports of changed files."""

import posixpath
import re
import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Mapping

import msgspec

from dokimos.core.endpoints import matches as endpoint_matches
from dokimos.core.models import Locator, Symbol, package_import
from dokimos.store import bindings, evidence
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
            first.wrapped.update(item.wrapped)
    for item in unique.values():
        if item.kind in ("operation", "fragment") and item.ambiguous:
            item.refs.clear()
            item.spreads.clear()
            item.issues.append("ambiguous document")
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
    anchors: set[str],
    aliases: dict[tuple[str, str], dict[str, list[tuple[str, str]]]],
    errors: dict[tuple[str, str], dict[str, str]],
) -> None:
    settings: dict[str, list[tuple[int, str]]] = defaultdict(list)
    guards: dict[str, list[tuple[int, int]]] = defaultdict(list)
    conn.execute("DELETE FROM code_nodes WHERE kind='unresolved' AND name GLOB 'link:*'")
    nodes: dict[int, Symbol] = {}
    links: dict[int, bindings.Links] = defaultdict(bindings.Links)
    failures: dict[tuple[str, str, str], str] = {}
    for file, refs in errors.items():
        for ref, reason in refs.items():
            for origin in aliases[file].get(ref, []):
                failures[file[0], *origin] = reason

    lookup: dict[tuple[str, str], set[int]] = defaultdict(set)
    files: dict[int, tuple[str, str]] = {}
    for row in conn.execute("""SELECT node_id,repo_id,rel_path,attrs FROM code_nodes
        ORDER BY repo_id,rel_path,kind,name"""):
        idx, repo, path, data = row
        item = msgspec.json.decode(data, type=Symbol)
        if item.kind == "unresolved":
            continue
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
        if item.issues:
            links[idx].issues.extend(item.issues)
        nodes[idx] = item
        files[idx] = repo, path
        for name in (item.name, *item.aliases):
            lookup[item.kind, name.lower()].add(idx)
            if item.kind in (
                "component",
                "store",
                "symbol",
                "operation",
                "fragment",
                "function",
                "ts_enum",
                "value",
            ):
                if item.kind not in {"ts_enum", "value"}:
                    lookup["import", name.lower()].add(idx)
                module = repo + ":" + posixpath.splitext(path)[0]
                lookup[repo + ":" + path, name.lower()].add(idx)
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
    conn.execute("CREATE INDEX IF NOT EXISTS reverse_edges ON code_edges(dst,src)")
    outgoing: dict[int, set[int]] = defaultdict(set)
    inventory = {(r, p) for r, p in conn.execute("SELECT repo_id,rel_path FROM indexed_files")}

    inventory.update((r, posixpath.splitext(p)[0].removesuffix("/index")) for r, p in list(inventory))

    templates = {i for i, s in nodes.items() if s.kind == "api" and "{" in s.name}

    def candidates(idx: int, target: str, kind: str) -> set[int]:
        repo, path = files[idx]
        source, _, name = target.rpartition("#")
        if target in errors.get((repo, path), {}):
            return set()
        instance = name.startswith("new ")
        if instance:
            if not source.startswith("."):
                return set()
            name = name.removeprefix("new ")
        if source == "./":
            source_path = path
        else:
            source_path = posixpath.normpath(posixpath.join(posixpath.dirname(path), source))
        if source.startswith("."):
            pool = lookup.get((repo + ":" + source_path, name.lower()), set())
        else:
            if source and "/" not in source and (source != "member" or kind != "call"):
                return set()
            pool = {n for n in lookup.get(("import", name.lower()), set()) if files[n][0] == repo}
            if source and source != "member":
                # Configured paths already resolved above. Legacy package-like workspace
                # leads require an exported peer module, never private or distant UI names.
                pool = {n for n in pool if nodes[n].exported and not nodes[n].ambiguous}
                if package_import(target):
                    peer = posixpath.join(posixpath.dirname(path), name)
                    pool = {n for n in pool if posixpath.splitext(files[n][1])[0] == peer}
        matches = set()
        for n in pool:
            dest = nodes[n]
            if instance and dest.kind not in {"component", "store"}:
                continue
            if instance or dest.kind in {"ts_enum", "value"}:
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
        if not source:
            return {n for n in matches if files[n] == files[idx]} or matches
        return matches

    # Re-evaluate cross-file evidence but write only the edge delta.
    edges: set[tuple[int, int, str]] = set()
    fragments: dict[int, set[int]] = defaultdict(set)
    for idx, item in nodes.items():
        repo, path = files[idx]
        file = files[idx]
        references = set(item.refs)
        interpolated = set()
        for ref in item.fragments:
            bound = {
                n
                for n in candidates(idx, ref, "fragment")
                if ref.startswith(".") or "#" not in ref and files[n] == file
            }
            if not bound:
                links[idx].issues.append("unresolved fragment interpolation")
            interpolated.update(bound)
        for spread in set(item.spreads):
            docs = {
                n
                for n in lookup["fragment", spread.lower()]
                if nodes[n].name == spread
                and (n in interpolated or files[n] == file and nodes[n].owner == item.owner)
            }
            if len(docs) == 1 and idx not in docs and not nodes[next(iter(docs))].ambiguous:
                dst = next(iter(docs))
                fragments[idx].add(dst)
            else:
                links[idx].issues.append("missing, cyclic or ambiguous fragment")
        for kind, target in sorted(references):
            if kind == "import" and ("operation", target) in references:
                continue
            source, _, name = target.rpartition("#")
            error = errors.get(file, {}).get(target)
            if kind == "api":
                targets = set()
                if target.startswith("/"):
                    pool = lookup.get(("api", target.lower()), set()) or {
                        i for i in templates if endpoint_matches(nodes[i].name, target)
                    }
                    for verb in {
                        e.value for e in item.effects if e.action == "requests" and e.subject == target
                    }:
                        actions = {i for i in pool if nodes[i].category == verb}
                        if len(actions) == 1 and not nodes[next(iter(actions))].ambiguous:
                            targets.update(actions)
                        elif actions:
                            links[idx].issues.append("endpoint method ambiguous")
            elif kind == "inner":
                targets = {
                    n for n in lookup["function", name.lower()] if files[n] == file and nodes[n].name == name
                }
            elif (
                source.startswith(".")
                or error
                or kind in {"operation", "store"}
                and source
                or kind in {"render", "event", "call", "import"}
            ):
                if name == "*" and not error:
                    continue
                targets = candidates(idx, target, kind)
                if error or (source.startswith(".") and len(targets) != 1):
                    alias = aliases.get(file, {}).get(target)
                    reason = error or ("multiple candidates" if targets else "unknown")
                    if not error and not targets:
                        # A value can have a known definition without a proven callable body.
                        # Trace retains the unresolved use. Don't report a second, failed import.
                        if (
                            kind in {"call", "event", "render"}
                            and len(candidates(idx, target, "import")) == 1
                        ):
                            continue
                        base = (
                            path
                            if source == "./"
                            else posixpath.normpath(posixpath.join(posixpath.dirname(path), source))
                        )
                        reason = "exported but unindexed" if (repo, base) in inventory else "no local target"
                    if alias:
                        for origin in alias:
                            failures[repo, *origin] = reason
                        notice = "configured alias unresolved — " + reason
                        # Retain lookup keys for warning-only searches. Never infer a page from these.
                        keys = links[idx].failed_aliases.setdefault(notice, set())
                        if name != "*":
                            keys.add(name.lower())
                        if source.startswith("."):
                            module_path = posixpath.normpath(posixpath.join(posixpath.dirname(path), source))
                            keys.update((module_path.lower(), (repo + ":" + module_path).lower()))
                        else:
                            keys.add(source.lower())
                        if notice not in links[idx].issues:
                            links[idx].issues.append(notice)
                    elif source.startswith("."):
                        warning = Symbol("unresolved", "link:" + target, item.line, reason=reason)
                        conn.execute(
                            """INSERT OR IGNORE INTO code_nodes(repo_id,rel_path,kind,name,terms,line,attrs)
                            VALUES(?,?,'unresolved',?,'',?,?)""",
                            (repo, path, warning.name, item.line, msgspec.json.encode(warning).decode()),
                        )
                    continue
            else:
                targets = lookup.get((kind, name.lower()), set())
            if kind in {"render", "event", "call", "import", "operation"}:
                for dst in targets:
                    if target in item.wrapped:
                        links[idx].wrapped[dst] = item.wrapped[target]
                    if not source.startswith(".") and (source or files[dst] != file):
                        links[idx].tentative.add(dst)
            if kind in {"guard", "flag", "storage_key", "query_param"} or kind == "store" and not source:
                targets = {n for n in targets if files[n] == file}
            if kind == "resolver":
                links[idx].resolvers[target] = dict.fromkeys(targets, "")
            for dst in targets - {idx}:
                edges.add((idx, dst, kind))
    for src, targets in fragments.items():
        visited: set[int] = set()
        pending = list(targets)
        while pending and len(visited) < 256:
            dest = pending.pop()
            if dest == src:
                links[src].issues.append("cyclic fragment")
                break
            if dest not in visited:
                visited.add(dest)
                pending.extend(fragments.get(dest, ()))
        else:
            if pending:
                links[src].issues.append("fragment traversal limit")
            else:
                edges.update((src, dest, "fragment") for dest in targets)
    bindings.save_resolvers(nodes, files, links)
    conn.execute("DELETE FROM meta WHERE key GLOB 'source:links:*'")
    conn.executemany(
        "INSERT INTO meta VALUES(?,?)",
        (("source:links:" + str(i), msgspec.json.encode(v).decode()) for i, v in links.items()),
    )
    alias_rows = [(r, p, v) for (r, p, _), v in failures.items()]
    evidence.put(conn, "source:aliases", msgspec.json.encode(alias_rows).decode())
    evidence.put(
        conn,
        "source:alias-targets",
        msgspec.json.encode((evidence.fingerprint(alias_rows), [ref for _, _, ref in failures])).decode(),
    )
    existing = {(i, j, k) for i, j, k in conn.execute("SELECT src,dst,kind FROM code_edges")}
    conn.executemany("DELETE FROM code_edges WHERE src=? AND dst=? AND kind=?", existing - edges)
    conn.executemany("INSERT INTO code_edges VALUES(?,?,?)", sorted(edges - existing))
    for src, dst, _ in edges:
        outgoing[src].add(dst)
    forwarding(conn, nodes, outgoing)
    conn.execute("UPDATE pages SET churn_30d=0")
    for page, start in conn.execute("SELECT page_id,node_id FROM page_nodes"):
        seen = paths_from(outgoing, {start})
        count = sum(churn.get(file, 0) for file in {files[n] for n in seen})
        conn.execute("UPDATE pages SET churn_30d=max(churn_30d,?) WHERE page_id=?", (count, page))
