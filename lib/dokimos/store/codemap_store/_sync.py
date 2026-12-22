"""Prepare and atomically commit one Source Map sync."""

import sqlite3
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

from dokimos.core.config import KnowledgeInput, Repo
from dokimos.store import db, findings
from dokimos.store import navigation as nav
from dokimos.store.codemap_store import _base, _evidence, _packet, _sources
from dokimos.store.codemap_store._batch import GitHistory, SyncResult
from dokimos.store.codemap_store._cursor import RepoScan, SyncCursor, SyncPlan
from dokimos.store.codemap_store._seeds import seed_navigation
from dokimos.store.codemap_store._write import save_files


def prepare_sync(
    cursor: SyncCursor,
    repos: tuple[Repo, ...],
    scans: Sequence[RepoScan],
    *,
    knowledge: tuple[KnowledgeInput, ...] = (),
) -> SyncPlan:
    """Compare the scans with the saved map. Nothing is written until the plan is committed."""
    states = {s.repo: s.state for s in scans}
    roots = {k: Path(v.root) for k, v in states.items() if not v.offline}
    manifest = [(s.repo, path, digest) for s in scans for path, digest in s.files.items()]
    configs = [(s.repo, *config) for s in scans for config in s.configs]
    present = {
        str(roots[s.repo] / path) for s in scans if s.ts_env for path, found in s.ts_env[2].items() if found
    }
    p = _evidence.prepare(cursor.conn, knowledge, repos, roots, manifest, cursor.env)
    generation = db.fingerprint(
        _evidence.REVISION, states, manifest, configs, knowledge, p.published, p.gaps, sorted(present)
    )
    changed = {(s.repo, c.path) for s in scans for c in s.changes}
    kept = {(repo, path) for repo, path, _ in manifest} - changed
    deleted = [key for key in cursor.old_files if key not in kept]
    rebuild = cursor.full or not cursor.test_revision_ok or states != cursor.previous_repos
    refresh = (
        rebuild
        or bool(changed or deleted)
        or generation != cursor.generation
        or not cursor.conn.execute("SELECT 1 FROM sqlite_master WHERE name='samples_by_path'").fetchone()
    )
    return SyncPlan(
        cursor=cursor,
        repos=repos,
        knowledge=knowledge,
        scans=list(scans),
        states=states,
        configs_fp=db.fingerprint(configs),
        deleted_files=deleted,
        prepared=p,
        publication=_evidence.Publication(generation, roots, p.active),
        refresh=refresh,
        needs_history=refresh and (rebuild or cursor.upgrade or not cursor.has_history),
    )


def _check_unchanged(conn: sqlite3.Connection, plan: SyncPlan) -> None:
    entries, env = plan.prepared.entries, plan.cursor.env
    if (
        db.meta(conn, _evidence.GENERATION) != plan.cursor.generation
        or _evidence.publish(conn, entries, env) != plan.prepared.active
    ):
        raise _base.MapChanged("Concurrent map update")
    if not _evidence.verify_entries(entries, plan.repos, plan.publication.roots, env):
        raise _base.MapChanged("Evidence changed")


def _save_inputs(conn: sqlite3.Connection, plan: SyncPlan) -> None:
    """Save what the next sync compares with. An offline source keeps its saved inputs."""
    ts_cache = {s.repo: s.ts_env for s in plan.scans if s.ts_env}
    _base.write_meta_json(conn, "source:ts-cache", ts_cache)
    stale = plan.cursor.previous_repos.keys() - plan.states.keys()
    keys = ((kind + r,) for r in stale for kind in ("source:stat:", "source:csharp:"))
    conn.executemany("DELETE FROM meta WHERE key=?", keys)
    for scan in plan.scans:
        if scan.baseline:
            _base.write_meta_json(conn, "source:csharp:" + scan.repo, scan.csharp)
            _base.write_meta_json(conn, "source:stat:" + scan.repo, scan.baseline.stats())


def _save_limitations(conn: sqlite3.Connection, plan: SyncPlan) -> None:
    found = {(s.repo, path): limit for s in plan.scans for path, limit in s.limitations.items()}
    previous = _base.read_meta_json(conn, "source:limitations", [], schema=list[tuple[str, str, str]])
    deleted = set(plan.deleted_files)
    labels = {
        "ambiguous project": "overlapping project configurations",
        "unsupported project config": "unsupported project configuration",
    }
    files = {
        (r, p, k)
        for r, p, k in previous
        if (r, p) not in deleted and not ((r, p) in found and k in labels.values())
    }
    files.update((r, p, labels[k]) for (r, p), (k, _) in found.items() if k in labels)
    files.update((r, p, "parse errors") for (r, p), (_, broken) in found.items() if broken)
    for file in plan.changes():
        if any(effect.has_unknown for s in file.symbols for effect in s.effects):
            files.add((file.repo, file.path, "dynamic expressions not summarized"))
        issues = {k for s in file.symbols for k in s.issues if k not in labels}
        files.update((file.repo, file.path, k[7:]) for k in issues if k.startswith("limit: "))
        if any(not k.startswith("limit: ") for k in issues):
            files.add((file.repo, file.path, "unsupported analysis"))
    _base.write_meta_json(conn, "source:limitations", sorted(files))


def _save(conn: sqlite3.Connection, plan: SyncPlan, history: GitHistory | None, saved: int) -> int:
    """Write the prepared map inside the caller's transaction and return the seeded control count."""
    cursor, prepared = plan.cursor, plan.prepared
    prior = db.meta(conn, "knowledge:inputs"), db.meta(conn, _evidence.PUBLISHED)
    db.put(conn, _evidence.GENERATION, plan.publication.generation)
    db.put(conn, "knowledge:revision", str(_evidence.REVISION))
    db.put(conn, "knowledge:inputs", db.fingerprint(plan.knowledge))
    db.put(conn, _evidence.PUBLISHED, prepared.published)
    _base.write_meta_json(conn, "knowledge:gaps", prepared.gaps)
    db.put(conn, "source:configs-fp", plan.configs_fp)
    if history:
        _base.write_meta_json(conn, "source:history", (saved, history.states))
        changes = [[r, p, c] for (r, p), c in sorted(history.churn.items()) if c]
        _base.write_meta_json(conn, "source:churn", changes)
    _save_inputs(conn, plan)
    _save_limitations(conn, plan)
    legacy = findings.legacy_routes(conn)
    save_files(conn, plan, saved, history, prior)
    seeded = seed_navigation(conn, _packet.saved_ms(conn) or saved, saved)
    tests = {s.repo: s.test_files for s in plan.scans if s.test_files}
    meta = dict(revision=cursor.extraction_revision, files=tests, seeded_controls=seeded)
    _base.write_meta_json(conn, "test_extraction", meta)
    nav.refresh_pages(conn, findings.refresh_routes(conn, legacy))
    return seeded


def _test_gaps(scans: list[RepoScan]) -> dict[str, dict[str, Counter[str]]]:
    found: dict[str, dict[str, Counter[str]]] = {}
    for scan in scans:
        for _, _, issues in scan.test_files.values():
            for kind, names in issues.items():
                found.setdefault(scan.repo, {}).setdefault(kind, Counter()).update(names)
    return found


def commit_sync(plan: SyncPlan, history: GitHistory | None = None) -> SyncResult:
    """Publish the plan atomically. Without history, the saved 30-day File Changes stay."""
    conn, scans, seeded = plan.cursor.conn, plan.scans, plan.cursor.seeded_controls
    parsed = sum(len(s.changes) for s in scans)  # A rebuild empties the lists.
    if plan.refresh:
        with db.write(conn):
            _check_unchanged(conn, plan)
            seeded = _save(conn, plan, history, plan.cursor.env.now_ms())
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
        reused=sum(len(s.files) for s in scans) - parsed,
        test_files=sum(len(s.test_files) for s in scans),
        skipped_unbound=sum(found[0] for s in scans for found in s.test_files.values()),
        seeded_controls=seeded,
        files=files,
        pages=pages,
        locators=locators,
        unresolved=unresolved,
        alias=alias,
        warnings=unresolved + alias,
        withheld_tests=sum(s.withheld_tests for s in scans),
        publication=plan.publication,
        unsupported={(s.repo, kind): n for s in scans for kind, n in s.unsupported.items()},
        test_gaps=_test_gaps(scans),
    )
