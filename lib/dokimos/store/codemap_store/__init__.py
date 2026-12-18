"""Deep Source Map store: atomic sync commit, typed Page impact, and read-only queries."""

import posixpath
import re
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Set
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import msgspec

from dokimos.core.config import KnowledgeInput, Repo, WorkspaceConfig
from dokimos.core.endpoints import declared_page_route, normalize_route
from dokimos.core.endpoints import matches as endpoint_matches
from dokimos.core.models import AliasOrigin, Locator, Symbol, package_import
from dokimos.core.sanitize import evidence_text, shown, shown_pattern
from dokimos.store import db
from dokimos.store import navigation as nav
from dokimos.store.codemap_store import _evidence
from dokimos.store.codemap_store._evidence import CODE_LEAD as CODE_LEAD
from dokimos.store.codemap_store._evidence import DEFAULT_ENV as DEFAULT_ENV
from dokimos.store.codemap_store._evidence import OBSERVED as OBSERVED
from dokimos.store.codemap_store._evidence import Condition as Condition
from dokimos.store.codemap_store._evidence import Entry as Entry
from dokimos.store.codemap_store._evidence import Record as Record
from dokimos.store.codemap_store._evidence import WorkspaceEnv as WorkspaceEnv
from dokimos.store.codemap_store._evidence import check_label as check_label
from dokimos.store.codemap_store._evidence import format_claim as format_claim

type Seeds = list[tuple[str, Locator]]
type TsCache = dict[str, tuple[str, int, dict[str, bool]]]
type FileStat = tuple[int, int, int, int]
type RepoStatCache = tuple[int, dict[str, FileStat]]

_MAX_SUMMARY = 65536
_TENTATIVE = "[tentative: name-only binding]"
_UNVERIFIED = "resolver binding unverified"
_TERMS = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])|(?<=[A-Za-z])(?=\d)|[_/.-]")
_MOD_KINDS = frozenset("component store symbol operation fragment function ts_enum value".split())
_LOCAL_KINDS = frozenset("guard flag storage_key query_param".split())
_FILE_ONLY_KINDS = frozenset("component function store symbol ts_enum value".split())
_VALUE_KINDS = frozenset({"ts_enum", "value"})
# Rows that only help keyword search and never link to code.
_SEARCH_ONLY_KINDS: frozenset[str] = frozenset({"unresolved", "ui_text"})
# Bind as `kind NOT IN (SELECT value FROM json_each(?))`.
_SEARCH_ONLY_JSON = msgspec.json.encode(sorted(_SEARCH_ONLY_KINDS)).decode()
_DELTA_SKIP_KINDS = frozenset({"operation", "fragment", "resolver", "registration", "api"})
_SOURCE_EXTS = (".ts", ".tsx", ".js", ".jsx", ".cs", ".graphql", ".gql")
_CODE_NODE_TRIGGERS = (
    "DROP TRIGGER IF EXISTS code_nodes_insert",
    "DROP TRIGGER IF EXISTS code_nodes_delete",
    "DROP TRIGGER IF EXISTS code_nodes_update",
)
_FULL_CLEAR_SQL = (
    "DELETE FROM code_edges",
    "DELETE FROM schema_constraints",
    "DELETE FROM page_nodes",
    "DELETE FROM code_nodes",
    "DELETE FROM indexed_files",
)
_SYM_DECODER = msgspec.json.Decoder(Symbol)


def _rel_module(path: str, source: str) -> str:
    return path if source == "./" else posixpath.normpath(posixpath.join(posixpath.dirname(path), source))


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


class RepoState(msgspec.Struct, frozen=True):
    root: str
    role: str
    head_sha: str | None


class FileExtract(msgspec.Struct, frozen=True):
    repo: str
    path: str
    digest: str
    lang: str
    symbols: list[Symbol]
    seeds: Seeds = []
    module_json: str | None = None


class SyncBatch(msgspec.Struct):
    repos: tuple[Repo, ...]
    knowledge: tuple[KnowledgeInput, ...] = ()
    full: bool = False
    updated_repos: dict[str, RepoState] = {}
    manifest: list[tuple[str, str, str]] = []
    configs: list[tuple[str, str, str]] = []
    probes: list[str] = []
    deleted_files: tuple[tuple[str, str], ...] = ()
    changes: list[FileExtract] = []
    module_updates: dict[tuple[str, str], str] = {}
    ts_cache: TsCache = {}
    file_stats: dict[str, RepoStatCache] = {}
    test_files: dict[str, dict[str, int]] = {}
    reused: int = 0
    delta_alias_clean: bool = True


class SyncCursor(msgspec.Struct, frozen=True):
    generation: str
    upgrade: bool
    old_files: dict[tuple[str, str], str]
    previous_repos: dict[str, RepoState]
    test_files: dict[str, dict[str, int]]
    test_revision_ok: bool
    extraction_revision: int
    seeded_controls: int
    ts_cache: TsCache
    file_stats: dict[str, RepoStatCache] = {}
    legacy_interfaces: bool = False
    configs_fp: str = ""
    history_state: str = "unrecorded"
    has_churn: bool = False
    ts_module_paths: dict[str, set[str]] = {}


class SyncPlan(msgspec.Struct, frozen=True):
    cursor: SyncCursor
    batch: SyncBatch
    prepared: _evidence.Prepared
    fingerprint: str
    refresh: bool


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


class HistoryStatus(msgspec.Struct, frozen=True):
    has_sources: bool
    saved_ms: int | None
    state: Literal["available", "empty", "partial", "unavailable", "unrecorded"]


class WarningEntry(msgspec.Struct, frozen=True):
    source: int
    ext: str
    kind: str
    reason: str
    path: str
    count: int
    targets: tuple[str, ...] = ()


class SyncSummary(msgspec.Struct, frozen=True):
    gaps: tuple[tuple[str, str], ...]
    repo_counts: tuple[tuple[int, int], ...]
    warnings: tuple[WarningEntry, ...]
    history: HistoryStatus
    top_churn_routes: tuple[tuple[str, int], ...]


def _wrapper(name: str) -> str:
    return (
        f"wrapped component ({name})"
        if name in {"memo", "React.memo", "observer"}
        else "wrapped component, permission unverified"
    )


class _Links(msgspec.Struct, omit_defaults=True):
    issues: list[str] = []
    failed_aliases: dict[str, set[str]] = {}
    tentative: set[int] = set()
    wrapped: dict[int, tuple[int, str]] = {}
    # One group per root field, including rejected candidates for availability checks.
    resolvers: dict[str, dict[int, str]] = {}


def _ids(values: Iterable[int]) -> str:
    return msgspec.json.encode(list(values)).decode()


def _safe_symbol(attrs: str | None) -> Symbol | None:
    return _SYM_DECODER.decode(attrs) if attrs and len(attrs) <= _MAX_SUMMARY else None


def _api_label(endpoint: Symbol, anchor: str) -> str:
    return f"api {shown_pattern(endpoint.name.partition(' ')[0])} {endpoint.category} ({anchor})"


def _api_callers(conn: sqlite3.Connection, node: int, endpoint: Symbol) -> list[str]:
    rows = conn.execute(
        """SELECT repo_id,rel_path,attrs FROM code_edges JOIN code_nodes ON src=node_id
         WHERE dst=? AND code_edges.kind='api' AND length(attrs) BETWEEN 1 AND ?
         ORDER BY repo_id,rel_path,line,node_id LIMIT 51""",
        (node, _MAX_SUMMARY),
    )
    lines = []
    for index, (repo, path, data) in enumerate(rows):
        if index == 50:
            lines.append("partial: additional callers omitted")
            break
        for e in _SYM_DECODER.decode(data).effects:
            if (
                e.action == "requests"
                and e.value == endpoint.category
                and endpoint_matches(endpoint.name, e.subject)
            ):
                lines.append(f"caller {e.value} {shown(e.subject)} ({shown(f'{repo}:{path}:{e.line}')})")
    return lines


def _selected(groups: _Links, unavailable: Set[int]) -> tuple[set[int], set[int], set[int], bool]:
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
    generation = db.meta(conn, _evidence.GENERATION)
    if not generation or db.meta(conn, "knowledge:revision") != str(_evidence.REVISION):
        raise MapRefreshRequired("Refresh application extraction")
    return generation, roots


def propose_evidence(
    conn: sqlite3.Connection, cfg: WorkspaceConfig, file: Path, *, env: WorkspaceEnv = DEFAULT_ENV
) -> str:
    generation, roots = check_workspace(conn, cfg)
    return _evidence.propose(conn, generation, roots, cfg.knowledge, file, env)


def _read_meta_json(conn: sqlite3.Connection, key: str, default: Any = None, *, schema: Any = Any) -> Any:
    raw = db.meta(conn, key)
    if not raw:
        return default
    return msgspec.json.decode(raw, type=schema) if schema is not Any else msgspec.json.decode(raw)


def _write_meta_json(conn: sqlite3.Connection, key: str, value: object) -> None:
    db.put(conn, key, msgspec.json.encode(value).decode())


def history_status(conn: sqlite3.Connection) -> HistoryStatus:
    times = dict(conn.execute("SELECT repo_id,last_synced_ms FROM repos"))
    if not times:
        return HistoryStatus(False, None, "unrecorded")
    latest = max((t for t in times.values() if t is not None and 0 <= t < 253_402_300_800_000), default=None)
    try:
        raw = db.meta(conn, "source:history")
        stamp, outcomes = msgspec.json.decode(raw, type=tuple[int, dict[str, str]])
    except (msgspec.DecodeError, RecursionError):
        return HistoryStatus(True, latest, "unrecorded")
    statuses = set(outcomes.values())
    # A previous build can replace the route counts without updating this metadata.
    if (
        stamp != latest
        or outcomes.keys() != times.keys()
        or any(t != stamp for t in times.values())
        or statuses - {"available", "empty", "unavailable"}
    ):
        return HistoryStatus(True, latest, "unrecorded")
    if "unavailable" in statuses:
        return HistoryStatus(True, latest, "partial" if len(statuses) > 1 else "unavailable")
    return HistoryStatus(True, latest, "available" if "available" in statuses else "empty")


def load_sync_cursor(conn: sqlite3.Connection, *, full: bool, extraction_revision: int) -> SyncCursor:
    gen = db.meta(conn, _evidence.GENERATION)
    upgrade = db.meta(conn, "knowledge:revision") != str(_evidence.REVISION)
    old: dict[tuple[str, str], str] = {}
    ts_module_paths: dict[str, set[str]] = defaultdict(set)
    for r, p, h, is_mod in conn.execute(
        "SELECT repo_id,rel_path,blake3_hash,"
        "CASE WHEN module_json LIKE '{%' THEN 1 ELSE 0 END FROM indexed_files"
    ):
        old[r, p] = h
        if is_mod:
            ts_module_paths[r].add(p)
    prev = {
        r: RepoState(root, role, head)
        for r, root, role, head in conn.execute("SELECT repo_id,root,role,head_sha FROM repos")
    }
    meta = _read_meta_json(conn, "test_extraction", {})
    ok = meta.get("revision") == extraction_revision
    legacy_interfaces = False if upgrade or full else bool(db.meta(conn, "source:interfaces"))
    ts_cache: TsCache = (
        {} if upgrade or full else _read_meta_json(conn, "source:ts-cache", {}, schema=TsCache)
    )
    file_stats: dict[str, RepoStatCache] = (
        {}
        if full
        else {
            k.removeprefix("source:stat:"): msgspec.json.decode(v, type=RepoStatCache)
            for k, v in conn.execute("SELECT key,value FROM meta WHERE key GLOB 'source:stat:*'")
        }
    )
    configs_fp = db.meta(conn, "source:configs-fp")
    hist = history_status(conn).state
    has_churn = bool(db.meta(conn, "source:churn"))
    tf = meta.get("files", {}) if ok else {}
    return SyncCursor(
        gen,
        upgrade,
        old,
        prev,
        tf,
        ok,
        extraction_revision,
        int(meta.get("seeded_controls", 0)),
        ts_cache,
        file_stats,
        legacy_interfaces,
        configs_fp,
        hist,
        has_churn,
        dict(ts_module_paths),
    )


def load_repo_module_paths(conn: sqlite3.Connection, repo_id: str) -> set[str]:
    return {
        r[0]
        for r in conn.execute(
            "SELECT rel_path FROM indexed_files WHERE repo_id=? AND module_json LIKE '{%'", (repo_id,)
        )
    }


def load_repo_module_raw(conn: sqlite3.Connection, repo_id: str, rel_path: str) -> str | None:
    row = conn.execute(
        "SELECT module_json FROM indexed_files WHERE repo_id=? AND rel_path=? AND module_json LIKE '{%'",
        (repo_id, rel_path),
    ).fetchone()
    return row[0] if row else None


def load_repo_modules_raw(conn: sqlite3.Connection, repo_id: str) -> dict[str, str]:
    return {
        p: raw
        for p, raw in conn.execute(
            "SELECT rel_path,module_json FROM indexed_files WHERE repo_id=? AND module_json LIKE '{%'",
            (repo_id,),
        )
    }


def load_legacy_interfaces_raw(conn: sqlite3.Connection) -> str:
    return db.meta(conn, "source:interfaces")


def prepare_sync(
    conn: sqlite3.Connection, cursor: SyncCursor, batch: SyncBatch, *, env: WorkspaceEnv = DEFAULT_ENV
) -> SyncPlan:
    b = batch
    roots = {k: Path(v.root) for k, v in b.updated_repos.items()}
    p = _evidence.prepare(conn, b.knowledge, b.repos, roots, b.manifest, env)
    repo_tuples = {k: (v.root, v.role, v.head_sha) for k, v in b.updated_repos.items()}
    fingerprint = db.fingerprint(
        _evidence.REVISION, repo_tuples, b.manifest, b.configs, b.knowledge, p.published, p.gaps, b.probes
    )
    refresh = (
        bool(b.changes or b.deleted_files)
        or b.updated_repos != cursor.previous_repos
        or b.full
        or not cursor.test_revision_ok
        or fingerprint != cursor.generation
    )
    return SyncPlan(cursor, b, p, fingerprint, refresh)


def keyword_matches(conn: sqlite3.Connection, query: str, limit: int = 12) -> list[str]:
    """Files with the best-ranked matching name or UI Text first."""
    sql = """SELECT repo_id||':'||rel_path FROM code_fts JOIN code_nodes ON node_id=code_fts.rowid
             WHERE code_fts MATCH ? AND kind NOT IN ('unresolved','function')
             GROUP BY repo_id,rel_path ORDER BY min(rank) LIMIT ?"""
    return [r[0] for r in conn.execute(sql, (query, limit))]


def _load_links(conn: sqlite3.Connection, keys: set[int]) -> dict[int, _Links]:
    sql = "SELECT key,value FROM meta WHERE key IN (SELECT 'source:links:'||value FROM json_each(?))"
    return {
        int(k.split(":")[-1]): msgspec.json.decode(v, type=_Links)
        for k, v in conn.execute(sql, (_ids(keys),))
    }


def _target_label(path: str, ref: str) -> str:
    if not ref:
        return "target unavailable"
    module, _, name = ref.rpartition("#")
    if (
        not re.fullmatch(r"@?[\w./-]+(?:\?raw)?", module)
        or not re.fullmatch(r"\w+|\*", name)
        or module.startswith("/")
    ):
        return "[withheld]"
    if module.startswith("."):
        module = posixpath.normpath(posixpath.join(posixpath.dirname(path), module))
    label = module + "#" + name
    check = label.removeprefix("@").replace("?raw", "").replace("*", "all")
    return label if shown(check) == check and evidence_text(label) == label else "[withheld]"


def warnings(
    conn: sqlite3.Connection,
    repos: Iterable[str],
    source: int | None = None,
    *,
    include_targets: bool = False,
) -> tuple[WarningEntry, ...]:
    order = {repo: i for i, repo in enumerate(repos, 1)}
    if source is not None and source not in order.values():
        raise ValueError("Invalid source")
    counts: Counter[tuple[int, str, str, str, str]] = Counter()
    targets: dict[tuple[int, str, str, str, str], list[str]] = {}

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
        key = (order[repo], ext, kind, label, path)
        counts[key] += 1
        if include_targets:
            targets.setdefault(key, []).append(target)

    sql = """SELECT repo_id,rel_path,
        CASE WHEN length(attrs)>? OR instr(attrs,char(0)) THEN '!' ELSE attrs END
        FROM code_nodes WHERE kind='unresolved'"""
    params: tuple[int | str, ...] = (_MAX_SUMMARY,)
    if source is not None:
        sql += " AND repo_id=?"
        params = (_MAX_SUMMARY, next(repo for repo, n in order.items() if n == source))
    try:
        for repo, path, attrs in conn.execute(sql, params):
            item = _SYM_DECODER.decode(attrs) if attrs else None
            if item and item.kind != "unresolved":
                raise ValueError("Invalid warning")
            ref = item.name.removeprefix("link:") if item and item.name.startswith("link:") else ""
            add(repo, path, "unresolved", item.reason if item else "unknown", ref)
        aliases = _read_meta_json(conn, "source:aliases", [], schema=list[tuple[str, str, str]])
        refs: list[str] = []
        if include_targets and (saved := db.meta(conn, "source:alias-targets")):
            digest, refs = msgspec.json.decode(saved, type=tuple[str, list[str]])
            if digest != db.fingerprint(aliases) or len(refs) != len(aliases):
                refs = []
        for i, (repo, path, reason) in enumerate(aliases):
            add(repo, path, "alias", reason, refs[i].rpartition(":")[0] if refs else "")
    except (msgspec.DecodeError, RecursionError) as exc:
        raise ValueError("Invalid saved warnings") from exc

    def make(k: tuple[int, str, str, str, str]) -> WarningEntry:
        refs = tuple(_target_label(k[4], ref) for ref in sorted(targets[k])) if include_targets else ()
        return WarningEntry(*k, counts[k], refs)

    return tuple(make(k) for k in sorted(counts))


def sync_summary(conn: sqlite3.Connection, cfg: WorkspaceConfig) -> SyncSummary:
    with db.read(conn):
        gaps: list[tuple[str, str]] = []
        for gap in _read_meta_json(conn, "knowledge:gaps", []):
            key, reason = (gap, "check declaration") if isinstance(gap, str) else gap
            gaps.append((key, reason if reason in _evidence.GAP_REASONS else "check declaration"))
        f_cnt = dict(conn.execute("SELECT repo_id, count(*) FROM indexed_files GROUP BY repo_id"))
        n_cnt = dict(conn.execute("SELECT repo_id, count(*) FROM code_nodes GROUP BY repo_id"))
        counts = tuple((int(f_cnt.get(r.id, 0)), int(n_cnt.get(r.id, 0))) for r in cfg.repos[:20])
        sql = """SELECT DISTINCT route_pattern,churn_30d FROM pages JOIN page_nodes USING(page_id)
                 ORDER BY churn_30d DESC,route_pattern LIMIT 10"""
        routes = tuple((route, int(count)) for route, count in conn.execute(sql))
        warns = warnings(conn, (r.id for r in cfg.repos))
        return SyncSummary(tuple(gaps), counts, warns, history_status(conn), routes)


def _save_resolvers(
    nodes: dict[int, Symbol], files: dict[int, tuple[str, str]], links: dict[int, _Links]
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


def _prepare_symbols(symbols: list[Symbol]) -> dict[tuple[str, str], Symbol]:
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
    return unique


def _index_file(conn: sqlite3.Connection, entry: FileExtract, saved: int) -> None:
    repo, path = entry.repo, entry.path
    stored_json = (
        entry.module_json
        if entry.module_json is not None
        else (msgspec.json.encode(entry.seeds).decode() if entry.seeds else None)
    )
    row = (repo, path, entry.digest, entry.lang, saved, stored_json)
    conn.execute("INSERT INTO indexed_files VALUES (?,?,?,?,?,?)", row)
    for item in _prepare_symbols(entry.symbols).values():
        terms = _TERMS.sub(" ", " ".join([path, item.name, *item.aliases]))
        node_id = conn.execute(
            "INSERT INTO code_nodes(repo_id,rel_path,kind,name,terms,line,attrs) VALUES(?,?,?,?,?,?,?)",
            (repo, path, item.kind, item.name, terms, item.line, msgspec.json.encode(item).decode()),
        ).lastrowid
        if item.rules:
            conn.executemany(
                "INSERT OR IGNORE INTO schema_constraints(node_id,field,rule,value) VALUES(?,?,?,?)",
                ((node_id, *rule) for rule in item.rules),
            )
        if item.kind == "route":
            conn.execute(
                "INSERT INTO page_nodes VALUES(?,?)",
                (nav.ensure_page(conn, declared_page_route(item.name)), node_id),
            )


def _seed_navigation(conn: sqlite3.Connection, stamp: int) -> int:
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
    pages: dict[str, int] = {}
    for row in conn.execute("SELECT module_json FROM indexed_files WHERE module_json LIKE '[%' ORDER BY 1"):
        for path, locator in msgspec.json.decode(row[0], type=Seeds):
            route = normalize_route(path)
            if route not in pages:
                pages[route] = nav.ensure_page(conn, route)
            page_id = pages[route]
            if not locator.intent:
                conn.execute(
                    "INSERT OR IGNORE INTO route_samples VALUES(?,?,'playwright',?)",
                    (route, path, stamp),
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
    graph: Mapping[int, Iterable[int]],
    start: set[int],
    *,
    allowed: Set[int] | None = None,
    overflow: set[int] | None = None,
    max_hops: int = 6,
    node_limit: int | None = None,
) -> dict[int, tuple[int, ...]]:
    paths: dict[int, tuple[int, ...]] = {n: (n,) for n in sorted(start)}
    frontier = list(paths)
    for _ in range(max_hops):
        following = []
        for src in frontier:
            for dst in graph.get(src, ()):
                if dst not in paths and (allowed is None or dst in allowed):
                    if node_limit is not None and len(paths) >= node_limit:
                        if overflow is not None:
                            overflow.add(-1)
                        return paths
                    paths[dst] = (*paths[src], dst)
                    following.append(dst)
        frontier = following
        if not frontier:
            break
    if overflow is not None:
        overflow.update(
            dst
            for src in frontier
            for dst in graph.get(src, ())
            if dst not in paths and (allowed is None or dst in allowed)
        )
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
    by_repo_import: dict[tuple[str, str], set[int]]
    by_file: dict[str, dict[str, list[int]]]
    local_lookup: dict[tuple[tuple[str, str], str, str], set[int]]
    links: dict[int, _Links]
    errors: dict[tuple[str, str], dict[str, str]]


def _load_symbols(
    conn: sqlite3.Connection, anchors: set[str], errors: dict[tuple[str, str], dict[str, str]]
) -> _LinkState:
    settings: dict[str, list[tuple[int, str]]] = defaultdict(list)
    guards: dict[str, list[tuple[int, int]]] = defaultdict(list)
    nodes, files = dict[int, Symbol](), dict[int, tuple[str, str]]()
    lookup: dict[tuple[str, str], set[int]] = defaultdict(set)
    by_repo_import: dict[tuple[str, str], set[int]] = defaultdict(set)
    by_file: dict[str, dict[str, list[int]]] = {}
    local_lookup: dict[tuple[tuple[str, str], str, str], set[int]] = defaultdict(set)
    links: dict[int, _Links] = defaultdict(_Links)
    prev_file: tuple[str, str] | None = None
    cur_file_map: dict[str, list[int]] = {}
    cur = conn.cursor()
    cur.row_factory = None
    decode = _SYM_DECODER.decode
    for idx, repo, path, data in cur.execute(
        "SELECT node_id,repo_id,rel_path,attrs FROM code_nodes ORDER BY repo_id,rel_path,kind,name"
    ):
        item = decode(data)
        kind = item.kind
        if kind in _SEARCH_ONLY_KINDS:
            continue
        # Never group a forwarding call that has evidence attached to its own definition.
        if item.forwards and f"{repo}:{path}#{item.name}" in anchors:
            item.forwards = False
        for slot, effect in enumerate(item.effects):
            for key in effect.guards:
                hits = guards[key]
                if len(hits) <= 5:
                    hits.append((idx, slot) if len(hits) < 5 else (-1, -1))  # Overflow marker.
            if effect.action in {"reads", "writes"} and effect.subject != "?":
                settings[effect.subject].append((idx, effect.action))
        if item.issues:
            links[idx].issues.extend(item.issues)
        nodes[idx] = item
        file = (repo, path)
        files[idx] = file
        if file != prev_file:
            prev_file = file
            cur_file_map = defaultdict(list)
            module = repo + ":" + posixpath.splitext(path)[0]
            by_file[repo + ":" + path] = cur_file_map
            by_file[module] = cur_file_map
            if module.endswith("/index"):
                by_file[module[:-6]] = cur_file_map
        in_mod = kind in _MOD_KINDS
        is_local = kind in _LOCAL_KINDS
        in_lookup = not is_local and kind not in _FILE_ONLY_KINDS
        for name in (item.name, *item.aliases):
            low = name.lower()
            if in_lookup:
                lookup[kind, low].add(idx)
            elif is_local:
                local_lookup[file, kind, low].add(idx)
            if in_mod:
                if kind not in _VALUE_KINDS:
                    by_repo_import[repo, low].add(idx)
                cur_file_map[low].append(idx)
    for prefix, data_map in (("knowledge:setting:", settings), ("knowledge:guard:", guards)):
        conn.execute("DELETE FROM meta WHERE key GLOB ?", (prefix + "*",))
        conn.executemany(
            "INSERT INTO meta VALUES(?,?)",
            ((prefix + k, msgspec.json.encode(v).decode()) for k, v in data_map.items()),
        )
    return _LinkState(nodes, files, lookup, by_repo_import, by_file, local_lookup, links, errors)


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
        if dest.kind in _SEARCH_ONLY_KINDS:
            continue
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


def _candidates(state: _LinkState, file: tuple[str, str], target: str, kind: str) -> set[int]:
    nodes, files = state.nodes, state.files
    repo, path = file
    source, _, name = target.rpartition("#")
    if target in state.errors.get((repo, path), {}):
        return set()
    instance = name.startswith("new ")
    if instance:
        if not source.startswith("."):
            return set()
        name = name.removeprefix("new ")
    low = name.lower()
    if source.startswith("."):
        fmap = state.by_file.get(repo + ":" + _rel_module(path, source))
        return _match_pool(nodes, fmap.get(low, ()) if fmap else (), name, kind, instance, allow_values=True)
    if not source:
        fmap = state.by_file.get(repo + ":" + path)
        if fmap and (local_pool := fmap.get(low)):
            local_matches = _match_pool(nodes, local_pool, name, kind, False, allow_values=False)
            if local_matches:
                return local_matches
        return _match_pool(
            nodes, state.by_repo_import.get((repo, low), ()), name, kind, False, allow_values=False
        )
    if "/" not in source and (source != "member" or kind != "call"):
        return set()
    pool: Iterable[int] = state.by_repo_import.get((repo, low), ())
    if source != "member":
        # Configured paths already resolved above. Legacy package-like workspace
        # leads require an exported peer module, never private or distant UI names.
        pool = [n for n in pool if nodes[n].exported and not nodes[n].ambiguous]
        if package_import(target):
            peer = posixpath.join(posixpath.dirname(path), name)
            pool = [n for n in pool if posixpath.splitext(files[n][1])[0] == peer]
    return _match_pool(nodes, pool, name, kind, False, allow_values=False)


def _link_fragments(state: _LinkState) -> set[tuple[int, int, str]]:
    nodes, files, lookup, links = state.nodes, state.files, state.lookup, state.links
    fragments: dict[int, set[int]] = defaultdict(set)
    for idx, item in nodes.items():
        file = files[idx]
        interpolated = set()
        for ref in item.fragments:
            raw = _candidates(state, file, ref, "fragment")
            bound = {n for n in raw if ref.startswith(".") or "#" not in ref and files[n] == file}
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
    aliases: dict[tuple[str, str], dict[str, list[AliasOrigin]]],
) -> tuple[set[tuple[int, int, str]], dict[tuple[str, AliasOrigin], str]]:
    nodes, files, lookup, links, errors = state.nodes, state.files, state.lookup, state.links, state.errors
    failures: dict[tuple[str, AliasOrigin], str] = {}
    for file, refs in errors.items():
        for ref, reason in refs.items():
            for origin in aliases.get(file, {}).get(ref, []):
                failures[file[0], origin] = reason
    inventory = {(r, p) for r, p in conn.execute("SELECT repo_id,rel_path FROM indexed_files")}
    inventory.update((r, posixpath.splitext(p)[0].removesuffix("/index")) for r, p in list(inventory))
    tmpl_buckets: dict[tuple[int, str | None], list[int]] = defaultdict(list)
    for i, s in nodes.items():
        if s.kind == "api" and "{" in s.name:
            segs = s.name.partition(" ")[0].casefold().split("/")
            first = segs[1] if len(segs) > 1 and "{" not in segs[1] else None
            tmpl_buckets[len(segs), first].append(i)
    tmpl_cache: dict[str, set[int]] = {}
    edges: set[tuple[int, int, str]] = set()

    @lru_cache(maxsize=4096)
    def resolve(file: tuple[str, str], target: str, kind: str) -> set[int]:
        return _candidates(state, file, target, kind)

    for idx, item in nodes.items():
        file = files[idx]
        repo, path = file
        references = set(item.refs)
        for kind, target in sorted(references):
            if kind == "import" and ("operation", target) in references:
                continue
            source, _, name = target.rpartition("#")
            error = errors.get(file, {}).get(target)
            if kind == "api":
                targets = set()
                if target.startswith("/"):
                    pool = lookup.get(("api", target.lower()))
                    if not pool:
                        folded = target.casefold()
                        pool = tmpl_cache.get(folded)
                        if pool is None:
                            segs = folded.split("/")
                            cand = tmpl_buckets.get((len(segs), segs[1] if len(segs) > 1 else None), ())
                            wild = tmpl_buckets.get((len(segs), None), ())
                            pool = {i for i in (*cand, *wild) if endpoint_matches(nodes[i].name, target)}
                            tmpl_cache[folded] = pool
                    for verb in {
                        e.value for e in item.effects if e.action == "requests" and e.subject == target
                    }:
                        actions = {i for i in pool if nodes[i].category == verb}
                        if len(actions) == 1 and not nodes[next(iter(actions))].ambiguous:
                            targets.update(actions)
                        elif actions:
                            links[idx].issues.append("endpoint method ambiguous")
            elif kind == "inner":
                fmap = state.by_file.get(repo + ":" + path)
                targets = {
                    n
                    for n in (fmap.get(name.lower(), ()) if fmap else ())
                    if nodes[n].kind == "function" and nodes[n].name == name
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
                targets = resolve(file, target, kind)
                if error or (source.startswith(".") and len(targets) != 1):
                    alias = aliases.get(file, {}).get(target)
                    reason = error or ("multiple candidates" if targets else "unknown")
                    if not error and not targets:
                        # A value can have a known definition without a proven callable body.
                        # Trace retains the unresolved use. Don't report a second, failed import.
                        if kind in {"call", "event", "render"} and len(resolve(file, target, "import")) == 1:
                            continue
                        base = _rel_module(path, source)
                        reason = "exported but unindexed" if (repo, base) in inventory else "no local target"
                    if alias:
                        for origin in alias:
                            failures[repo, origin] = reason
                        notice = "configured alias unresolved — " + reason
                        # Retain lookup keys for warning-only searches. Never infer a page from these.
                        keys = links[idx].failed_aliases.setdefault(notice, set())
                        if name != "*":
                            keys.add(name.lower())
                        if source.startswith("."):
                            module_path = _rel_module(path, source)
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
            elif kind in _LOCAL_KINDS:
                targets = state.local_lookup.get((file, kind, name.lower()), set())
            elif kind == "store" and not source:
                fmap = state.by_file.get(repo + ":" + path)
                targets = {
                    n for n in (fmap.get(name.lower(), ()) if fmap else ()) if nodes[n].kind == "store"
                }
            else:
                targets = lookup.get((kind, name.lower()), set())
            if kind in {"render", "event", "call", "import", "operation"}:
                for dst in targets:
                    if target in item.wrapped:
                        links[idx].wrapped[dst] = item.wrapped[target]
                    if not source.startswith(".") and (source or files[dst] != file):
                        links[idx].tentative.add(dst)
            if kind == "resolver":
                links[idx].resolvers[target] = dict.fromkeys(targets, "")
            for dst in targets - {idx}:
                edges.add((idx, dst, kind))
    return edges, failures


def _module_paths(base: str) -> str:
    paths = [base, *(base + e for e in _SOURCE_EXTS), *(base + "/index" + e for e in _SOURCE_EXTS)]
    return msgspec.json.encode(paths).decode()


def _symbol_settings(item: Symbol) -> list[tuple[str, str]]:
    return [
        (e.subject, e.action) for e in item.effects if e.action in {"reads", "writes"} and e.subject != "?"
    ]


def _symbol_guards(item: Symbol) -> list[tuple[int, str]]:
    return [(slot, key) for slot, e in enumerate(item.effects) for key in e.guards]


def _delta_candidates(
    conn: sqlite3.Connection, repo: str, path: str, target: str, kind: str
) -> tuple[set[int], dict[int, tuple[str, str]]]:
    source, _, name = target.rpartition("#")
    instance = name.startswith("new ")
    if instance:
        if not source.startswith("."):
            return set(), {}
        name = name.removeprefix("new ")
    nodes: dict[int, Symbol] = {}
    files: dict[int, tuple[str, str]] = {}

    def fetch(sql: str, params: tuple[object, ...]) -> list[int]:
        pool: list[int] = []
        for idx, rel, raw in conn.execute(sql, params):
            sym = _SYM_DECODER.decode(raw)
            if sym.kind in _MOD_KINDS:
                nodes[idx] = sym
                files[idx] = (repo, rel)
                pool.append(idx)
        return pool

    if source.startswith("."):
        pool = fetch(
            "SELECT node_id,rel_path,attrs FROM code_nodes "
            "WHERE repo_id=? AND rel_path IN (SELECT value FROM json_each(?)) AND name COLLATE NOCASE=?",
            (repo, _module_paths(_rel_module(path, source)), name),
        )
        return _match_pool(nodes, pool, name, kind, instance, allow_values=True), files
    if not source:
        local_pool = fetch(
            "SELECT node_id,rel_path,attrs FROM code_nodes "
            "WHERE repo_id=? AND rel_path=? AND name COLLATE NOCASE=?",
            (repo, path, name),
        )
        if local_pool:
            local_matches = _match_pool(nodes, local_pool, name, kind, False, allow_values=False)
            if local_matches:
                return local_matches, files
        repo_pool = [
            n
            for n in fetch(
                "SELECT node_id,rel_path,attrs FROM code_nodes WHERE name COLLATE NOCASE=? AND repo_id=?",
                (name, repo),
            )
            if nodes[n].kind not in _VALUE_KINDS
        ]
        return _match_pool(nodes, repo_pool, name, kind, False, allow_values=False), files
    if "/" not in source and (source != "member" or kind != "call"):
        return set(), {}
    repo_pool = [
        n
        for n in fetch(
            "SELECT node_id,rel_path,attrs FROM code_nodes WHERE name COLLATE NOCASE=? AND repo_id=?",
            (name, repo),
        )
        if nodes[n].kind not in _VALUE_KINDS
    ]
    if source != "member":
        repo_pool = [n for n in repo_pool if nodes[n].exported and not nodes[n].ambiguous]
        if package_import(target):
            peer = posixpath.join(posixpath.dirname(path), name)
            repo_pool = [n for n in repo_pool if posixpath.splitext(files[n][1])[0] == peer]
    return _match_pool(nodes, repo_pool, name, kind, False, allow_values=False), files


def _delta_relink_file(
    conn: sqlite3.Connection, repo: str, path: str, items: list[tuple[int, Symbol]]
) -> None:
    conn.execute(
        "DELETE FROM code_nodes WHERE repo_id=? AND rel_path=? AND kind='unresolved' AND name GLOB 'link:*'",
        (repo, path),
    )
    file = (repo, path)
    for idx, item in items:
        if item.kind == "unresolved":
            continue
        node_links = _Links()
        if item.issues:
            node_links.issues.extend(item.issues)
        new_edges: set[tuple[int, int, str]] = set()
        references = set(item.refs)
        for kind, target in sorted(references):
            if kind == "import" and ("operation", target) in references:
                continue
            source, _, name = target.rpartition("#")
            files_map: dict[int, tuple[str, str]] = {}
            if kind == "inner":
                targets = {
                    r[0]
                    for r in conn.execute(
                        "SELECT node_id FROM code_nodes "
                        "WHERE repo_id=? AND rel_path=? AND kind='function' AND name=?",
                        (repo, path, name),
                    )
                }
            elif (
                source.startswith(".")
                or kind == "store"
                and source
                or kind in {"render", "event", "call", "import"}
            ):
                if name == "*":
                    continue
                targets, files_map = _delta_candidates(conn, repo, path, target, kind)
                if source.startswith(".") and len(targets) != 1:
                    if not targets:
                        if (
                            kind in {"call", "event", "render"}
                            and len(_delta_candidates(conn, repo, path, target, "import")[0]) == 1
                        ):
                            continue
                        base = _rel_module(path, source)
                        exists = conn.execute(
                            "SELECT 1 FROM indexed_files "
                            "WHERE repo_id=? AND rel_path IN (SELECT value FROM json_each(?)) LIMIT 1",
                            (repo, _module_paths(base)),
                        ).fetchone()
                        reason = "exported but unindexed" if exists else "no local target"
                    else:
                        reason = "multiple candidates"
                    warning = Symbol("unresolved", "link:" + target, item.line, reason=reason)
                    conn.execute(
                        """INSERT OR IGNORE INTO code_nodes(repo_id,rel_path,kind,name,terms,line,attrs)
                        VALUES(?,?,'unresolved',?,'',?,?)""",
                        (repo, path, warning.name, item.line, msgspec.json.encode(warning).decode()),
                    )
                    continue
            elif kind in _LOCAL_KINDS:
                targets = {
                    r[0]
                    for r in conn.execute(
                        "SELECT node_id FROM code_nodes "
                        "WHERE repo_id=? AND rel_path=? AND kind=? AND name COLLATE NOCASE=?",
                        (repo, path, kind, name),
                    )
                }
            elif kind == "store" and not source:
                targets = {
                    r[0]
                    for r in conn.execute(
                        "SELECT node_id FROM code_nodes "
                        "WHERE repo_id=? AND rel_path=? AND kind='store' AND name COLLATE NOCASE=?",
                        (repo, path, name),
                    )
                }
            else:
                targets = {
                    r[0]
                    for r in conn.execute(
                        "SELECT node_id FROM code_nodes WHERE kind=? AND name COLLATE NOCASE=?",
                        (kind, name),
                    )
                }
            if kind in {"render", "event", "call", "import", "operation"}:
                for dst in targets:
                    if target in item.wrapped:
                        node_links.wrapped[dst] = item.wrapped[target]
                    if not source.startswith(".") and (source or files_map.get(dst) != file):
                        node_links.tentative.add(dst)
            for dst in targets - {idx}:
                new_edges.add((idx, dst, kind))
        existing_edges = {
            (idx, dst, k) for dst, k in conn.execute("SELECT dst,kind FROM code_edges WHERE src=?", (idx,))
        }
        if removed := existing_edges - new_edges:
            conn.executemany("DELETE FROM code_edges WHERE src=? AND dst=? AND kind=?", removed)
        if added := new_edges - existing_edges:
            conn.executemany("INSERT INTO code_edges VALUES(?,?,?)", sorted(added))
        encoded_links = msgspec.json.encode(node_links).decode()
        if encoded_links != "{}":
            db.put(conn, "source:links:" + str(idx), encoded_links)
        else:
            conn.execute("DELETE FROM meta WHERE key=?", ("source:links:" + str(idx),))


def _try_delta_commit(
    conn: sqlite3.Connection,
    cursor: SyncCursor,
    batch: SyncBatch,
    saved: int,
    *,
    prev_knowledge: str,
    prev_published: str,
    published: str,
    refresh_history: bool,
) -> bool:
    if (
        batch.full
        or cursor.upgrade
        or cursor.legacy_interfaces
        or not cursor.test_revision_ok
        or refresh_history
        or not batch.changes
        or batch.module_updates
        or batch.updated_repos != cursor.previous_repos
        or len(batch.changes) > max(20, len(cursor.old_files) // 20)
        or cursor.configs_fp != db.fingerprint(batch.configs)
        or prev_knowledge != db.fingerprint(batch.knowledge)
        or prev_published != published
    ):
        return False
    changed_keys = {(c.repo, c.path) for c in batch.changes}
    if set(batch.deleted_files) != changed_keys:
        return False
    test_keys = {(r, p) for r, fs in batch.test_files.items() for p in fs}
    if changed_keys & test_keys or not batch.delta_alias_clean:
        return False
    has_churn = db.meta(conn, "source:churn") not in ("", "[]")
    plan_rows: list[tuple[FileExtract, list[tuple[int, Symbol, Symbol]], bool]] = []
    for entry in batch.changes:
        new_unique = _prepare_symbols(entry.symbols)
        old_rows = {
            (kind, name): (node_id, _SYM_DECODER.decode(attrs))
            for node_id, kind, name, attrs in conn.execute(
                "SELECT node_id,kind,name,attrs FROM code_nodes "
                "WHERE repo_id=? AND rel_path=? AND NOT (kind='unresolved' AND name GLOB 'link:*')",
                (entry.repo, entry.path),
            )
        }
        if set(old_rows) != set(new_unique):
            return False
        updates: list[tuple[int, Symbol, Symbol]] = []
        needs_relink = False
        for key, new_sym in new_unique.items():
            node_id, old_sym = old_rows[key]
            if (
                new_sym.kind in _DELTA_SKIP_KINDS
                or (
                    old_sym.aliases,
                    old_sym.exported,
                    old_sym.owner,
                    old_sym.category,
                    old_sym.ambiguous,
                )
                != (
                    new_sym.aliases,
                    new_sym.exported,
                    new_sym.owner,
                    new_sym.category,
                    new_sym.ambiguous,
                )
                or old_sym.fragments
                or new_sym.fragments
                or old_sym.spreads
                or new_sym.spreads
                or old_sym.forwards
                or new_sym.forwards
                or _symbol_settings(old_sym) != _symbol_settings(new_sym)
                or _symbol_guards(old_sym) != _symbol_guards(new_sym)
            ):
                return False
            refs_changed = (
                old_sym.refs != new_sym.refs
                or old_sym.wrapped != new_sym.wrapped
                or old_sym.issues != new_sym.issues
            )
            if refs_changed:
                if has_churn or new_sym.kind == "route":
                    return False
                for rkind, rtarget in new_sym.refs:
                    _, _, rname = rtarget.rpartition("#")
                    if rkind in _DELTA_SKIP_KINDS or not rname.isascii():
                        return False
                needs_relink = True
            updates.append((node_id, old_sym, new_sym))
        plan_rows.append((entry, updates, needs_relink))

    for entry, updates, needs_relink in plan_rows:
        stored_json = (
            entry.module_json
            if entry.module_json is not None
            else (msgspec.json.encode(entry.seeds).decode() if entry.seeds else None)
        )
        conn.execute(
            "UPDATE indexed_files SET blake3_hash=?,lang=?,last_synced_ms=?,module_json=? "
            "WHERE repo_id=? AND rel_path=?",
            (entry.digest, entry.lang, saved, stored_json, entry.repo, entry.path),
        )
        for node_id, old_sym, new_sym in updates:
            conn.execute(
                "UPDATE code_nodes SET line=?,attrs=? WHERE node_id=?",
                (new_sym.line, msgspec.json.encode(new_sym).decode(), node_id),
            )
            if old_sym.rules != new_sym.rules:
                conn.execute("DELETE FROM schema_constraints WHERE node_id=?", (node_id,))
                if new_sym.rules:
                    conn.executemany(
                        "INSERT OR IGNORE INTO schema_constraints(node_id,field,rule,value) VALUES(?,?,?,?)",
                        ((node_id, *rule) for rule in new_sym.rules),
                    )
        if needs_relink:
            _delta_relink_file(conn, entry.repo, entry.path, [(nid, ns) for nid, _, ns in updates])
    return True


def _load_module_aliases_and_errors(
    conn: sqlite3.Connection,
) -> tuple[dict[tuple[str, str], dict[str, list[AliasOrigin]]], dict[tuple[str, str], dict[str, str]]]:
    aliases: dict[tuple[str, str], dict[str, list[AliasOrigin]]] = {}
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


def _link(
    conn: sqlite3.Connection,
    churn: Mapping[tuple[str, str], int],
    anchors: set[str],
) -> None:
    conn.execute("DELETE FROM code_nodes WHERE kind='unresolved' AND name GLOB 'link:*'")
    aliases, errors = _load_module_aliases_and_errors(conn)
    state = _load_symbols(conn, anchors, errors)
    conn.execute("CREATE INDEX IF NOT EXISTS reverse_edges ON code_edges(dst,src)")
    conn.execute("CREATE INDEX IF NOT EXISTS nodes_kind ON code_nodes(kind,repo_id,rel_path)")
    conn.execute("CREATE INDEX IF NOT EXISTS nodes_name_ci ON code_nodes(name COLLATE NOCASE)")
    conn.execute("CREATE INDEX IF NOT EXISTS nodes_rel_path ON code_nodes(rel_path)")
    conn.execute("CREATE INDEX IF NOT EXISTS page_nodes_node ON page_nodes(node_id)")
    # Re-evaluate cross-file evidence but write only the edge delta.
    edges, failures = _link_references(conn, state, aliases)
    edges.update(_link_fragments(state))
    _save_resolvers(state.nodes, state.files, state.links)
    conn.execute("DELETE FROM meta WHERE key GLOB 'source:links:*'")
    conn.executemany(
        "INSERT INTO meta VALUES(?,?)",
        (("source:links:" + str(i), msgspec.json.encode(v).decode()) for i, v in state.links.items()),
    )
    alias_rows = [(repo, origin.file, reason) for (repo, origin), reason in failures.items()]
    _write_meta_json(conn, "source:aliases", alias_rows)
    targets = [f"{origin.module}#{origin.key}:{origin.handle}" for _, origin in failures]
    _write_meta_json(conn, "source:alias-targets", (db.fingerprint(alias_rows), targets))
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
    plan: SyncPlan,
    *,
    churn: Mapping[tuple[str, str], int],
    history: Mapping[str, str],
    refresh_history: bool = True,
    now: Callable[[], int] | None = None,
    env: WorkspaceEnv = DEFAULT_ENV,
) -> SyncResult:
    cursor, batch, prepared = plan.cursor, plan.batch, plan.prepared
    seeded = cursor.seeded_controls
    parsed_count = len(batch.changes)
    if plan.refresh:
        clock = db.now_ms if now is None else now
        roots = {k: Path(v.root) for k, v in batch.updated_repos.items()}
        with db.write(conn):
            if (
                db.meta(conn, _evidence.GENERATION) != cursor.generation
                or _evidence.publish(conn, prepared.entries, env) != prepared.published
            ):
                raise MapChanged("Concurrent map update")
            if not _evidence.verify_entries(prepared.entries, batch.repos, roots, env):
                raise MapChanged("Evidence changed")
            prev_knowledge = db.meta(conn, "knowledge:inputs")
            prev_published = db.meta(conn, _evidence.PUBLISHED)
            saved = clock()
            db.put(conn, _evidence.GENERATION, plan.fingerprint)
            db.put(conn, "knowledge:revision", str(_evidence.REVISION))
            db.put(conn, "knowledge:inputs", db.fingerprint(batch.knowledge))
            db.put(conn, _evidence.PUBLISHED, prepared.published)
            _write_meta_json(conn, "knowledge:gaps", prepared.gaps)
            db.put(conn, "source:configs-fp", db.fingerprint(batch.configs))
            stale = [(r,) for r in set(cursor.previous_repos) - batch.updated_repos.keys()]
            if refresh_history:
                _write_meta_json(conn, "source:history", (saved, history))
                _write_meta_json(
                    conn, "source:churn", [[r, p, c] for (r, p), c in sorted(churn.items()) if c]
                )
            _write_meta_json(conn, "source:ts-cache", batch.ts_cache)
            conn.executemany("DELETE FROM meta WHERE key=?", (("source:stat:" + r,) for (r,) in stale))
            for repo_id, stat_cache in batch.file_stats.items():
                _write_meta_json(conn, "source:stat:" + repo_id, stat_cache)
            delta_ok = _try_delta_commit(
                conn,
                cursor,
                batch,
                saved,
                prev_knowledge=prev_knowledge,
                prev_published=prev_published,
                published=prepared.published,
                refresh_history=refresh_history,
            )
            if not delta_ok:
                saved_triggers: list[tuple[str, str]] = []
                if batch.full:
                    # Pause FTS5 triggers on full rebuilds to avoid per-row delete tombstones and merges.
                    saved_triggers = [
                        (name, sql)
                        for name, sql in conn.execute(
                            "SELECT name,sql FROM sqlite_schema "
                            "WHERE type='trigger' AND tbl_name='code_nodes' AND sql IS NOT NULL ORDER BY name"
                        )
                    ]
                    for drop_sql in _CODE_NODE_TRIGGERS:
                        conn.execute(drop_sql)
                    for clear_sql in _FULL_CLEAR_SQL:
                        conn.execute(clear_sql)
                conn.executemany("DELETE FROM repos WHERE repo_id=?", stale)
                if refresh_history:
                    rows = [(k, v.root, v.role, v.head_sha, saved) for k, v in batch.updated_repos.items()]
                    upsert = (
                        "INSERT INTO repos VALUES(?,?,?,?,?) ON CONFLICT(repo_id) DO UPDATE SET "
                        "root=excluded.root,role=excluded.role,head_sha=excluded.head_sha,"
                        "last_synced_ms=excluded.last_synced_ms"
                    )
                    conn.executemany(upsert, rows)
                if not batch.full:
                    conn.executemany(
                        "DELETE FROM indexed_files WHERE repo_id=? AND rel_path=?", batch.deleted_files
                    )
                for change in batch.changes:
                    _index_file(conn, change, saved)
                if batch.module_updates:
                    conn.executemany(
                        "UPDATE indexed_files SET module_json=? WHERE repo_id=? AND rel_path=?",
                        ((raw, r, p) for (r, p), raw in batch.module_updates.items()),
                    )
                # Free parsed symbol trees before full linking to bound peak RSS.
                batch.changes.clear()
                conn.execute("DELETE FROM meta WHERE key='source:interfaces'")
                effective_churn: Mapping[tuple[str, str], int] = (
                    churn
                    if refresh_history
                    else {
                        (r, p): c
                        for r, p, c in _read_meta_json(
                            conn, "source:churn", [], schema=list[tuple[str, str, int]]
                        )
                    }
                )
                _link(conn, effective_churn, {e.fact.subject for e in prepared.entries})
                if batch.full:
                    conn.execute("INSERT INTO code_fts(code_fts) VALUES('rebuild')")
                    for _, sql in saved_triggers:
                        conn.execute(sql)
                seeded = _seed_navigation(conn, saved)
                meta = {
                    "revision": cursor.extraction_revision,
                    "files": batch.test_files,
                    "seeded_controls": seeded,
                }
                _write_meta_json(conn, "test_extraction", meta)
    u, a, f, p, loc = conn.execute(
        """SELECT (SELECT count(*) FROM code_nodes WHERE kind='unresolved'),
                  coalesce((SELECT json_array_length(value) FROM meta WHERE key='source:aliases'),0),
                  (SELECT count(*) FROM indexed_files),
                  (SELECT count(DISTINCT page_id) FROM page_nodes),
                  (SELECT count(*) FROM locator_cache)"""
    ).fetchone()
    nt = sum(map(len, batch.test_files.values()))
    ns = sum(sum(d.values()) for d in batch.test_files.values())
    g = len(prepared.gaps)
    return SyncResult(
        g,
        parsed_count,
        plan.refresh and refresh_history,
        batch.reused,
        nt,
        ns,
        seeded,
        f,
        p,
        loc,
        u,
        a,
        u + a,
    )


from dokimos.store.codemap_store._graph import FOCUS as FOCUS  # noqa: E402
from dokimos.store.codemap_store._graph import GapTier as GapTier  # noqa: E402
from dokimos.store.codemap_store._graph import Node as Node  # noqa: E402
from dokimos.store.codemap_store._graph import Partial as Partial  # noqa: E402
from dokimos.store.codemap_store._graph import SourceGraph as SourceGraph  # noqa: E402
from dokimos.store.codemap_store._graph import StatusFlag as StatusFlag  # noqa: E402
from dokimos.store.codemap_store._graph import open_workspace as open_workspace  # noqa: E402
from dokimos.store.codemap_store._graph import read_declarations as read_declarations  # noqa: E402
from dokimos.store.codemap_store._graph import words as words  # noqa: E402
from dokimos.store.codemap_store._impact import Impact as Impact  # noqa: E402
from dokimos.store.codemap_store._impact import ImpactedPage as ImpactedPage  # noqa: E402
from dokimos.store.codemap_store._impact import compute_impact as compute_impact  # noqa: E402
