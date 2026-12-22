"""What the last sync saved, read once and compared with one new scan."""

import os
import sqlite3
from collections import defaultdict
from collections.abc import Iterator, Mapping

import msgspec

from dokimos.core.config import KnowledgeInput, Repo
from dokimos.store import db
from dokimos.store.codemap_store import _base, _evidence
from dokimos.store.codemap_store._batch import (
    CSharpIndex,
    FileExtract,
    FileStat,
    RepoState,
    SpecStats,
    TsEnv,
    file_stat,
)
from dokimos.store.codemap_store._evidence import DEFAULT_ENV, WorkspaceEnv
from dokimos.store.codemap_store._queries import history_status

type _SavedStats = tuple[int, dict[str, FileStat]]

_RACY_WINDOW_NS = 2_000_000_000


def legacy_modules(conn: sqlite3.Connection) -> dict[str, dict[str, msgspec.Raw]]:
    """Read the modules an earlier build saved as one value, by source and path."""
    schema = dict[str, dict[str, msgspec.Raw]]
    saved: dict[str, dict[str, msgspec.Raw]] = _base.read_meta_json(
        conn, "source:interfaces", {}, schema=schema
    )
    return saved


class ModuleCache[T](Mapping[str, T]):
    """One source's saved modules, each decoded on first use."""

    def __init__(self, cursor: "SyncCursor", repo: str, schema: type[T]) -> None:
        self._conn, self._repo = cursor.conn, repo
        self._decoder = msgspec.json.Decoder(schema)
        self._cache: dict[str, T] = {}
        self._paths = cursor.module_paths.get(repo, set())
        if not self._paths and cursor.legacy_interfaces:
            for path, raw in legacy_modules(cursor.conn).get(repo, {}).items():
                self._cache[path] = self._decoder.decode(raw)
            self._paths = set(self._cache)

    def _load(self, where: str, *params: str) -> None:
        sql = "SELECT rel_path,module_json FROM indexed_files WHERE repo_id=? AND module_json LIKE '{%'"
        for path, raw in self._conn.execute(sql + where, (self._repo, *params)):
            if path not in self._cache:
                self._cache[path] = self._decoder.decode(raw)

    def preload(self) -> None:
        if len(self._cache) < len(self._paths):
            self._load("")

    def __getitem__(self, key: str) -> T:
        if key not in self._cache and key in self._paths:
            self._load(" AND rel_path=?", key)
        return self._cache[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._paths)

    def __len__(self) -> int:
        return len(self._paths)

    def __contains__(self, key: object) -> bool:
        return key in self._paths


class RepoBaseline:
    """Decide what one source can reuse from the last sync, and record the file stats of this one."""

    def __init__(self, cursor: "SyncCursor", repo: str, state: RepoState) -> None:
        prior = cursor.previous_repos.get(repo)
        self._cursor, self._repo = cursor, repo
        self._reuse = (
            not cursor.full and prior is not None and (prior.root, prior.role) == (state.root, state.role)
        )
        self.tests = cursor.test_files.get(repo, {}) if self._reuse else {}
        self.ts_env = cursor.ts_cache.get(repo) if self._reuse else None
        self._started = cursor.env.now_ns()
        started, self._saved = cursor.file_stats.get(repo, (0, {})) if self._reuse else (0, {})
        self._cutoff = started - _RACY_WINDOW_NS if started <= self._started else 0
        self._current: dict[str, FileStat] = {}

    def check(self, path: str, info: os.stat_result, *, test: bool) -> tuple[str, bool]:
        """Return the reusable saved digest, if any, and whether file stats alone prove it still holds."""
        current = self._current[path] = file_stat(info)
        if not self._reuse or (path not in self.tests if test else self._cursor.upgrade):
            return "", False
        digest = self._cursor.old_files.get((self._repo, path), "")
        # A file changed close to the last scan can keep its stats, so read it again.
        settled = current == self._saved.get(path) and max(current[2:]) <= self._cutoff
        return digest, bool(digest) and settled

    def modules[T](self, schema: type[T]) -> ModuleCache[T]:
        return ModuleCache(self._cursor, self._repo, schema)

    def csharp(self) -> CSharpIndex:
        key = "source:csharp:" + self._repo
        saved: CSharpIndex = _base.read_meta_json(self._cursor.conn, key, {}, schema=CSharpIndex)
        return saved

    def stats(self) -> _SavedStats:
        return self._started, self._current


class RepoScan(msgspec.Struct):
    """One source's extracted facts. An offline source has only its state."""

    repo: str
    state: RepoState
    baseline: RepoBaseline | None = None
    files: dict[str, str] = {}
    configs: list[tuple[str, str]] = []
    changes: list[FileExtract] = []
    module_updates: dict[str, str] = {}
    ts_env: TsEnv | None = None
    test_files: dict[str, SpecStats] = {}
    csharp: CSharpIndex = {}
    limitations: dict[str, tuple[str, bool]] = {}
    withheld_tests: int = 0
    unsupported: dict[str, int] = {}


class SyncCursor(msgspec.Struct, frozen=True):
    conn: sqlite3.Connection
    env: WorkspaceEnv
    full: bool
    generation: str
    upgrade: bool
    old_files: dict[tuple[str, str], str]
    previous_repos: dict[str, RepoState]
    test_files: dict[str, dict[str, SpecStats]]
    test_revision_ok: bool
    extraction_revision: int
    seeded_controls: int
    ts_cache: dict[str, TsEnv]
    file_stats: dict[str, _SavedStats]
    legacy_interfaces: bool
    configs_fp: str
    has_history: bool
    module_paths: dict[str, set[str]]


class SyncPlan(msgspec.Struct, frozen=True):
    cursor: SyncCursor
    repos: tuple[Repo, ...]
    knowledge: tuple[KnowledgeInput, ...]
    scans: list[RepoScan]
    states: dict[str, RepoState]
    configs_fp: str
    deleted_files: list[tuple[str, str]]
    prepared: _evidence.Prepared
    publication: _evidence.Publication
    refresh: bool
    needs_history: bool

    def changes(self) -> Iterator[FileExtract]:
        return (change for scan in self.scans for change in scan.changes)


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


def _saved_stats(conn: sqlite3.Connection) -> dict[str, _SavedStats]:
    return {
        k.removeprefix("source:stat:"): msgspec.json.decode(v, type=_SavedStats)
        for k, v in conn.execute("SELECT key,value FROM meta WHERE key GLOB 'source:stat:*'")
    }


def open_sync(
    conn: sqlite3.Connection,
    *,
    full: bool = False,
    extraction_revision: int = 0,
    env: WorkspaceEnv = DEFAULT_ENV,
) -> SyncCursor:
    """Read what a sync can reuse. The generation comes first, so the commit notices any later sync."""
    generation = db.meta(conn, _evidence.GENERATION)
    upgrade = db.meta(conn, "knowledge:revision") != str(_evidence.REVISION)
    old_files, module_paths = _saved_files(conn)
    meta = _base.read_meta_json(conn, "test_extraction", {})
    tests_ok = meta.get("revision") == extraction_revision
    reuse = not (upgrade or full)
    return SyncCursor(
        conn=conn,
        env=env,
        full=full,
        generation=generation,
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
        ts_cache=_base.read_meta_json(conn, "source:ts-cache", {}, schema=dict[str, TsEnv]) if reuse else {},
        file_stats={} if full else _saved_stats(conn),
        legacy_interfaces=reuse and bool(db.meta(conn, "source:interfaces")),
        configs_fp=db.meta(conn, "source:configs-fp"),
        has_history=history_status(conn).state != "unrecorded" and bool(db.meta(conn, "source:churn")),
        module_paths=module_paths,
    )
