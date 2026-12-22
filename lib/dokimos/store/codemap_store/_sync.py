"""Open, prepare and atomically commit one Source Map sync."""

import sqlite3
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path

import msgspec

from dokimos.store import db, findings
from dokimos.store import navigation as nav
from dokimos.store.codemap_store import _base, _evidence, _sources
from dokimos.store.codemap_store._batch import (
    GitHistory,
    RepoStatCache,
    RepoState,
    SyncBatch,
    SyncCursor,
    SyncPlan,
    SyncResult,
    TsCache,
)
from dokimos.store.codemap_store._evidence import DEFAULT_ENV, WorkspaceEnv
from dokimos.store.codemap_store._queries import history_status
from dokimos.store.codemap_store._seeds import seed_navigation
from dokimos.store.codemap_store._write import save_files


def _saved_files(conn: sqlite3.Connection) -> tuple[dict[tuple[str, str], str], dict[str, set[str]]]:
    digests: dict[tuple[str, str], str] = {}
    modules: dict[str, set[str]] = defaultdict(set)
    for repo, path, digest, is_module in conn.execute(
        "SELECT repo_id,rel_path,blake3_hash,"
        "CASE WHEN module_json LIKE '{%' THEN 1 ELSE 0 END FROM indexed_files"
    ):
        digests[repo, path] = digest
        if is_module:
            modules[repo].add(path)
    return digests, dict(modules)


def _saved_stats(conn: sqlite3.Connection) -> dict[str, RepoStatCache]:
    return {
        k.removeprefix("source:stat:"): msgspec.json.decode(v, type=RepoStatCache)
        for k, v in conn.execute("SELECT key,value FROM meta WHERE key GLOB 'source:stat:*'")
    }


def load_sync_cursor(conn: sqlite3.Connection, *, full: bool, extraction_revision: int) -> SyncCursor:
    upgrade = db.meta(conn, "knowledge:revision") != str(_evidence.REVISION)
    old_files, module_paths = _saved_files(conn)
    meta = _base.read_meta_json(conn, "test_extraction", {})
    tests_ok = meta.get("revision") == extraction_revision
    reuse = not (upgrade or full)
    return SyncCursor(
        generation=db.meta(conn, _evidence.GENERATION),
        upgrade=upgrade,
        old_files=old_files,
        previous_repos={
            r: RepoState(root, role, head, stamp is None)
            for r, root, role, head, stamp in conn.execute("SELECT * FROM repos")
        },
        test_files=meta.get("files", {}) if tests_ok else {},
        test_revision_ok=tests_ok,
        extraction_revision=extraction_revision,
        seeded_controls=int(meta.get("seeded_controls", 0)),
        ts_cache=_base.read_meta_json(conn, "source:ts-cache", {}, schema=TsCache) if reuse else {},
        file_stats={} if full else _saved_stats(conn),
        legacy_interfaces=reuse and bool(db.meta(conn, "source:interfaces")),
        configs_fp=db.meta(conn, "source:configs-fp"),
        history_state=history_status(conn).state,
        has_churn=bool(db.meta(conn, "source:churn")),
        ts_module_paths=module_paths,
    )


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
    roots = {k: Path(v.root) for k, v in b.updated_repos.items() if not v.offline}
    p = _evidence.prepare(conn, b.knowledge, b.repos, roots, b.manifest, env)
    fingerprint = db.fingerprint(
        _evidence.REVISION, b.updated_repos, b.manifest, b.configs, b.knowledge, p.published, p.gaps, b.probes
    )
    refresh = (
        bool(b.full or b.changes or b.deleted_files)
        or b.updated_repos != cursor.previous_repos
        or not cursor.test_revision_ok
        or fingerprint != cursor.generation
        or not conn.execute("SELECT 1 FROM sqlite_master WHERE name='samples_by_path'").fetchone()
    )
    return SyncPlan(cursor, b, p, _evidence.Publication(fingerprint, roots, p.active), refresh)


def _check_unchanged(conn: sqlite3.Connection, plan: SyncPlan, env: WorkspaceEnv) -> None:
    entries = plan.prepared.entries
    if (
        db.meta(conn, _evidence.GENERATION) != plan.cursor.generation
        or _evidence.publish(conn, entries, env) != plan.prepared.active
    ):
        raise _base.MapChanged("Concurrent map update")
    if not _evidence.verify_entries(entries, plan.batch.repos, plan.publication.roots, env):
        raise _base.MapChanged("Evidence changed")


def _save(conn: sqlite3.Connection, plan: SyncPlan, history: GitHistory | None, saved: int) -> int:
    """Write the prepared map inside the caller's transaction and return the seeded control count."""
    cursor, batch, prepared = plan.cursor, plan.batch, plan.prepared
    prior = db.meta(conn, "knowledge:inputs"), db.meta(conn, _evidence.PUBLISHED)
    db.put(conn, _evidence.GENERATION, plan.publication.generation)
    db.put(conn, "knowledge:revision", str(_evidence.REVISION))
    db.put(conn, "knowledge:inputs", db.fingerprint(batch.knowledge))
    db.put(conn, _evidence.PUBLISHED, prepared.published)
    _base.write_meta_json(conn, "knowledge:gaps", prepared.gaps)
    db.put(conn, "source:configs-fp", db.fingerprint(batch.configs))
    if history:
        _base.write_meta_json(conn, "source:history", (saved, history.states))
        changes = [[r, p, c] for (r, p), c in sorted(history.churn.items()) if c]
        _base.write_meta_json(conn, "source:churn", changes)
    stale = [(r,) for r in cursor.previous_repos.keys() - batch.updated_repos.keys()]
    _sources.save_inputs(conn, batch, stale)
    legacy = findings.legacy_routes(conn)
    save_files(conn, plan, saved, history, prior)
    seeded = seed_navigation(conn, saved)
    meta = dict(revision=cursor.extraction_revision, files=batch.test_files, seeded_controls=seeded)
    _base.write_meta_json(conn, "test_extraction", meta)
    nav.refresh_pages(conn, findings.refresh_routes(conn, legacy))
    return seeded


def commit_sync(
    conn: sqlite3.Connection,
    plan: SyncPlan,
    history: GitHistory | None = None,
    *,
    now: Callable[[], int] | None = None,
    env: WorkspaceEnv = DEFAULT_ENV,
) -> SyncResult:
    """Publish the plan atomically. Without history, the saved 30-day File Changes stay."""
    batch, seeded = plan.batch, plan.cursor.seeded_controls
    parsed = len(batch.changes)  # A rebuild empties the list.
    if plan.refresh:
        with db.write(conn):
            _check_unchanged(conn, plan, env)
            seeded = _save(conn, plan, history, (now or db.now_ms)())
    unresolved, alias = _sources.warning_counts(conn)
    files, pages, locators = conn.execute(
        """SELECT (SELECT count(*) FROM indexed_files),
                  (SELECT count(DISTINCT page_id) FROM page_nodes),
                  (SELECT count(*) FROM locator_cache)"""
    ).fetchone()
    return SyncResult(
        knowledge_gaps=len(plan.prepared.gaps),
        parsed=parsed,
        history_refreshed=plan.refresh and history is not None,
        reused=batch.reused,
        test_files=sum(map(len, batch.test_files.values())),
        skipped_unbound=sum(row[0] for found in batch.test_files.values() for row in found.values()),
        seeded_controls=seeded,
        files=files,
        pages=pages,
        locators=locators,
        unresolved=unresolved,
        alias=alias,
        warnings=unresolved + alias,
        publication=plan.publication,
    )
