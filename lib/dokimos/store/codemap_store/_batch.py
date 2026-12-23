"""Values passed between source extraction and the Source Map store during one sync."""

import os
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from typing import NamedTuple

import msgspec

from dokimos.core.models import Locator, Symbol
from dokimos.store.codemap_store import _evidence


class SpecTest(NamedTuple):
    """One test's visit to a route. Its first visit also holds summaries of the test's assertions."""

    title: str
    line: int
    checks: tuple[str, ...] = ()
    more: int = 0


LINK_LABEL = "link:"
type Seeds = list[tuple[str, Locator | str | SpecTest]]

type CSharpIndex = dict[str, list[tuple[str, str, bool]]]
type SpecStats = tuple[int, dict[str, str], Mapping[str, Counter[str]]]
type TsEnv = tuple[str, int, dict[str, bool]]
type FileStat = tuple[int, int, int, int]


def file_stat(info: os.stat_result) -> FileStat:
    return info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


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
