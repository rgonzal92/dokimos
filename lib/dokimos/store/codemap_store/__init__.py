"""Deep Source Map store: atomic sync commit, typed Page impact, and read-only queries."""

import posixpath
import re
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Set
from pathlib import Path
from typing import Any

import msgspec

from dokimos.core.config import KnowledgeInput, Repo, WorkspaceConfig
from dokimos.core.endpoints import matches as endpoint_matches
from dokimos.core.endpoints import normalize_route
from dokimos.core.models import Locator, Symbol, package_import
from dokimos.core.sanitize import shown, shown_pattern
from dokimos.store import db, evidence
from dokimos.store import navigation as nav
from dokimos.store.db import now_ms

type Seeds = list[tuple[str, Locator]]
type WarningGroup = tuple[int, str, str, str]
type FileChange = tuple[str, str, str, str, list[Symbol], Seeds]

MAX_SUMMARY = 65536
_TENTATIVE = "[tentative: name-only binding]"
UNVERIFIED = "resolver binding unverified"

REASONS = {
    "nonliteral import": "The import path is calculated at runtime.",
    "GraphQL parse failure": "The document could not be parsed.",
    "no local target": "No eligible local file matched. Check paths and Git-ignored untracked files.",
    "target excluded": "A mapped file exists outside the index. It may be ignored by Git.",
    "constructed default export unsupported": "Cannot link this instance to one local class.",
    "outside root": "The path would leave this source.",
    "multiple candidates": "More than one local target matched.",
    "no matching export": "The module has definitions but no matching export.",
    "no indexed definitions": "The module has no indexed definitions for this lookup.",
    "exported but unindexed": "The export has no matching indexed definition.",
    "export cycle": "Following exports led back to an earlier lookup.",
    "export limit": "Following exports reached the lookup limit.",
    "external re-export": "A local export points outside the resolved modules.",
    "asset import": "A JSON, SVG or PNG file matched. Asset contents are not indexed.",
    "unknown": "The link could not be classified or the saved reason is missing or unrecognized.",
    "unsupported project config": "The project settings could not be resolved safely.",
    "ambiguous project": "Multiple project configurations could apply.",
}


class MapRefreshRequired(ValueError):
    """Saved map extraction revision or generation needs a sync."""


class MapChanged(ValueError):
    """Transient conflict while assembling a generation."""


class SyncCursor(msgspec.Struct, frozen=True):
    generation: str
    upgrade: bool
    old_files: dict[tuple[str, str], str]
    previous_repos: dict[str, tuple[str, str, str | None]]
    test_files: dict[str, dict[str, int]]
    test_revision_ok: bool
    extraction_revision: int
    seeded_controls: int
    prior_interfaces: dict[str, dict[str, Any]]


class SyncResult(msgspec.Struct, frozen=True):
    knowledge_gaps: int = 0
    parsed: int = 0
    history_refreshed: bool = False
    reused: int = 0
    test_files: int = 0
    skipped_unbound: int = 0
    seeded_controls: int = 0
    files: int = 0
    pages: int = 0
    locators: int = 0
    unresolved: int = 0
    alias: int = 0
    warnings: int = 0


def wrapper(name: str) -> str:
    if name in {"memo", "React.memo", "observer"}:
        return f"wrapped component ({name})"
    return "wrapped component, permission unverified"


class Links(msgspec.Struct, omit_defaults=True):
    issues: list[str] = []
    failed_aliases: dict[str, set[str]] = {}
    tentative: set[int] = set()
    wrapped: dict[int, tuple[int, str]] = {}
    # One group per root field, including rejected candidates for availability checks.
    resolvers: dict[str, dict[int, str]] = {}


def ids(values: Iterable[int]) -> str:
    return msgspec.json.encode(list(values)).decode()


def _safe_symbol(attrs: str | None) -> Symbol | None:
    return msgspec.json.decode(attrs, type=Symbol) if attrs and len(attrs) <= MAX_SUMMARY else None


def api_label(endpoint: Symbol, anchor: str) -> str:
    return f"api {shown_pattern(endpoint.name.partition(' ')[0])} {endpoint.category} ({anchor})"


def api_callers(conn: sqlite3.Connection, node: int, endpoint: Symbol) -> list[str]:
    rows = conn.execute(
        """SELECT repo_id,rel_path,attrs FROM code_edges JOIN code_nodes ON src=node_id
         WHERE dst=? AND code_edges.kind='api' AND length(attrs) BETWEEN 1 AND ?
         ORDER BY repo_id,rel_path,line,node_id LIMIT 51""",
        (node, MAX_SUMMARY),
    )
    lines = []
    for index, (repo, path, data) in enumerate(rows):
        if index == 50:
            lines.append("partial: additional callers omitted")
            break
        for e in msgspec.json.decode(data, type=Symbol).effects:
            if (
                e.action == "requests"
                and e.value == endpoint.category
                and endpoint_matches(endpoint.name, e.subject)
            ):
                lines.append(f"caller {e.value} {shown(e.subject)} ({shown(f'{repo}:{path}:{e.line}')})")
    return lines


def selected(groups: Links, unavailable: Set[int]) -> tuple[set[int], set[int], set[int], bool]:
    accepted: set[int] = set()
    leads: set[int] = set()
    rejected: set[int] = set()
    for group in groups.resolvers.values():
        marked = {k for k, v in group.items() if v == "marked"}
        possible = marked or {k for k, v in group.items() if v == "fallback"}
        if len(possible) != 1 or not unavailable.isdisjoint(group):
            possible = set()
        accepted.update(possible)
        if not marked:
            leads.update(possible)
        rejected.update(group.keys() - possible)
    removed = rejected - accepted
    unverified = bool(
        removed and any(not accepted.intersection(group) for group in groups.resolvers.values())
    )
    return accepted, leads, removed, unverified


def check_workspace(conn: sqlite3.Connection, cfg: WorkspaceConfig) -> tuple[str, dict[str, Path]]:
    db.validate_map(conn)
    if not cfg.repos:
        raise ValueError("Configure repositories")
    roots = {repo.id: Path(repo.root).expanduser().resolve() for repo in cfg.repos}
    rows = {tuple(row) for row in conn.execute("SELECT repo_id,root,role FROM repos")}
    if {(repo.id, str(roots[repo.id]), repo.role) for repo in cfg.repos} != rows:
        raise ValueError("Repository drift")
    if db.meta(conn, "knowledge:inputs") not in ("", db.fingerprint(cfg.knowledge)):
        raise ValueError("Knowledge inputs changed")
    if conn.execute("SELECT 1 FROM code_edges LIMIT 1").fetchone():
        indexes = {row[1] for row in conn.execute("PRAGMA index_list(code_edges)")}
        if "reverse_edges" not in indexes or [
            r[2] for r in conn.execute("PRAGMA index_info(reverse_edges)")
        ] != ["dst", "src"]:
            raise ValueError("Missing edge index")
    generation = db.meta(conn, evidence.GENERATION)
    if not generation or db.meta(conn, "knowledge:revision") != str(evidence.REVISION):
        raise MapRefreshRequired("Refresh application extraction")
    return generation, roots


def propose_evidence(conn: sqlite3.Connection, cfg: WorkspaceConfig, file: Path) -> str:
    generation, roots = check_workspace(conn, cfg)
    return evidence.propose(conn, generation, roots, cfg.knowledge, file)


def _read_meta_json(conn: sqlite3.Connection, key: str, default: Any = None, *, schema: Any = Any) -> Any:
    raw = db.meta(conn, key)
    if not raw:
        return default
    return msgspec.json.decode(raw, type=schema) if schema is not Any else msgspec.json.decode(raw)


def _write_meta_json(conn: sqlite3.Connection, key: str, value: object) -> None:
    db.put(conn, key, msgspec.json.encode(value).decode())


def has_knowledge_gaps(conn: sqlite3.Connection) -> bool:
    return db.meta(conn, "knowledge:gaps") not in ("", "[]")


def knowledge_gaps(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    result = []
    for gap in _read_meta_json(conn, "knowledge:gaps", []):
        key, reason = (gap, "check declaration") if isinstance(gap, str) else gap
        result.append((key, reason if reason in evidence.GAP_REASONS else "check declaration"))
    return result


def read_history(conn: sqlite3.Connection) -> tuple[dict[str, int | None], str]:
    times = dict(conn.execute("SELECT repo_id,last_synced_ms FROM repos"))
    return times, db.meta(conn, "source:history")


def load_sync_cursor(
    conn: sqlite3.Connection, *, full: bool, extraction_revision: int, interface_schema: Any
) -> SyncCursor:
    gen = db.meta(conn, evidence.GENERATION)
    upgrade = db.meta(conn, "knowledge:revision") != str(evidence.REVISION)
    old = {(r, p): h for r, p, h in conn.execute("SELECT repo_id,rel_path,blake3_hash FROM indexed_files")}
    prev = {
        r: (root, role, head)
        for r, root, role, head in conn.execute("SELECT repo_id,root,role,head_sha FROM repos")
    }
    meta = _read_meta_json(conn, "test_extraction", {})
    ok = meta.get("revision") == extraction_revision
    prior = {} if upgrade or full else _read_meta_json(conn, "source:interfaces", {}, schema=interface_schema)
    tf = meta.get("files", {}) if ok else {}
    return SyncCursor(
        gen, upgrade, old, prev, tf, ok, extraction_revision, int(meta.get("seeded_controls", 0)), prior
    )


def repo_counts(conn: sqlite3.Connection, repo_id: str) -> tuple[int, int]:
    sql = """SELECT (SELECT count(*) FROM indexed_files WHERE repo_id=?),
                    (SELECT count(*) FROM code_nodes WHERE repo_id=?)"""
    files, nodes = conn.execute(sql, (repo_id, repo_id)).fetchone()
    return int(files), int(nodes)


def top_churn_routes(conn: sqlite3.Connection, limit: int = 10) -> list[tuple[str, int]]:
    sql = """SELECT DISTINCT route_pattern,churn_30d FROM pages JOIN page_nodes USING(page_id)
             ORDER BY churn_30d DESC,route_pattern LIMIT ?"""
    return [(route, int(count)) for route, count in conn.execute(sql, (limit,))]


def keyword_matches(conn: sqlite3.Connection, query: str, limit: int = 12) -> list[str]:
    sql = """SELECT repo_id||':'||rel_path FROM code_fts JOIN code_nodes ON node_id=code_fts.rowid
             WHERE code_fts MATCH ? AND kind NOT IN ('unresolved','function') ORDER BY rank LIMIT ?"""
    return [r[0] for r in conn.execute(sql, (query, limit))]


def setting_sites(conn: sqlite3.Connection, key: str) -> list[tuple[int, str]]:
    raw = db.meta(conn, "knowledge:setting:" + key)
    return msgspec.json.decode(raw, type=list[tuple[int, str]]) if raw else []


def guard_sites(conn: sqlite3.Connection, key: str) -> list[tuple[int, int]]:
    raw = db.meta(conn, "knowledge:guard:" + key)
    return msgspec.json.decode(raw, type=list[tuple[int, int]]) if raw else []


def jumps_for(conn: sqlite3.Connection, keys: Iterable[int]) -> dict[int, int]:
    return dict(
        conn.execute(
            """SELECT value.key_id, CAST(m.value AS INTEGER)
               FROM (SELECT value AS key_id FROM json_each(?)) value
               JOIN meta m ON m.key='knowledge:jump:' || value.key_id""",
            (ids(keys),),
        )
    )


def load_links(conn: sqlite3.Connection, keys: set[int] | None = None) -> dict[int, Links]:
    if keys is not None:
        sql = "SELECT key,value FROM meta WHERE key IN (SELECT 'source:links:'||value FROM json_each(?))"
        return {
            int(k.split(":")[-1]): msgspec.json.decode(v, type=Links)
            for k, v in conn.execute(sql, (ids(keys),))
        }
    sql = "SELECT key,value FROM meta WHERE key GLOB 'source:links:*'"
    return {int(k.split(":")[-1]): msgspec.json.decode(v, type=Links) for k, v in conn.execute(sql)}


def warning_groups(
    conn: sqlite3.Connection,
    repos: Iterable[str],
    source: int | None = None,
    details: dict[tuple[str, str, str], list[str]] | None = None,
) -> dict[WarningGroup, Counter[str]]:
    order = {repo: i for i, repo in enumerate(repos, 1)}
    if source is not None and source not in order.values():
        raise ValueError("Invalid source")
    groups: dict[WarningGroup, Counter[str]] = defaultdict(Counter)

    def add(repo: str, path: str, kind: str, reason: str, target: str = "") -> None:
        if repo not in order:
            raise ValueError("Unknown warning source")
        if source is not None and source != order[repo]:
            return
        normalized = re.sub(r"^[A-Za-z]:", "", path.replace("\\", "/"))
        if not normalized or "\0" in path or normalized.startswith("/") or ".." in normalized.split("/"):
            raise ValueError("Invalid warning path")
        stem, _, ext = path.rpartition("/")[2].rpartition(".")
        if not stem or ext not in ("ts", "tsx", "js", "jsx", "graphql", "gql", "cs"):
            ext = "other"
        label = reason if reason in REASONS else "unknown"
        groups[order[repo], ext, kind, label][path] += 1
        if details is not None:
            details.setdefault((path, kind, label), []).append(target)

    sql = """SELECT repo_id,rel_path,
        CASE WHEN length(attrs)>? OR instr(attrs,char(0)) THEN '!' ELSE attrs END
        FROM code_nodes WHERE kind='unresolved'"""
    params: tuple[int | str, ...] = (MAX_SUMMARY,)
    if source is not None:
        sql += " AND repo_id=?"
        params = (MAX_SUMMARY, next(repo for repo, n in order.items() if n == source))
    try:
        for repo, path, attrs in conn.execute(sql, params):
            item = msgspec.json.decode(attrs, type=Symbol) if attrs else None
            if item and item.kind != "unresolved":
                raise ValueError("Invalid warning")
            ref = item.name.removeprefix("link:") if item and item.name.startswith("link:") else ""
            add(repo, path, "unresolved", item.reason if item else "unknown", ref)
        aliases = _read_meta_json(conn, "source:aliases", [], schema=list[tuple[str, str, str]])
        refs: list[str] = []
        if details is not None and (saved := db.meta(conn, "source:alias-targets")):
            digest, refs = msgspec.json.decode(saved, type=tuple[str, list[str]])
            if digest != db.fingerprint(aliases) or len(refs) != len(aliases):
                refs = []
        for i, (repo, path, reason) in enumerate(aliases):
            add(repo, path, "alias", reason, refs[i].rpartition(":")[0] if refs else "")
    except (msgspec.DecodeError, RecursionError) as exc:
        raise ValueError("Invalid saved warnings") from exc
    return groups


def _save_resolvers(
    nodes: dict[int, Symbol], files: dict[int, tuple[str, str]], links: dict[int, Links]
) -> None:
    registrations = {(files[i][0], s.name) for i, s in nodes.items() if s.kind == "registration"}
    owners: dict[tuple[str, str], set[str]] = defaultdict(set)
    for i, s in nodes.items():
        if s.kind == "resolver":
            owners[files[i][0], s.owner].add(files[i][1])
    for i, facts in links.items():
        for group in facts.resolvers.values():
            for dest in group:
                target = nodes[dest]
                key = files[dest][0], target.owner
                if target.ambiguous or (target.category and target.category != nodes[i].category):
                    group[dest] = "conflict"
                elif target.category or (key in registrations and len(owners[key]) == 1):
                    group[dest] = "marked"
                else:
                    group[dest] = "fallback"


def _index_file(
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
            first.clients.extend(item.clients)
            first.spreads.extend(item.spreads)
            first.fragments.extend(item.fragments)
            for issue in item.issues:
                if issue not in first.issues:
                    first.issues.append(issue)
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


def _seed_navigation(conn: sqlite3.Connection) -> int:
    # Retire only untouched seeds. Browser hits and healed locators belong to the user.
    for seed in _read_meta_json(conn, "spec_seeds", [], schema=list[Locator]):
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
    _write_meta_json(conn, "spec_seeds", seeds)
    return len(seeds)


def _paths_from(
    graph: Mapping[int, Iterable[int]], start: set[int], *, overflow: set[int] | None = None
) -> dict[int, tuple[int, ...]]:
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
    if overflow is not None:
        overflow.update(dst for src in frontier for dst in graph.get(src, ()) if dst not in paths)
    return paths


def _forwarding(conn: sqlite3.Connection, nodes: dict[int, Symbol], outgoing: dict[int, set[int]]) -> None:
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


class _LinkState(msgspec.Struct):
    nodes: dict[int, Symbol]
    files: dict[int, tuple[str, str]]
    lookup: dict[tuple[str, str], set[int]]
    links: dict[int, Links]
    errors: dict[tuple[str, str], dict[str, str]]


def _load_symbols(
    conn: sqlite3.Connection, anchors: set[str], errors: dict[tuple[str, str], dict[str, str]]
) -> _LinkState:
    settings: dict[str, list[tuple[int, str]]] = defaultdict(list)
    guards: dict[str, list[tuple[int, int]]] = defaultdict(list)
    nodes: dict[int, Symbol] = {}
    files: dict[int, tuple[str, str]] = {}
    lookup: dict[tuple[str, str], set[int]] = defaultdict(set)
    links: dict[int, Links] = defaultdict(Links)
    for idx, repo, path, data in conn.execute(
        "SELECT node_id,repo_id,rel_path,attrs FROM code_nodes ORDER BY repo_id,rel_path,kind,name"
    ):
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
            if item.kind in {
                "component",
                "store",
                "symbol",
                "operation",
                "fragment",
                "function",
                "ts_enum",
                "value",
            }:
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
    return _LinkState(nodes, files, lookup, links, errors)


def _candidates(state: _LinkState, idx: int, target: str, kind: str) -> set[int]:
    nodes, files, lookup = state.nodes, state.files, state.lookup
    repo, path = files[idx]
    source, _, name = target.rpartition("#")
    if target in state.errors.get((repo, path), {}):
        return set()
    instance = name.startswith("new ")
    if instance:
        if not source.startswith("."):
            return set()
        name = name.removeprefix("new ")
    source_path = (
        path if source == "./" else posixpath.normpath(posixpath.join(posixpath.dirname(path), source))
    )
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


def _link_fragments(state: _LinkState) -> set[tuple[int, int, str]]:
    nodes, files, lookup, links = state.nodes, state.files, state.lookup, state.links
    fragments: dict[int, set[int]] = defaultdict(set)
    for idx, item in nodes.items():
        file = files[idx]
        interpolated = set()
        for ref in item.fragments:
            bound = {
                n
                for n in _candidates(state, idx, ref, "fragment")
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
                fragments[idx].add(next(iter(docs)))
            else:
                links[idx].issues.append("missing, cyclic or ambiguous fragment")
    edges: set[tuple[int, int, str]] = set()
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
    return edges


def _link_references(
    conn: sqlite3.Connection,
    state: _LinkState,
    aliases: dict[tuple[str, str], dict[str, list[tuple[str, str]]]],
) -> tuple[set[tuple[int, int, str]], dict[tuple[str, str, str], str]]:
    nodes, files, lookup, links, errors = state.nodes, state.files, state.lookup, state.links, state.errors
    failures: dict[tuple[str, str, str], str] = {}
    for file, refs in errors.items():
        for ref, reason in refs.items():
            for origin in aliases[file].get(ref, []):
                failures[file[0], *origin] = reason
    inventory = {(r, p) for r, p in conn.execute("SELECT repo_id,rel_path FROM indexed_files")}
    inventory.update((r, posixpath.splitext(p)[0].removesuffix("/index")) for r, p in list(inventory))
    templates = {i for i, s in nodes.items() if s.kind == "api" and "{" in s.name}
    edges: set[tuple[int, int, str]] = set()
    for idx, item in nodes.items():
        repo, path = files[idx]
        file = files[idx]
        references = set(item.refs)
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
                targets = _candidates(state, idx, target, kind)
                if error or (source.startswith(".") and len(targets) != 1):
                    alias = aliases.get(file, {}).get(target)
                    reason = error or ("multiple candidates" if targets else "unknown")
                    if not error and not targets:
                        # A value can have a known definition without a proven callable body.
                        # Trace retains the unresolved use. Don't report a second, failed import.
                        if (
                            kind in {"call", "event", "render"}
                            and len(_candidates(state, idx, target, "import")) == 1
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
    return edges, failures


def _link(
    conn: sqlite3.Connection,
    churn: dict[tuple[str, str], int],
    anchors: set[str],
    aliases: dict[tuple[str, str], dict[str, list[tuple[str, str]]]],
    errors: dict[tuple[str, str], dict[str, str]],
) -> None:
    conn.execute("DELETE FROM code_nodes WHERE kind='unresolved' AND name GLOB 'link:*'")
    state = _load_symbols(conn, anchors, errors)
    conn.execute("CREATE INDEX IF NOT EXISTS reverse_edges ON code_edges(dst,src)")
    # Re-evaluate cross-file evidence but write only the edge delta.
    edges, failures = _link_references(conn, state, aliases)
    edges.update(_link_fragments(state))
    _save_resolvers(state.nodes, state.files, state.links)
    conn.execute("DELETE FROM meta WHERE key GLOB 'source:links:*'")
    conn.executemany(
        "INSERT INTO meta VALUES(?,?)",
        (("source:links:" + str(i), msgspec.json.encode(v).decode()) for i, v in state.links.items()),
    )
    alias_rows = [(r, p, v) for (r, p, _), v in failures.items()]
    _write_meta_json(conn, "source:aliases", alias_rows)
    _write_meta_json(
        conn, "source:alias-targets", (db.fingerprint(alias_rows), [ref for _, _, ref in failures])
    )
    existing = {(i, j, k) for i, j, k in conn.execute("SELECT src,dst,kind FROM code_edges")}
    conn.executemany("DELETE FROM code_edges WHERE src=? AND dst=? AND kind=?", existing - edges)
    conn.executemany("INSERT INTO code_edges VALUES(?,?,?)", sorted(edges - existing))
    outgoing: dict[int, set[int]] = defaultdict(set)
    for src, dst, _ in edges:
        outgoing[src].add(dst)
    _forwarding(conn, state.nodes, outgoing)
    conn.execute("UPDATE pages SET churn_30d=0")
    for page, start in conn.execute("SELECT page_id,node_id FROM page_nodes"):
        count = sum(churn.get(file, 0) for file in {state.files[n] for n in _paths_from(outgoing, {start})})
        conn.execute("UPDATE pages SET churn_30d=max(churn_30d,?) WHERE page_id=?", (count, page))


def commit_sync(
    conn: sqlite3.Connection,
    cursor: SyncCursor,
    *,
    refresh: bool,
    fingerprint: str,
    repos: tuple[Repo, ...],
    knowledge: tuple[KnowledgeInput, ...],
    prepared: evidence.Prepared,
    updated_repos: dict[str, tuple[str, str, str | None]],
    deleted_files: Iterable[tuple[str, str]],
    changes: list[FileChange],
    interfaces: dict[str, dict[str, Any]],
    churn: dict[tuple[str, str], int],
    history: dict[str, str],
    aliases: dict[tuple[str, str], dict[str, list[tuple[str, str]]]],
    errors: dict[tuple[str, str], dict[str, str]],
    test_files: dict[str, dict[str, int]],
    reused: int,
) -> SyncResult:
    seeded = cursor.seeded_controls
    if refresh:
        with db.write(conn):
            if (
                db.meta(conn, evidence.GENERATION) != cursor.generation
                or evidence.publish(conn, prepared.entries) != prepared.published
            ):
                raise MapChanged("Concurrent map update")
            if not evidence.verify_entries(prepared.entries, repos, updated_repos):
                raise MapChanged("Evidence changed")
            saved = db.now_ms()
            db.put(conn, evidence.GENERATION, fingerprint)
            db.put(conn, "knowledge:revision", str(evidence.REVISION))
            db.put(conn, "knowledge:inputs", db.fingerprint(knowledge))
            db.put(conn, evidence.PUBLISHED, prepared.published)
            _write_meta_json(conn, "knowledge:gaps", prepared.gaps)
            _write_meta_json(conn, "source:history", (saved, history))
            conn.executemany(
                "DELETE FROM repos WHERE repo_id=?",
                [(r,) for r in set(cursor.previous_repos) - updated_repos.keys()],
            )
            conn.executemany(
                """INSERT INTO repos VALUES(?,?,?,?,?) ON CONFLICT(repo_id) DO UPDATE SET
                root=excluded.root,role=excluded.role,head_sha=excluded.head_sha,
                last_synced_ms=excluded.last_synced_ms""",
                [(k, *v, saved) for k, v in updated_repos.items()],
            )
            conn.executemany("DELETE FROM indexed_files WHERE repo_id=? AND rel_path=?", deleted_files)
            for change in changes:
                _index_file(conn, *change)
            _write_meta_json(conn, "source:interfaces", interfaces)
            _link(conn, churn, {e.fact.subject for e in prepared.entries}, aliases, errors)
            seeded = _seed_navigation(conn)
            _write_meta_json(
                conn,
                "test_extraction",
                {"revision": cursor.extraction_revision, "files": test_files, "seeded_controls": seeded},
            )
    u, a, f, p, loc = conn.execute(
        """SELECT (SELECT count(*) FROM code_nodes WHERE kind='unresolved'),
                  coalesce((SELECT json_array_length(value) FROM meta WHERE key='source:aliases'),0),
                  (SELECT count(*) FROM indexed_files),
                  (SELECT count(DISTINCT page_id) FROM page_nodes),
                  (SELECT count(*) FROM locator_cache)"""
    ).fetchone()
    nt = sum(map(len, test_files.values()))
    ns = sum(sum(d.values()) for d in test_files.values())
    return SyncResult(
        len(prepared.gaps), len(changes), refresh, reused, nt, ns, seeded, f, p, loc, u, a, u + a
    )


from dokimos.store.codemap_store._impact import Impact as Impact  # noqa: E402
from dokimos.store.codemap_store._impact import ImpactedPage as ImpactedPage  # noqa: E402
from dokimos.store.codemap_store._impact import compute_impact as compute_impact  # noqa: E402
