"""Hash local sources before opening the short SQLite write transaction."""

import os
import re
import shutil
import sqlite3
import stat
import subprocess
import time
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import msgspec
from blake3 import blake3

from dokimos.codemap import ts
from dokimos.core.config import KnowledgeInput, Repo
from dokimos.core.files import regular_file
from dokimos.core.models import Symbol
from dokimos.store import codemap_store as store
from dokimos.store import db
from dokimos.store.codemap_store import MapChanged as MapChanged
from dokimos.store.codemap_store import SyncResult as SyncResult

type GitRunner = Callable[..., str | None]

EXTRACTION_REVISION = 1
SKIP = {".git", ".dokimos", "node_modules", "dist", "build", "bin", "obj", ".venv"}
SUFFIXES = {".ts", ".tsx", ".js", ".jsx", ".cs", ".graphql", ".gql"}
_TS_SUFFIXES = frozenset({".ts", ".tsx", ".js", ".jsx"})
ASSETS = {".json", ".svg", ".png"}
_RACY_WINDOW_NS = 2_000_000_000
_UNSET = object()


def _parallel_map[K, V](items: list[K], fn: Callable[[K], V]) -> list[V]:
    if len(items) <= 1:
        return [fn(item) for item in items]
    with ThreadPoolExecutor(max_workers=min(8, len(items))) as pool:
        return list(pool.map(fn, items))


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


def _walk_scandir(root_str: str) -> Iterator[tuple[str, str, os.stat_result]]:
    root_real = os.path.realpath(root_str)
    sep = os.sep
    stack: list[tuple[str, str]] = [(root_str, "")]
    while stack:
        folder, prefix = stack.pop()
        if prefix:
            rel = prefix[:-1] if sep == "/" else prefix[:-1].replace("/", sep)
            if os.path.realpath(folder) != root_real + sep + rel:
                continue
        try:
            with os.scandir(folder) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            continue
        dirs: list[tuple[str, str]] = []
        for entry in entries:
            name = entry.name
            if name in SKIP:
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    dirs.append((entry.path, prefix + name + "/"))
                    continue
                ext = os.path.splitext(name)[1]
                if ext not in SUFFIXES and ext not in ASSETS:
                    continue
                info = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            mode = info.st_mode
            if stat.S_ISREG(mode) or (stat.S_ISLNK(mode) and config_file(name)):
                yield prefix + name, entry.path, info
        for item in reversed(dirs):
            stack.append(item)


def config_file(name: str) -> bool:
    return bool(re.fullmatch(r"(ts|js)config(?:\..+)?\.json", name))


def _present(file: Path) -> bool:
    # Only verify an explicit mapped filename. Never follow links or read excluded data.
    try:
        with regular_file(file):
            return True
    except (OSError, ValueError):
        return False


def _scan(
    root: Path, run_git: GitRunner | None = None, *, tracked: str | None | object = _UNSET
) -> Iterator[tuple[str, str, os.stat_result]]:
    raw = (
        (run_git or git)(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", ".")
        if tracked is _UNSET
        else tracked
    )
    root_str = str(root)
    if not isinstance(raw, str):
        yield from _walk_scandir(root_str)
        return
    # Recheck directories on the pre-commit scan, including replacements during parsing.
    direct: dict[tuple[str, int, int], bool] = {}
    sep = os.sep
    for path in sorted(set(raw.split("\0")) - {""}):
        if SKIP.intersection(path.split("/")):
            continue
        ext = os.path.splitext(path)[1]
        if ext not in SUFFIXES and ext not in ASSETS:
            continue
        file = root_str + sep + (path if sep == "/" else path.replace("/", sep))
        parent = os.path.dirname(file)
        try:
            pinfo = os.lstat(parent)
        except (FileNotFoundError, NotADirectoryError):
            continue
        key = (parent, pinfo.st_dev, pinfo.st_ino)
        if key not in direct:
            direct[key] = os.path.realpath(parent) == parent
        if not direct[key]:
            continue
        try:
            info = os.lstat(file)
        except FileNotFoundError:
            continue
        mode = info.st_mode
        if stat.S_ISREG(mode) or (stat.S_ISLNK(mode) and config_file(os.path.basename(file))):
            yield path, file, info


def _inputs(root: Path, run_git: GitRunner | None = None) -> Iterator[str]:
    return (path for path, _, _ in _scan(root, run_git))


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
    *,
    run_git: GitRunner | None = None,
    now: Callable[[], int] | None = None,
    env: store.WorkspaceEnv = store.DEFAULT_ENV,
) -> SyncResult:
    git_fn = git if run_git is None else run_git
    cursor = store.load_sync_cursor(conn, full=full, extraction_revision=EXTRACTION_REVISION)
    prior_interfaces: dict[str, dict[str, ts.Module]] | None = None

    def get_prior_interfaces() -> dict[str, dict[str, ts.Module]]:
        nonlocal prior_interfaces
        if prior_interfaces is None:
            prior_interfaces = (
                msgspec.json.decode(cursor.prior_interfaces_raw, type=dict[str, dict[str, ts.Module]])
                if cursor.prior_interfaces_raw
                else {}
            )
        return prior_interfaces

    old = dict(cursor.old_files)
    versions: dict[str, store.FileStat] = {}
    probes: dict[Path, bool] = {}
    batch = store.SyncBatch(repos, knowledge, full)
    deferred_ts: list[
        tuple[str, list[str], dict[str, bytes], set[str], Callable[[str], str], Callable[[str], bool]]
    ] = []
    resolved: list[tuple[Repo, Path]] = []
    for repo in repos:
        root = Path(repo.root).expanduser().resolve(strict=True)
        if not root.is_dir():
            raise NotADirectoryError(root)
        resolved.append((repo, root))

    def _repo_git(item: tuple[Repo, Path]) -> tuple[str | None, str | None]:
        _, root = item
        head = git_fn(root, "rev-parse", "HEAD")
        tracked = git_fn(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", ".")
        return head, tracked

    for (repo, root), (head_sha, tracked) in zip(resolved, _parallel_map(resolved, _repo_git), strict=True):
        state = store.RepoState(str(root), repo.role, head_sha)
        batch.updated_repos[repo.id] = state
        prior = cursor.previous_repos.get(repo.id)
        same_repo = prior is not None and (prior.root, prior.role) == (state.root, state.role)
        cached_meta = cursor.ts_cache.get(repo.id) if not full and not cursor.upgrade and same_repo else None
        repo_cached: dict[str, ts.Module] | None = None
        if cached_meta is None:
            repo_cached = get_prior_interfaces().get(repo.id, {})
        scan_start_ns = time.time_ns()
        prev_stat_entry = cursor.file_stats.get(repo.id) if not full and same_repo else None
        prev_stats = prev_stat_entry[1] if prev_stat_entry else {}
        prev_cutoff = (
            prev_stat_entry[0] - _RACY_WINDOW_NS
            if prev_stat_entry and prev_stat_entry[0] <= scan_start_ns
            else None
        )
        prev_test_files = cursor.test_files.get(repo.id, {})
        repo_stats: dict[str, store.FileStat] = {}
        settings: dict[str, bytes] = {}
        repo_configs: list[tuple[str, str]] = []
        assets: set[str] = set()
        ts_changed: dict[str, str] = {}
        ts_unchanged: list[str] = []
        ts_digests: dict[str, str] = {}
        for path, file, info in _scan(root, git_fn, tracked=tracked):
            cur_stat = (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
            versions[file] = cur_stat
            ext = os.path.splitext(path)[1]
            if ext in ASSETS and not config_file(os.path.basename(path)):
                assets.add(path)
                batch.configs.append((repo.id, path, "asset"))
                repo_configs.append((path, "asset"))
                continue
            if ext == ".json":
                data = b""
                if not stat.S_ISLNK(info.st_mode):
                    with regular_file(Path(file)) as fd, os.fdopen(fd, "rb", closefd=False) as stream:
                        data = stream.read(262145)
                cfg_digest = blake3(data).hexdigest()
                batch.configs.append((repo.id, path, cfg_digest))
                repo_configs.append((path, cfg_digest))
                settings[path] = data if len(data) <= 262144 else b""
                continue
            repo_stats[path] = cur_stat
            test = _test(path, repo.role)
            can_reuse = (
                not full
                and (test or not cursor.upgrade)
                and same_repo
                and (not test or path in prev_test_files)
            )
            file_data: bytes | None = None
            if (
                can_reuse
                and prev_cutoff is not None
                and prev_stats.get(path) == cur_stat
                and max(info.st_mtime_ns, info.st_ctime_ns) <= prev_cutoff
                and (repo.id, path) in old
            ):
                digest = old[repo.id, path]
                same = True
            else:
                with open(file, "rb") as stream:
                    file_data = stream.read()
                digest = blake3(file_data).hexdigest()
                same = can_reuse and old.get((repo.id, path)) == digest
            batch.manifest.append((repo.id, path, digest))
            if test:
                counts = batch.test_files.setdefault(repo.id, {})
                if same:
                    counts[path] = prev_test_files[path]
            elif ext in _TS_SUFFIXES:
                ts_digests[path] = digest
                if same and (cached_meta is not None or (repo_cached is not None and path in repo_cached)):
                    ts_unchanged.append(path)
                else:
                    if file_data is None:
                        with open(file, "rb") as stream:
                            file_data = stream.read()
                    ts_changed[path] = file_data.decode("utf-8-sig", errors="replace")
                continue
            if same:
                del old[repo.id, path]
                batch.reused += 1
                continue
            if file_data is None:
                with open(file, "rb") as stream:
                    file_data = stream.read()
            symbols, seeds, skipped = parse_file(
                path, repo.role, file_data.decode("utf-8-sig", errors="replace")
            )
            if test:
                batch.test_files[repo.id][path] = skipped
            batch.changes.append(store.FileExtract(repo.id, path, digest, ext[1:], symbols, seeds))
        batch.file_stats[repo.id] = (scan_start_ns, repo_stats)

        repo_probes: dict[str, bool] = {}

        def excluded(candidate: str, base: Path = root, recorded: dict[str, bool] = repo_probes) -> bool:
            path_obj = Path(candidate)
            if path_obj.suffix not in _TS_SUFFIXES or SKIP.intersection(path_obj.parts):
                return False
            target = base / path_obj
            if target not in probes:
                probes[target] = _present(target)
            recorded[candidate] = probes[target]
            return probes[target]

        def read_source(p: str, base: Path = root) -> str:
            return (base / p).read_bytes().decode("utf-8-sig", errors="replace")

        cfg_fp = db.fingerprint(repo_configs)
        same_env = False
        if cached_meta is not None:
            saved_fp, saved_ts_count, saved_probes = cached_meta
            if cfg_fp == saved_fp and len(ts_digests) == saved_ts_count:
                probes_ok = True
                for cand, was_present in saved_probes.items():
                    target = root / cand
                    now_present = _present(target)
                    probes[target] = now_present
                    repo_probes[cand] = now_present
                    if now_present != was_present:
                        probes_ok = False
                same_env = probes_ok

        if same_env and not ts_changed:
            for path in ts_unchanged:
                del old[repo.id, path]
                batch.reused += 1
            batch.ts_cache[repo.id] = (cfg_fp, len(ts_digests), repo_probes)
            deferred_ts.append((repo.id, ts_unchanged, settings, assets, read_source, excluded))
            continue

        if repo_cached is None:
            repo_cached = get_prior_interfaces().get(repo.id, {})
            still_unchanged: list[str] = []
            for path in ts_unchanged:
                if path in repo_cached:
                    still_unchanged.append(path)
                else:
                    ts_changed[path] = read_source(path)
                    same_env = False
            ts_unchanged = still_unchanged

        extracted = ts.analyze_repo(
            ts_changed, ts_unchanged, settings, assets, repo_cached, read_source, excluded, same_env=same_env
        )
        batch.interfaces[repo.id] = extracted.interfaces
        batch.ts_cache[repo.id] = (cfg_fp, len(ts_digests), repo_probes)
        for path, alias_map in extracted.aliases.items():
            batch.aliases[repo.id, path] = alias_map
        for path, error_map in extracted.errors.items():
            batch.errors[repo.id, path] = error_map
        for path in extracted.reused:
            del old[repo.id, path]
            batch.reused += 1
        for path, symbols in extracted.symbols.items():
            batch.changes.append(
                store.FileExtract(repo.id, path, ts_digests[path], os.path.splitext(path)[1][1:], symbols)
            )
    batch.probes = sorted(str(file) for file, present in probes.items() if present)
    batch.deleted_files = tuple(old)
    plan = store.prepare_sync(conn, cursor, batch, env=env)
    churn: Counter[tuple[str, str]] = Counter()
    history: dict[str, str] = {}
    if plan.refresh:
        for repo_id, def_unchanged, def_settings, def_assets, def_read, def_excluded in deferred_ts:
            repo_cached = get_prior_interfaces().get(repo_id, {})
            extracted = ts.analyze_repo(
                {},
                def_unchanged,
                def_settings,
                def_assets,
                repo_cached,
                def_read,
                def_excluded,
                same_env=True,
            )
            batch.interfaces[repo_id] = extracted.interfaces
            for path, alias_map in extracted.aliases.items():
                batch.aliases[repo_id, path] = alias_map
            for path, error_map in extracted.errors.items():
                batch.errors[repo_id, path] = error_map
        log_args = ("log", "--since=30 days ago", "--format=", "--name-only", "-z", "--relative", "--", ".")
        repo_items = list(batch.updated_repos.items())
        logs = _parallel_map(repo_items, lambda item: git_fn(Path(item[1].root), *log_args))
        for (key, _), log in zip(repo_items, logs, strict=True):
            if log is None:
                history[key] = "unavailable"
                continue
            paths = [p for p in log.split("\0") if p]
            history[key] = "available" if paths else "empty"
            churn.update((key, p) for p in paths)

        # Check inputs after the slow parse/history pass and serialize competing publications.
        def _scan_versions(state: store.RepoState) -> dict[str, store.FileStat]:
            return {
                file: (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
                for _, file, info in _scan(Path(state.root), git_fn)
            }

        current: dict[str, store.FileStat] = {}
        for part in _parallel_map(list(batch.updated_repos.values()), _scan_versions):
            current.update(part)
        if current != versions or any(_present(p) != present for p, present in probes.items()):
            raise MapChanged("Map inputs changed")
    return store.commit_sync(conn, plan, churn=churn, history=history, now=now, env=env)
