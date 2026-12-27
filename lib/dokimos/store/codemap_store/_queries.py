"""Read the saved map: Workspace checks, warnings, history and the sync summary."""

import re
import sqlite3
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Literal

import msgspec

from dokimos.core.config import WorkspaceConfig
from dokimos.store import db
from dokimos.store.codemap_store import _base, _evidence, _sources
from dokimos.store.codemap_store._evidence import DEFAULT_ENV, WorkspaceEnv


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
    generation: str
    incomplete: dict[tuple[str, str], int]
    excluded: dict[str, Counter[str]]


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
        raise _base.MapRefreshRequired("Refresh application extraction")
    return generation, roots


def read_declarations(conn: sqlite3.Connection, cfg: WorkspaceConfig) -> list[tuple[_evidence.Entry, str]]:
    """The published Evidence Declarations Trace would use, each with its label."""
    return _evidence.read_entries(conn, cfg, check_workspace(conn, cfg)[1])[0]


def propose_evidence(
    conn: sqlite3.Connection, cfg: WorkspaceConfig, file: Path, *, env: WorkspaceEnv = DEFAULT_ENV
) -> str:
    generation, roots = check_workspace(conn, cfg)
    return _evidence.propose(conn, generation, roots, cfg.knowledge, file, env)


def history_status(conn: sqlite3.Connection) -> HistoryStatus:
    times = dict(conn.execute("SELECT repo_id,last_synced_ms FROM repos"))
    if not times:
        return HistoryStatus(False, None, "unrecorded")
    latest = max((t for t in times.values() if t is not None and 0 <= t <= _base.MAX_SAVED_MS), default=None)
    try:
        stamp, states = msgspec.json.decode(db.meta(conn, "source:history"), type=tuple[int, dict[str, str]])
    except (msgspec.DecodeError, RecursionError):
        return HistoryStatus(True, latest, "unrecorded")
    statuses = set(states.values())
    # A previous build can replace the route counts without updating this metadata.
    if (
        (latest is not None and stamp != latest)
        or states.keys() != times.keys()
        or any(t != stamp if t is not None else states[k] != "unavailable" for k, t in times.items())
        or statuses - {"available", "empty", "unavailable"}
    ):
        return HistoryStatus(True, latest, "unrecorded")
    if "unavailable" in statuses:
        return HistoryStatus(True, latest, "partial" if len(statuses) > 1 else "unavailable")
    return HistoryStatus(True, latest, "available" if "available" in statuses else "empty")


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

    def add(repo: str, path: str, kind: str, reason: str, target: str) -> None:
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
        label = reason if reason in _base.REASONS else "unknown"
        key = (order[repo], ext, kind, label, path)
        counts[key] += 1
        if include_targets:
            targets.setdefault(key, []).append(target)

    sql = """SELECT repo_id,rel_path,
        CASE WHEN length(attrs)>? OR instr(attrs,char(0)) THEN '!' ELSE attrs END
        FROM code_nodes WHERE kind='unresolved'"""
    params: tuple[int | str, ...] = (_base.MAX_SUMMARY,)
    if source is not None:
        sql += " AND repo_id=?"
        params = (_base.MAX_SUMMARY, next(repo for repo, n in order.items() if n == source))
    try:
        for repo, path, attrs in conn.execute(sql, params):
            item = _base.SYM_DECODER.decode(attrs) if attrs else None
            if item and item.kind != "unresolved":
                raise ValueError("Invalid warning")
            ref = item.name.removeprefix("link:") if item and item.name.startswith("link:") else ""
            add(repo, path, "unresolved", item.reason if item else "unknown", ref)
        for repo, path, reason, target in _sources.aliases(conn, include_targets):
            add(repo, path, "alias", reason, target)
    except (msgspec.DecodeError, RecursionError) as exc:
        raise ValueError("Invalid saved warnings") from exc

    def make(k: tuple[int, str, str, str, str]) -> WarningEntry:
        refs = tuple(_base.target_label(k[4], ref) for ref in sorted(targets[k])) if include_targets else ()
        return WarningEntry(*k, counts[k], refs)

    return tuple(make(k) for k in sorted(counts))


def sync_summary(conn: sqlite3.Connection, cfg: WorkspaceConfig) -> SyncSummary:
    with db.read(conn):
        gaps: list[tuple[str, str]] = []
        for gap in _base.read_meta_json(conn, "knowledge:gaps", []):
            key, reason = (gap, "check declaration") if isinstance(gap, str) else gap
            gaps.append((key, reason if reason in _evidence.GAP_REASONS else "check declaration"))
        f_cnt = dict(conn.execute("SELECT repo_id, count(*) FROM indexed_files GROUP BY repo_id"))
        n_cnt = dict(conn.execute("SELECT repo_id, count(*) FROM code_nodes GROUP BY repo_id"))
        counts = tuple((int(f_cnt.get(r.id, 0)), int(n_cnt.get(r.id, 0))) for r in cfg.repos[:20])
        sql = """SELECT DISTINCT route_pattern,churn_30d FROM pages JOIN page_nodes USING(page_id)
                 ORDER BY churn_30d DESC,route_pattern LIMIT 10"""
        routes = tuple((route, int(count)) for route, count in conn.execute(sql))
        warns = warnings(conn, (r.id for r in cfg.repos))
        generation = db.meta(conn, _evidence.GENERATION)
        saved = _sources.limitations(conn), _sources.excluded_targets(conn)
        return SyncSummary(tuple(gaps), counts, warns, history_status(conn), routes, generation, *saved)


def saved_ms(conn: sqlite3.Connection) -> int | None:
    stamp: int | None = conn.execute(
        """SELECT max(last_synced_ms) FROM (
               SELECT last_synced_ms FROM indexed_files UNION ALL SELECT last_synced_ms FROM repos
           ) WHERE typeof(last_synced_ms)='integer' AND last_synced_ms BETWEEN 0 AND ?""",
        (_base.MAX_SAVED_MS,),
    ).fetchone()[0]
    return stamp
