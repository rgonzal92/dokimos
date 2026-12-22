"""Values passed between source extraction and the Source Map store during one sync."""

from collections import Counter
from collections.abc import Mapping
from pathlib import Path

import msgspec

from dokimos.core.config import KnowledgeInput, Repo
from dokimos.core.models import Locator, Symbol
from dokimos.store.codemap_store import _evidence

type Seeds = list[tuple[str, Locator | str | tuple[str, int]]]

type CSharpIndex = dict[str, list[tuple[str, str, bool]]]
type SpecStats = tuple[int, dict[str, str], Mapping[str, Counter[str]]]
type TsCache = dict[str, tuple[str, int, dict[str, bool]]]
type FileStat = tuple[int, int, int, int]
type RepoStatCache = tuple[int, dict[str, FileStat]]


class RepoState(msgspec.Struct, frozen=True):
    root: str
    role: str
    head_sha: str | None
    offline: bool = False

    @classmethod
    def missing(cls, root: Path, role: str, prior: "RepoState | None") -> "RepoState":
        head = prior.head_sha if prior and prior.root == str(root) else None
        return cls(str(root), role, head, offline=True)

    def row(self, key: str, saved: int) -> tuple[str, str, str, str | None, int | None]:
        return key, self.root, self.role, self.head_sha, None if self.offline else saved


class FileExtract(msgspec.Struct, frozen=True):
    repo: str
    path: str
    digest: str
    lang: str
    symbols: list[Symbol]
    seeds: Seeds = []
    module_json: str | None = None

    def stored_json(self) -> str | None:
        if self.module_json is not None:
            return self.module_json
        return msgspec.json.encode(self.seeds).decode() if self.seeds else None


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
    test_files: dict[str, dict[str, SpecStats]] = {}
    csharp: dict[str, CSharpIndex] = {}
    reused: int = 0
    delta_alias_clean: bool = True
    limitations: dict[tuple[str, str], tuple[str, bool]] = {}


class SyncCursor(msgspec.Struct, frozen=True):
    generation: str
    upgrade: bool
    old_files: dict[tuple[str, str], str]
    previous_repos: dict[str, RepoState]
    test_files: dict[str, dict[str, SpecStats]]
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
    publication: _evidence.Publication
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
    withheld_tests: int = 0
    publication: _evidence.Publication | None = None
    unsupported: dict[tuple[str, str], int] = {}
    test_gaps: dict[str, dict[str, Counter[str]]] = {}


class GitHistory(msgspec.Struct, frozen=True):
    """Recent file changes by source file, and whether each source's log was readable."""

    churn: Mapping[tuple[str, str], int]
    states: dict[str, str]
