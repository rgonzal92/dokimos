"""Keep offline source identities in the map without a verification timestamp."""

import sqlite3
from pathlib import Path

import msgspec

from dokimos.core.config import WorkspaceConfig
from dokimos.core.sanitize import shown
from dokimos.store import codemap_store as store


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


def limitations(conn: sqlite3.Connection) -> dict[tuple[str, str], int]:
    from collections import Counter

    rows = store._read_meta_json(conn, "source:limitations", [], schema=list[tuple[str, str, str]])
    return Counter((r, k) for r, _, k in rows)


def save_inputs(conn: sqlite3.Connection, batch: "store.SyncBatch", stale: list[tuple[str]]) -> None:
    store._write_meta_json(conn, "source:ts-cache", batch.ts_cache)
    conn.executemany("DELETE FROM meta WHERE key=?", (("source:stat:" + r,) for (r,) in stale))
    for repo_id, stat_cache in batch.file_stats.items():
        store._write_meta_json(conn, "source:stat:" + repo_id, stat_cache)
    previous = store._read_meta_json(conn, "source:limitations", [], schema=list[tuple[str, str, str]])
    deleted = set(batch.deleted_files)
    labels = {
        "ambiguous project": "overlapping project configurations",
        "unsupported project config": "unsupported project configuration",
    }
    files = {
        (r, p, k)
        for r, p, k in previous
        if (r, p) not in deleted and not ((r, p) in batch.limitations and k in labels.values())
    }
    files.update((r, p, labels[k]) for (r, p), (k, _) in batch.limitations.items() if k in labels)
    files.update((r, p, "parse errors") for (r, p), (_, broken) in batch.limitations.items() if broken)
    for file in batch.changes:
        if any(
            set(s.issues) - labels.keys() or any(effect.has_unknown for effect in s.effects)
            for s in file.symbols
        ):
            files.add((file.repo, file.path, "unsupported analysis"))
    store._write_meta_json(conn, "source:limitations", sorted(files))


def source_gaps(conn: sqlite3.Connection, cfg: WorkspaceConfig) -> dict[int, str]:
    offline = {r for (r,) in conn.execute("SELECT repo_id FROM repos WHERE last_synced_ms IS NULL")}
    historical = {}
    gaps = {}
    for i, repo in enumerate(cfg.repos, 1):
        label = f"Source {i} ({shown(repo.id)}) offline"
        if repo.id in offline:
            gaps[i] = label + " at sync. Refresh when available."
        elif not Path(repo.root).expanduser().is_dir():
            historical[i] = "Historical only. " + label + "."
    return historical | gaps


def source_notice(conn: sqlite3.Connection, cfg: WorkspaceConfig) -> str:
    gaps = source_gaps(conn, cfg)
    if not gaps:
        return ""
    first = next(iter(gaps.values()))
    extra = f" (+{len(gaps) - 1} more)" if len(gaps) > 1 else ""
    return f"Gap: {first}{extra}"
