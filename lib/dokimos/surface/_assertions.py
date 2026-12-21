"""Bind the planner's citations to the current, configured source map."""

import os
import sqlite3
from pathlib import Path

import msgspec
from blake3 import blake3

from dokimos.core.config import load_config
from dokimos.core.files import read_regular, regular_file
from dokimos.core.report import Plan
from dokimos.core.sanitize import shown
from dokimos.store import codemap_store as store
from dokimos.store import db
from dokimos.store.navigation import Spec, existing_tests


def _dependencies(conn: sqlite3.Connection, root: Path, site: Spec) -> None:
    raw = db.meta(conn, "test_extraction")
    deps = msgspec.json.decode(raw)["files"][site.repo][site.file][1]
    if not isinstance(deps, dict) or len(deps) > 5:
        raise ValueError
    if not deps:
        return
    _, stats = msgspec.json.decode(db.meta(conn, "source:stat:" + site.repo), type=store.RepoStatCache)
    sql = "SELECT rel_path FROM indexed_files WHERE repo_id=? AND blake3_hash=? LIMIT 2"
    for name, digest in deps.items():
        if not isinstance(name, str) or not isinstance(digest, str):
            raise ValueError
        if not digest and not name.startswith("."):
            continue
        [(file,)] = conn.execute(sql, (site.repo, digest))
        if Path(file).is_absolute():
            raise ValueError
        with regular_file(root / file) as fd:
            stat = os.fstat(fd)
            if (stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns) != stats[file]:
                raise ValueError


def _read(conn: sqlite3.Connection, root: Path, site: Spec) -> set[tuple[int, int, str]]:
    from dokimos.codemap import pwtest

    sql = """SELECT blake3_hash FROM indexed_files JOIN repos USING(repo_id)
        WHERE repo_id=? AND rel_path=? AND repos.last_synced_ms IS NOT NULL"""
    (digest,) = conn.execute(sql, (site.repo, site.file)).fetchone()
    if Path(site.file).is_absolute() or shown(site.file) != site.file or not site.line:
        raise ValueError
    _dependencies(conn, root, site)
    data = read_regular(root / site.file, limit=1024 * 1024, private=False)
    if digest != blake3(data).hexdigest() or site.revision != digest[:16]:
        raise ValueError
    return pwtest.assertions(data.decode("utf-8-sig"))


def _safe_read(
    conn: sqlite3.Connection, roots: dict[str, Path], site: Spec
) -> set[tuple[int, int, str]] | None:
    try:
        return _read(conn, roots[site.repo], site)
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        return None


def _verified(conn: sqlite3.Connection, plan: Plan) -> dict[str, bool]:
    _, roots = store.check_workspace(conn, load_config())
    checked: dict[tuple[str, str], set[tuple[int, int, str]] | None] = {}
    verified: dict[str, bool] = {}
    for case in plan.cases:
        proof = case.assertion
        if not proof or not proof.declaration:
            continue
        app, _, route = proof.page.partition(":")
        page = conn.execute("SELECT page_id FROM pages WHERE route_pattern=?", (route,)).fetchone()
        if not page or app not in roots:
            continue
        for site in existing_tests(conn, page[0])[1]:
            if not _matches(site, proof.file, proof.declaration, proof.revision):
                continue
            key = site.repo, site.file
            if key not in checked and len(checked) < 3:
                checked[key] = _safe_read(conn, roots, site)
            if (calls := checked.get(key)) is not None:
                if (site.line, proof.line, proof.check) in calls:
                    verified[case.id] = True
                elif not proof.line and not proof.check and all(decl != site.line for decl, _, _ in calls):
                    verified[case.id] = False
    return verified


def _matches(site: Spec, file: str, line: int, revision: str) -> bool:
    return (
        site.title != "[withheld]"
        and file == f"{site.repo}:{site.file}"
        and line == site.line
        and revision == site.revision
        and len(revision) == 16
    )


def verify(database: Path, plan: Plan) -> dict[str, bool]:
    if not any(c.assertion for c in plan.cases):
        return {}
    try:
        with db.snapshot(database) as conn:
            return _verified(conn, plan)
    except (OSError, ValueError, sqlite3.Error, KeyError, TypeError, IndexError):
        return {}
