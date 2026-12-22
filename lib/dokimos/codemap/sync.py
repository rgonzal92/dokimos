"""Hash local sources before opening the short SQLite write transaction."""

import os
import sqlite3
import stat
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import msgspec
from blake3 import blake3

from dokimos.codemap import NON_CODE, _files, _git, csharp, pwtest, ts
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

EXTRACTION_REVISION = 17
_HISTORY = ("log", "--since=30 days ago", "--format=", "--name-only", "-z", "--relative", "--", ".")
SKIP = _files.ALWAYS_SKIP | _files.BUILD_SKIP
SUFFIXES = {".ts", ".tsx", ".js", ".jsx", ".cs", ".graphql", ".gql"}
_TS_SUFFIXES = (".ts", ".tsx", ".js", ".jsx")
ASSETS = {".json", ".svg", ".png"}
_MAX_HELD_TEXT_BYTES = 4 * 1024 * 1024


def _parallel_map[K, V](items: list[K], fn: Callable[[K], V]) -> list[V]:
    if len(items) <= 1:
        return [fn(item) for item in items]
    with ThreadPoolExecutor(max_workers=min(8, len(items))) as pool:
        return list(pool.map(fn, items))


def _extension(name: str) -> str:
    ext = os.path.splitext(name)[1][1:].lower()
    if name.lower() == ".gitignore":
        return "gitignore"
    if ext in NON_CODE or ext in {"java", "py", "go", "rs", "vue", "sql"}:
        return ext
    return "other" if ext else "extensionless"


def _generated(name: str) -> bool:
    path = name.lower()
    return path.endswith(".cs") and (
        "migrations" in path.split("/")[:-1] or path.endswith((".g.cs", ".designer.cs", ".generated.cs"))
    )


def _supported(name: str) -> bool:
    ext = os.path.splitext(name)[1]
    return (ext in SUFFIXES or ext in ASSETS) and not _generated(name)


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
    if raw is None:
        return _files.walk(str(root), include, [])
    names = set(raw.split("\0")) - {""}
    return _files.listed(str(root), (p for p in names if not SKIP.intersection(p.split("/")) and include(p)))


def _inputs(root: Path, run_git: GitRunner | None = None) -> Iterator[str]:
    return (path for path, _, _ in _scan(root, _git.inputs(root, run_git or git)))


def _test(path: str, role: str) -> bool:
    return not path.endswith((".cs", ".graphql", ".gql")) and (role == "tests" or ".spec." in path)


def _withheld(path: str) -> bool:
    return private(path) or mask(path) != path or ".." in Path(path).parts


def _source(path: str, role: str) -> bool:
    return (
        os.path.splitext(path)[1] in SUFFIXES
        and not _generated(path)
        and not (_test(path, role) and _withheld(path))
    )


def untracked_sources(root: Path, role: str, raw: str) -> Iterator[str]:
    return (path for path, _, _ in _scan(root.resolve(), raw) if _source(path, role))


def parse_file(path: str, role: str, source: str) -> tuple[list[Symbol], store.Seeds, int]:
    from ast_grep_py import SgRoot

    from dokimos.codemap import graphql

    if path.endswith(".cs"):
        return csharp.extract(source), [], 0
    if path.endswith((".graphql", ".gql")):
        return graphql.extract(source), [], 0
    if _test(path, role):
        return [], *pwtest.extract(SgRoot(source, "tsx").root(), {})
    return ts.extract_source(source), [], 0


def _inclusion(unsupported: Counter[str]) -> Callable[[str], bool]:
    def include(name: str) -> bool:
        if _supported(name):
            return True
        unsupported["generated" if _generated(name) else _extension(name)] += 1
        return False

    return include


def _list_files(
    root: Path, raw: str | None, role: str, unsupported: Counter[str]
) -> Iterator[tuple[str, str, os.stat_result]]:
    """Yield map inputs, then count the source files left out because they sit in build folders."""
    include = _inclusion(unsupported)
    count, partial = 0, False
    if raw is None:
        folders: list[tuple[str, str]] = []
        yield from _files.walk(str(root), include, folders)
        count, partial = _files.count_sources(folders, lambda path: _source(path, role))
    else:
        yield from _scan(root, raw, include)
        names = sorted(
            {path for path in raw.split("\0") if _files.in_build_folder(path) and _source(path, role)}
        )
        partial = len(names) > _files.BUILD_ENTRIES
        try:
            for _ in _files.listed(str(root), names[: _files.BUILD_ENTRIES]):
                count += 1
        except OSError:
            partial = True
    if count or partial:
        unsupported["build_folders_partial" if partial else "build_folders"] = count


def _config(file: str, info: os.stat_result) -> bytes:
    if stat.S_ISLNK(info.st_mode):
        return b""
    with regular_file(Path(file)) as fd, os.fdopen(fd, "rb", closefd=False) as stream:
        return stream.read(262145)


class _Source:
    """Read one source and extract only the files that changed since the last sync."""

    def __init__(self, repo: Repo, state: store.RepoState, cursor: store.SyncCursor) -> None:
        self.root, self.repo = Path(state.root), repo
        self.baseline = store.RepoBaseline(cursor, repo.id, state)
        self.unsupported: Counter[str] = Counter()
        self.scan = store.RepoScan(repo.id, state, self.baseline, unsupported=self.unsupported)
        self.versions: dict[str, store.FileStat] = {}
        self.settings: dict[str, bytes] = {}
        self.assets: set[str] = set()
        self.specs: dict[str, store.SpecStats | None] = {}
        self.csharp = csharp.Sources(self.root, self.baseline.csharp())
        self.unchanged: list[str] = []
        self.texts: dict[str, str | None] = {}
        self.held = 0
        self.probes: dict[str, bool] = {}

    def read(self, tracked: str | None) -> store.RepoScan:
        for path, file, info in _list_files(self.root, tracked, self.repo.role, self.unsupported):
            self.versions[file] = store.file_stat(info)
            if os.path.splitext(path)[1] in ASSETS:
                self._setting(path, file, info)
            elif (test := _test(path, self.repo.role)) and _withheld(path):
                self.scan.withheld_tests += 1
            else:
                self._file(path, file, info, test)
        self.scan.csharp, changed = self.csharp.finish()
        for path, symbols in changed.items():
            self._change(path, symbols)
        self._tests()
        self._modules()
        return self.scan

    def _change(
        self, path: str, symbols: list[Symbol], seeds: store.Seeds | None = None, module: str | None = None
    ) -> None:
        digest, lang = self.scan.files[path], os.path.splitext(path)[1][1:]
        entry = store.FileExtract(self.repo.id, path, digest, lang, symbols, seeds or [], module)
        self.scan.changes.append(entry)

    def _setting(self, path: str, file: str, info: os.stat_result) -> None:
        if not ts.config_file(path, frames=True):
            self.assets.add(path)
            self.scan.configs.append((path, "asset"))
            return
        data = _config(file, info)
        self.scan.configs.append((path, blake3(data).hexdigest()))
        self.settings[path] = data if len(data) <= 262144 else b""

    def _file(self, path: str, file: str, info: os.stat_result, test: bool) -> None:
        saved, current = self.baseline.check(path, info, test=test)
        digest, data = saved, b""
        if not current:
            with open(file, "rb") as stream:
                data = stream.read()
            digest = blake3(data).hexdigest()
        same = digest == saved
        self.scan.files[path] = digest
        if test:
            self.specs[path] = self.baseline.tests[path] if same else None
        elif path.endswith(".cs"):
            self.csharp.add(path, digest, None if same else data)
        elif path.endswith(_TS_SUFFIXES):
            if same:
                self.unchanged.append(path)
            else:
                self.held += len(data)
                fits = self.held <= _MAX_HELD_TEXT_BYTES
                self.texts[path] = data.decode("utf-8-sig", errors="replace") if fits else None
        elif not same:
            symbols, _, _ = parse_file(path, self.repo.role, data.decode("utf-8-sig", errors="replace"))
            self._change(path, symbols)

    def _tests(self) -> None:
        digests = {p: d for p, d in self.scan.files.items() if p.endswith(_TS_SUFFIXES)}
        for path, stats, seeds, problem, broken in pwtest.analyze(
            self.specs, digests, self.settings, self.root
        ):
            self.scan.limitations[path] = problem, broken
            self.scan.test_files[path] = stats
            if seeds is not None:
                self._change(path, [], seeds)

    def _present(self, candidate: str) -> bool:
        path = Path(candidate)
        if path.suffix not in _TS_SUFFIXES or SKIP.intersection(path.parts):
            return False
        if candidate not in self.probes:
            self.probes[candidate] = _present(self.root / path)
        return self.probes[candidate]

    def _text(self, path: str) -> str:
        if (text := self.texts.get(path)) is not None:
            return text
        data = _files.read_again(self.root / path, self.scan.files[path])
        return data.decode("utf-8-sig", errors="replace")

    def _same_environment(self) -> bool:
        """Record the inputs that decide how imports resolve, and compare them with the saved ones."""
        inputs = db.fingerprint(self.scan.configs), len(self.texts) + len(self.unchanged)
        self.scan.ts_env = *inputs, self.probes
        if not (saved := self.baseline.ts_env) or saved[:2] != inputs:
            return False
        self.probes.update((path, _present(self.root / path)) for path in saved[2])
        return self.probes == saved[2]

    def _modules(self) -> None:
        same_env = self._same_environment()
        if same_env and not self.texts:
            return
        cached = self.baseline.modules(ts.Module)
        missing = [path for path in self.unchanged if path not in cached]
        self.texts.update(dict.fromkeys(missing))
        extracted = ts.analyze_repo(
            self.texts,
            [path for path in self.unchanged if path in cached],
            self.settings,
            self.assets,
            cached,
            self._text,
            self._present,
            same_env=same_env and not missing,
        )
        for path in extracted.reused & extracted.updated:
            self.scan.module_updates[path] = msgspec.json.encode(extracted.interfaces[path]).decode()
        self.scan.limitations.update(extracted.limitations)
        for path, symbols in extracted.symbols.items():
            module = msgspec.json.encode(extracted.interfaces[path]).decode()
            self._change(path, symbols, module=module)


def _read_source(
    repo: Repo, state: store.RepoState, tracked: str | None, cursor: store.SyncCursor
) -> tuple[store.RepoScan, dict[str, store.FileStat]]:
    """Keep only the scan, so no source text or parsed file outlives its source."""
    source = _Source(repo, state, cursor)
    return source.read(tracked), source.versions


def _list_repo(
    repo: Repo, root: Path, prior: store.RepoState | None, git_fn: GitRunner
) -> tuple[store.RepoState, str | None]:
    """Reserve a null head for non-Git roots. A listed tree without a commit uses an empty head."""
    was_git = prior is not None and prior.root == str(root) and prior.head_sha is not None
    head = git_fn(root, "rev-parse", "HEAD")
    tracked = _git.inputs(root, git_fn, known_git=was_git or head is not None)
    if tracked is not None and head is None:
        head = ""
    return store.RepoState(str(root), repo.role, head), tracked


def _history(scans: Sequence[store.RepoScan], git_fn: GitRunner) -> store.GitHistory:
    churn: Counter[tuple[str, str]] = Counter()
    states = {s.repo: "unavailable" for s in scans}
    online = [s for s in scans if not s.state.offline]
    logs = _parallel_map(online, lambda scan: git_fn(Path(scan.state.root), *_HISTORY))
    for scan, log in zip(online, logs, strict=True):
        if log is not None:
            paths = [p for p in log.split("\0") if p]
            states[scan.repo] = "available" if paths else "empty"
            churn.update((scan.repo, p) for p in paths if p in scan.files)
    return store.GitHistory(churn, states)


def _inputs_changed(
    scans: Sequence[store.RepoScan], versions: dict[str, store.FileStat], git_fn: GitRunner
) -> bool:
    """Compare the files with what the scan read, after the slow parse and history pass."""

    def stats(scan: store.RepoScan) -> dict[str, store.FileStat]:
        root = Path(scan.state.root)
        tracked = _git.inputs(root, git_fn, known_git=scan.state.head_sha is not None)
        return {file: store.file_stat(info) for _, file, info in _scan(root, tracked)}

    current: dict[str, store.FileStat] = {}
    for part in _parallel_map([s for s in scans if not s.state.offline], stats):
        current.update(part)
    return current != versions or any(
        _present(Path(s.state.root) / path) != found
        for s in scans
        if s.ts_env
        for path, found in s.ts_env[2].items()
    )


def sync_repos(
    conn: sqlite3.Connection,
    repos: tuple[Repo, ...],
    full: bool = False,
    knowledge: tuple[KnowledgeInput, ...] = (),
    *,
    run_git: GitRunner | None = None,
    env: store.WorkspaceEnv = store.DEFAULT_ENV,
) -> SyncResult:
    git_fn = run_git or git
    cursor = store.open_sync(conn, full=full, extraction_revision=EXTRACTION_REVISION, env=env)
    previous = cursor.previous_repos
    roots = _git.roots(repos)
    scans = [
        store.RepoScan(repo.id, store.RepoState.missing(root, repo.role, previous.get(repo.id)))
        for repo, (root, identity) in roots.items()
        if not identity
    ]
    online = [(repo, root) for repo, (root, identity) in roots.items() if identity]
    listings = _parallel_map(online, lambda item: _list_repo(*item, previous.get(item[0].id), git_fn))
    versions: dict[str, store.FileStat] = {}
    for (repo, _), (state, tracked) in zip(online, listings, strict=True):
        scan, seen = _read_source(repo, state, tracked, cursor)
        scans.append(scan)
        versions.update(seen)
    plan = store.prepare_sync(cursor, repos, scans, knowledge=knowledge)
    history = _history(scans, git_fn) if plan.needs_history else None
    if (plan.refresh and _inputs_changed(scans, versions, git_fn)) or roots != _git.roots(repos):
        raise MapChanged("Map inputs changed")
    return store.commit_sync(plan, history)
