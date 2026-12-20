"""Hash local sources before opening the short SQLite write transaction."""

import os
import re
import sqlite3
import stat
import time
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import msgspec
from blake3 import blake3

from dokimos.codemap import _git, pwtest, ts
from dokimos.codemap._git import GitListingError as GitListingError
from dokimos.codemap._git import GitRunner as GitRunner
from dokimos.codemap._git import git as git
from dokimos.core.config import KnowledgeInput, Repo
from dokimos.core.files import regular_file
from dokimos.core.models import Symbol
from dokimos.core.sanitize import mask, private
from dokimos.store import codemap_store as store
from dokimos.store import db
from dokimos.store.codemap_store import MapChanged as MapChanged
from dokimos.store.codemap_store import SyncResult as SyncResult

EXTRACTION_REVISION = 9
_HISTORY = ("log", "--since=30 days ago", "--format=", "--name-only", "-z", "--relative", "--", ".")
SKIP = {".git", ".dokimos", "node_modules", "dist", "build", "bin", "obj", ".venv"}
SUFFIXES = {".ts", ".tsx", ".js", ".jsx", ".cs", ".graphql", ".gql"}
_TS_SUFFIXES = frozenset({".ts", ".tsx", ".js", ".jsx"})
ASSETS = {".json", ".svg", ".png"}
_CONFIG_FILE = re.compile(r"(ts|js)config(?:\..+)?\.json")
_RACY_WINDOW_NS = 2_000_000_000
_MOD_DECODER = msgspec.json.Decoder(ts.Module)


class _LazyModules(Mapping[str, ts.Module]):
    """Load per-file TS Module JSON lazily from indexed_files.module_json."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        repo_id: str,
        paths: set[str],
        legacy: dict[str, ts.Module] | None = None,
    ) -> None:
        self._conn = conn
        self._repo = repo_id
        self._paths = set(legacy) if legacy is not None else set(paths)
        self._cache: dict[str, ts.Module] = dict(legacy) if legacy is not None else {}
        self._preloaded = legacy is not None

    def preload(self) -> None:
        if self._preloaded:
            return
        self._preloaded = True
        for path, raw in store.load_repo_modules_raw(self._conn, self._repo).items():
            if path not in self._cache:
                self._cache[path] = _MOD_DECODER.decode(raw)

    def __getitem__(self, key: str) -> ts.Module:
        if key in self._cache:
            return self._cache[key]
        if key not in self._paths:
            raise KeyError(key)
        raw = store.load_repo_module_raw(self._conn, self._repo, key)
        if raw is None:
            raise KeyError(key)
        mod = _MOD_DECODER.decode(raw)
        self._cache[key] = mod
        return mod

    def __iter__(self) -> Iterator[str]:
        return iter(self._paths)

    def __len__(self) -> int:
        return len(self._paths)

    def __contains__(self, key: object) -> bool:
        return key in self._paths


def _parallel_map[K, V](items: list[K], fn: Callable[[K], V]) -> list[V]:
    if len(items) <= 1:
        return [fn(item) for item in items]
    with ThreadPoolExecutor(max_workers=min(8, len(items))) as pool:
        return list(pool.map(fn, items))


def _supported(name: str) -> bool:
    ext = os.path.splitext(name)[1]
    return ext in SUFFIXES or ext in ASSETS


def _walk_scandir(root_str: str, include: Callable[[str], bool]) -> Iterator[tuple[str, str, os.stat_result]]:
    root_real = os.path.realpath(root_str)
    sep = os.sep
    stack: list[tuple[str, str]] = [(root_str, "")]
    while stack:
        folder, prefix = stack.pop()
        if prefix:
            rel = prefix[:-1] if sep == "/" else prefix[:-1].replace("/", sep)
            if os.path.realpath(folder) != root_real + sep + rel:
                continue
        with os.scandir(folder) as it:
            entries = sorted(it, key=lambda e: e.name)
        dirs: list[tuple[str, str]] = []
        for entry in entries:
            name = entry.name
            if name in SKIP:
                continue
            if entry.is_dir(follow_symlinks=False):
                dirs.append((entry.path, prefix + name + "/"))
                continue
            if not include(name):
                continue
            info = entry.stat(follow_symlinks=False)
            mode = info.st_mode
            if stat.S_ISREG(mode) or (stat.S_ISLNK(mode) and _CONFIG_FILE.fullmatch(name)):
                yield prefix + name, entry.path, info
        for item in reversed(dirs):
            stack.append(item)


def _present(file: Path) -> bool:
    # Check only the mapped name; never follow links or read excluded data (test_generated_enum_alias_counts).
    try:
        with regular_file(file):
            return True
    except (OSError, ValueError):
        return False


def _scan(
    root: Path, raw: str | None, include: Callable[[str], bool] = _supported
) -> Iterator[tuple[str, str, os.stat_result]]:
    root_str = str(root)
    if raw is None:
        yield from _walk_scandir(root_str, include)
        return
    # Recheck directories on the pre-commit scan, including replacements during parsing.
    direct: dict[tuple[str, int, int], bool] = {}
    sep = os.sep
    for path in sorted(set(raw.split("\0")) - {""}):
        if SKIP.intersection(path.split("/")):
            continue
        if not include(path):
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
        if stat.S_ISREG(mode) or (stat.S_ISLNK(mode) and _CONFIG_FILE.fullmatch(os.path.basename(file))):
            yield path, file, info


def _inputs(root: Path, run_git: GitRunner | None = None) -> Iterator[str]:
    return (path for path, _, _ in _scan(root, _git.inputs(root, run_git or git)))


def _test(path: str, role: str) -> bool:
    return not path.endswith((".cs", ".graphql", ".gql")) and (role == "tests" or ".spec." in path)


def _withheld(path: str) -> bool:
    return private(path) or mask(path) != path or ".." in Path(path).parts


def untracked_sources(root: Path, role: str, raw: str) -> Iterator[str]:
    for path, _, _ in _scan(root.resolve(), raw):
        if os.path.splitext(path)[1] in SUFFIXES and not (_test(path, role) and _withheld(path)):
            yield path


def parse_file(path: str, role: str, source: str) -> tuple[list[Symbol], store.Seeds, int]:
    from ast_grep_py import SgRoot

    from dokimos.codemap import csharp, graphql

    if path.endswith(".cs"):
        return csharp.extract(source), [], 0
    if path.endswith((".graphql", ".gql")):
        return graphql.extract(source), [], 0
    if _test(path, role):
        return [], *pwtest.extract(SgRoot(source, "tsx").root(), {})
    return ts.extract_source(source), [], 0


def _digest(
    file: str,
    current: store.FileStat,
    previous: store.FileStat | None,
    cutoff: int | None,
    cached: str | None,
) -> tuple[str, bytes | None]:
    if cached and cutoff and current == previous and max(current[2:]) <= cutoff:
        return cached, None
    with open(file, "rb") as stream:
        data = stream.read()
    return blake3(data).hexdigest(), data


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
    legacy_interfaces: dict[str, dict[str, ts.Module]] | None = None

    def get_legacy_interfaces() -> dict[str, dict[str, ts.Module]]:
        nonlocal legacy_interfaces
        if legacy_interfaces is None:
            raw = store.load_legacy_interfaces_raw(conn) if cursor.legacy_interfaces else ""
            legacy_interfaces = msgspec.json.decode(raw, type=dict[str, dict[str, ts.Module]]) if raw else {}
        return legacy_interfaces

    def repo_modules(repo_id: str) -> _LazyModules:
        paths = cursor.ts_module_paths.get(repo_id, set())
        if not paths and cursor.legacy_interfaces:
            return _LazyModules(conn, repo_id, set(), get_legacy_interfaces().get(repo_id, {}))
        return _LazyModules(conn, repo_id, paths)

    old = dict(cursor.old_files)
    versions: dict[str, store.FileStat] = {}
    probes: dict[Path, bool] = {}
    withheld_tests = 0
    unsupported: Counter[str] = Counter()
    batch = store.SyncBatch(repos, knowledge, full)
    legacy_backfill: list[str] = []
    roots = _git.roots(repos)

    def _available() -> list[tuple[Repo, Path]]:
        for repo, (root, identity) in roots.items():
            if not identity:
                prior = cursor.previous_repos.get(repo.id)
                batch.updated_repos[repo.id] = store.RepoState.missing(root, repo.role, prior)
        return [(repo, path) for repo, (path, identity) in roots.items() if identity]

    resolved = _available()

    def _repo_git(item: tuple[Repo, Path]) -> tuple[str | None, str | None]:
        """Reserve a null head for non-Git roots. A listed tree without a commit uses an empty head."""
        repo, root = item
        prior = cursor.previous_repos.get(repo.id)
        was_git = prior is not None and prior.root == str(root) and prior.head_sha is not None
        head = git_fn(root, "rev-parse", "HEAD")
        tracked = _git.inputs(root, git_fn, known_git=was_git or head is not None)
        if tracked is not None and head is None:
            head = ""
        return head, tracked

    for (repo, root), (head_sha, tracked) in zip(resolved, _parallel_map(resolved, _repo_git), strict=True):
        state = store.RepoState(str(root), repo.role, head_sha)
        batch.updated_repos[repo.id] = state
        prior = cursor.previous_repos.get(repo.id)
        same_repo = prior is not None and (prior.root, prior.role) == (state.root, state.role)
        cached_meta = cursor.ts_cache.get(repo.id) if not full and not cursor.upgrade and same_repo else None
        repo_cached: _LazyModules | None = None
        if cached_meta is None:
            repo_cached = repo_modules(repo.id)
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
        specs: dict[str, store.SpecStats | None] = {}

        def include(name: str, source: str = repo.id) -> bool:
            if _supported(name):
                return True
            unsupported[source] += 1
            return False

        for path, file, info in _scan(root, tracked, include):
            cur_stat = (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
            versions[file] = cur_stat
            ext = os.path.splitext(path)[1]
            if ext in ASSETS and not _CONFIG_FILE.fullmatch(os.path.basename(path)):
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
            test = _test(path, repo.role)
            if test and _withheld(path):
                withheld_tests += 1
                continue
            repo_stats[path] = cur_stat
            can_reuse = (
                not full
                and (test or not cursor.upgrade)
                and same_repo
                and (not test or path in prev_test_files)
            )
            cached = old.get((repo.id, path)) if can_reuse else None
            digest, file_data = _digest(file, cur_stat, prev_stats.get(path), prev_cutoff, cached)
            same = digest == cached
            batch.manifest.append((repo.id, path, digest))
            if test:
                specs[path] = prev_test_files[path] if same else None
                ts_digests[path] = digest
                continue
            if ext in _TS_SUFFIXES:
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
            symbols, _, _ = parse_file(path, repo.role, file_data.decode("utf-8-sig", errors="replace"))
            batch.changes.append(store.FileExtract(repo.id, path, digest, ext[1:], symbols))
        for path, stats, seeds in pwtest.analyze(specs, ts_digests, settings, root):
            batch.test_files.setdefault(repo.id, {})[path] = stats
            digest = ts_digests.pop(path)
            if seeds is None:
                del old[repo.id, path]
                batch.reused += 1
            else:
                batch.changes.append(
                    store.FileExtract(repo.id, path, digest, Path(path).suffix[1:], [], seeds)
                )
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
            if cursor.legacy_interfaces and ts_unchanged:
                legacy_backfill.append(repo.id)
            continue

        if repo_cached is None:
            repo_cached = repo_modules(repo.id)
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
        batch.ts_cache[repo.id] = (cfg_fp, len(ts_digests), repo_probes)
        for path in extracted.reused:
            del old[repo.id, path]
            batch.reused += 1
            if path in extracted.updated or (cursor.legacy_interfaces and path in extracted.interfaces):
                batch.module_updates[repo.id, path] = msgspec.json.encode(extracted.interfaces[path]).decode()
        for path, symbols in extracted.symbols.items():
            mod = extracted.interfaces[path]
            prior_mod = repo_cached.get(path)
            if mod.aliases or mod.errors or (prior_mod and (prior_mod.aliases or prior_mod.errors)):
                batch.delta_alias_clean = False
            batch.changes.append(
                store.FileExtract(
                    repo.id,
                    path,
                    ts_digests[path],
                    os.path.splitext(path)[1][1:],
                    symbols,
                    module_json=msgspec.json.encode(mod).decode(),
                )
            )
    batch.probes = sorted(str(file) for file, present in probes.items() if present)
    batch.deleted_files = tuple(old)
    plan = store.prepare_sync(conn, cursor, batch, env=env)
    churn: Counter[tuple[str, str]] = Counter()
    history = dict.fromkeys(batch.updated_repos.keys() - batch.file_stats.keys(), "unavailable")
    refresh_history = (
        batch.full
        or cursor.upgrade
        or not cursor.test_revision_ok
        or batch.updated_repos != cursor.previous_repos
        or cursor.history_state == "unrecorded"
        or not cursor.has_churn
    )
    if plan.refresh:
        for repo_id in legacy_backfill:
            for path, mod in get_legacy_interfaces().get(repo_id, {}).items():
                batch.module_updates[repo_id, path] = msgspec.json.encode(mod).decode()
        if refresh_history:
            logs = _parallel_map(resolved, lambda item: git_fn(item[1], *_HISTORY))
            for (repo, _), log in zip(resolved, logs, strict=True):
                key = repo.id
                if log is None:
                    history[key] = "unavailable"
                    continue
                paths = [p for p in log.split("\0") if p]
                history[key] = "available" if paths else "empty"
                churn.update((key, p) for p in paths if p in batch.file_stats[key][1])

        # Check inputs after the slow parse/history pass and serialize competing publications.
        def _scan_versions(state: store.RepoState) -> dict[str, store.FileStat]:
            root = Path(state.root)
            tracked = _git.inputs(root, git_fn, known_git=state.head_sha is not None)
            return {
                file: (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
                for _, file, info in _scan(root, tracked)
            }

        current: dict[str, store.FileStat] = {}
        for part in _parallel_map([s for s in batch.updated_repos.values() if not s.offline], _scan_versions):
            current.update(part)
        if current != versions or any(_present(p) != present for p, present in probes.items()):
            raise MapChanged("Map inputs changed")
    if roots != _git.roots(repos):
        raise MapChanged("Map inputs changed")
    result = store.commit_sync(
        conn, plan, churn=churn, history=history, refresh_history=refresh_history, now=now, env=env
    )
    return msgspec.structs.replace(result, withheld_tests=withheld_tests, unsupported=dict(unsupported))
