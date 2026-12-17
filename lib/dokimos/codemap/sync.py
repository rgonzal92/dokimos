"""Hash local sources before opening the short SQLite write transaction."""

import os
import re
import shutil
import sqlite3
import stat
import subprocess
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

from blake3 import blake3

from dokimos.codemap import ts
from dokimos.core.config import KnowledgeInput, Repo
from dokimos.core.files import regular_file
from dokimos.core.models import Symbol
from dokimos.store import codemap_store as store
from dokimos.store import db, evidence
from dokimos.store.codemap_store import MapChanged as MapChanged
from dokimos.store.codemap_store import SyncResult as SyncResult

EXTRACTION_REVISION = 1
SKIP = {".git", ".dokimos", "node_modules", "dist", "build", "bin", "obj", ".venv"}
SUFFIXES = {".ts", ".tsx", ".js", ".jsx", ".cs", ".graphql", ".gql"}
ASSETS = {".json", ".svg", ".png"}


def git(root: Path, *args: str) -> str | None:
    exe = shutil.which("git")
    if exe:
        try:
            result = subprocess.run(  # noqa: S603 - callers supply fixed read-only Git operations
                [exe, *args], cwd=root, capture_output=True, timeout=15, encoding="utf-8", errors="replace"
            )
            if not result.returncode:
                return result.stdout
        except (OSError, subprocess.TimeoutExpired):
            pass
    return None


def _files(root: Path) -> Iterator[str]:
    tracked = git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", ".")
    if tracked is not None:
        yield from sorted(set(tracked.split("\0")) - {""})
    else:
        for folder, dirs, files in root.walk():
            dirs[:] = sorted(set(dirs) - SKIP)
            prefix = "" if folder == root else folder.relative_to(root).as_posix() + "/"
            for name in sorted(files):
                yield prefix + name


def config_file(name: str) -> bool:
    return bool(re.fullmatch(r"(ts|js)config(?:\..+)?\.json", name))


def _present(file: Path) -> bool:
    # Only verify an explicit mapped filename. Never follow links or read excluded data.
    try:
        with regular_file(file):
            return True
    except (OSError, ValueError):
        return False


def _scan(root: Path) -> Iterator[tuple[str, Path, os.stat_result]]:
    # Recheck directories on the pre-commit scan, including replacements during parsing.
    direct: dict[tuple[Path, int, int], bool] = {}
    for path in _files(root):
        if SKIP.intersection(path.split("/")):
            continue
        ext = os.path.splitext(path)[1]
        if ext not in SUFFIXES and ext not in ASSETS:
            continue
        file = root / path
        parent = file.parent
        try:
            pinfo = parent.lstat()
        except (FileNotFoundError, NotADirectoryError):
            continue
        key = parent, pinfo.st_dev, pinfo.st_ino
        if key not in direct:
            direct[key] = parent.resolve() == parent
        if not direct[key]:
            continue
        try:
            info = file.lstat()
        except FileNotFoundError:
            continue
        mode = info.st_mode
        if stat.S_ISREG(mode) or (stat.S_ISLNK(mode) and config_file(file.name)):
            yield path, file, info


def _inputs(root: Path) -> Iterator[str]:
    return (path for path, _, _ in _scan(root))


def _test(path: str, role: str) -> bool:
    return not path.endswith((".cs", ".graphql", ".gql")) and (role == "tests" or ".spec." in path)


def parse_file(path: str, role: str, source: str) -> tuple[list[Symbol], store.Seeds, int]:
    from ast_grep_py import SgRoot

    from dokimos.codemap import csharp, graphql, pwtest

    if path.endswith(".cs"):
        return csharp.extract(source), [], 0
    if path.endswith((".graphql", ".gql")):
        return graphql.extract(source), [], 0
    if _test(path, role):
        return [], *pwtest.extract(SgRoot(source, "tsx").root())
    return ts.extract_source(source), [], 0


def sync_repos(
    conn: sqlite3.Connection,
    repos: tuple[Repo, ...],
    full: bool = False,
    knowledge: tuple[KnowledgeInput, ...] = (),
) -> SyncResult:
    cursor = store.load_sync_cursor(
        conn,
        full=full,
        extraction_revision=EXTRACTION_REVISION,
        interface_schema=dict[str, dict[str, ts.Module]],
    )
    old = dict(cursor.old_files)
    manifest: list[tuple[str, str, str]] = []
    versions: dict[Path, tuple[int, int, int]] = {}
    probes: dict[Path, bool] = {}
    files: dict[str, dict[str, int]] = {}
    updated: dict[str, tuple[str, str, str | None]] = {}
    changes: list[store.FileChange] = []
    interfaces: dict[str, dict[str, ts.Module]] = {}
    aliases: dict[tuple[str, str], dict[str, list[tuple[str, str]]]] = {}
    errors: dict[tuple[str, str], dict[str, str]] = {}
    configs = []
    reused = 0
    for repo in repos:
        root = Path(repo.root).expanduser().resolve(strict=True)
        if not root.is_dir():
            raise NotADirectoryError(root)
        updated[repo.id] = (str(root), repo.role, git(root, "rev-parse", "HEAD"))
        repo_cached: dict[str, ts.Module] = cursor.prior_interfaces.get(repo.id, {})
        settings: dict[str, bytes] = {}
        assets: set[str] = set()
        ts_changed: dict[str, str] = {}
        ts_unchanged: list[str] = []
        ts_digests: dict[str, str] = {}
        for path, file, info in _scan(root):
            versions[file] = (info.st_ino, info.st_size, info.st_ctime_ns)
            if file.suffix in ASSETS and not config_file(file.name):
                assets.add(path)
                configs.append((repo.id, path, "asset"))
                continue
            if path.endswith(".json"):
                data = b""
                if not stat.S_ISLNK(info.st_mode):
                    with regular_file(file) as fd, os.fdopen(fd, "rb", closefd=False) as stream:
                        data = stream.read(262145)
                configs.append((repo.id, path, blake3(data).hexdigest()))
                settings[path] = data if len(data) <= 262144 else b""
                continue
            data = file.read_bytes()
            digest = blake3(data).hexdigest()
            manifest.append((repo.id, path, digest))
            test = _test(path, repo.role)
            same = (
                not full
                and (test or not cursor.upgrade)
                and cursor.previous_repos.get(repo.id, ())[:2] == updated[repo.id][:2]
                and old.get((repo.id, path)) == digest
            )
            if test:
                counts = files.setdefault(repo.id, {})
                same = same and path in cursor.test_files.get(repo.id, {})
                if same:
                    counts[path] = cursor.test_files[repo.id][path]
            elif file.suffix in {".ts", ".tsx", ".js", ".jsx"}:
                ts_digests[path] = digest
                if same and path in repo_cached:
                    ts_unchanged.append(path)
                else:
                    ts_changed[path] = data.decode("utf-8-sig", errors="replace")
                continue
            if same:
                del old[repo.id, path]
                reused += 1
                continue
            symbols, seeds, skipped = parse_file(path, repo.role, data.decode("utf-8-sig", errors="replace"))
            if test:
                files[repo.id][path] = skipped
            changes.append((repo.id, path, digest, file.suffix[1:], symbols, seeds))

        def excluded(candidate: str, base: Path = root) -> bool:
            path = Path(candidate)
            if path.suffix not in {".ts", ".tsx", ".js", ".jsx"} or SKIP.intersection(path.parts):
                return False
            target = base / path
            if target not in probes:
                probes[target] = _present(target)
            return probes[target]

        def read_source(p: str, base: Path = root) -> str:
            return (base / p).read_bytes().decode("utf-8-sig", errors="replace")

        extracted = ts.analyze_repo(
            ts_changed, ts_unchanged, settings, assets, repo_cached, read_source, excluded
        )
        interfaces[repo.id] = extracted.interfaces
        for path, alias_map in extracted.aliases.items():
            aliases[repo.id, path] = alias_map
        for path, error_map in extracted.errors.items():
            errors[repo.id, path] = error_map
        for path in extracted.reused:
            del old[repo.id, path]
            reused += 1
        for path, symbols in extracted.symbols.items():
            changes.append((repo.id, path, ts_digests[path], Path(path).suffix[1:], symbols, []))
    prepared = evidence.prepare(conn, knowledge, repos, updated, manifest)
    probes_ok = sorted(str(file) for file, present in probes.items() if present)
    fingerprint = db.fingerprint(
        evidence.REVISION, updated, manifest, configs, knowledge, prepared.published, prepared.gaps, probes_ok
    )
    refresh = (
        bool(changes)
        or bool(old)
        or updated != cursor.previous_repos
        or full
        or not cursor.test_revision_ok
        or fingerprint != cursor.generation
    )
    churn: Counter[tuple[str, str]] = Counter()
    history: dict[str, str] = {}
    if refresh:
        log_args = ("log", "--since=30 days ago", "--format=", "--name-only", "-z", "--relative", "--", ".")
        for key, (folder, _, _) in updated.items():
            log = git(Path(folder), *log_args)
            if log is None:
                history[key] = "unavailable"
                continue
            paths = [p for p in log.split("\0") if p]
            history[key] = "available" if paths else "empty"
            churn.update((key, p) for p in paths)
        # Check inputs after the slow parse/history pass and serialize competing publications.
        current = {
            file: (info.st_ino, info.st_size, info.st_ctime_ns)
            for folder, _, _ in updated.values()
            for _, file, info in _scan(Path(folder))
        }
        if current != versions or any(_present(p) != present for p, present in probes.items()):
            raise MapChanged("Map inputs changed")
    return store.commit_sync(
        conn,
        cursor,
        refresh=refresh,
        fingerprint=fingerprint,
        repos=repos,
        knowledge=knowledge,
        prepared=prepared,
        updated_repos=updated,
        deleted_files=old.keys(),
        changes=changes,
        interfaces=interfaces,
        churn=churn,
        history=history,
        aliases=aliases,
        errors=errors,
        test_files=files,
        reused=reused,
    )
