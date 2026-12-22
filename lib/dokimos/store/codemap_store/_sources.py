"""Keep offline source identities in the map without a verification timestamp."""

import sqlite3
from collections import Counter
from pathlib import Path

import msgspec

from dokimos.core.config import WorkspaceConfig
from dokimos.core.models import Symbol
from dokimos.core.sanitize import shown
from dokimos.store import codemap_store as store
from dokimos.store import db

NOTED_REASONS = frozenset({"asset import", "target excluded"})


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


def warning_counts(conn: sqlite3.Connection) -> tuple[int, int]:
    (unresolved,) = conn.execute(
        """SELECT count(*) FROM code_nodes WHERE kind='unresolved'
           AND CASE WHEN json_valid(attrs) THEN json_extract(attrs,'$.reason') END IS NOT 'asset import'"""
    ).fetchone()
    return unresolved, sum(reason not in NOTED_REASONS for _, _, reason, _ in aliases(conn))


def aliases(conn: sqlite3.Connection, include_targets: bool = False) -> list[tuple[str, str, str, str]]:
    """Return the source, path, reason and target of each failed alias. Unavailable targets are empty."""
    rows = store._read_meta_json(conn, "source:aliases", [], schema=list[tuple[str, str, str]])
    refs: list[str] = []
    if include_targets and (saved := db.meta(conn, "source:alias-targets")):
        digest, refs = msgspec.json.decode(saved, type=tuple[str, list[str]])
        if digest != db.fingerprint(rows) or len(refs) != len(rows):
            refs = []
    return [(*row, refs[i].rpartition(":")[0] if refs else "") for i, row in enumerate(rows)]


def excluded_targets(conn: sqlite3.Connection) -> dict[str, Counter[str]]:
    """Count excluded imports by source and display-safe module, ignoring the imported names."""
    counts: dict[str, Counter[str]] = {}
    for repo, path, reason, target in aliases(conn, include_targets=True):
        if reason == "target excluded":
            ref = target and target.rpartition("#")[0] + "#all"
            label = store._target_label(path, ref).removesuffix("#all")
            counts.setdefault(repo, Counter())[label] += 1
    return counts


def limitations(conn: sqlite3.Connection) -> dict[tuple[str, str], int]:
    rows = store._read_meta_json(conn, "source:limitations", [], schema=list[tuple[str, str, str]])
    return Counter((r, k) for r, _, k in rows)


def csharp_index(conn: sqlite3.Connection, repo: str) -> "store.CSharpIndex":
    result: store.CSharpIndex = store._read_meta_json(
        conn, "source:csharp:" + repo, {}, schema=store.CSharpIndex
    )
    return result


def save_inputs(conn: sqlite3.Connection, batch: "store.SyncBatch", stale: list[tuple[str]]) -> None:
    store._write_meta_json(conn, "source:ts-cache", batch.ts_cache)
    conn.executemany("DELETE FROM meta WHERE key=?", (("source:stat:" + r,) for (r,) in stale))
    conn.executemany("DELETE FROM meta WHERE key=?", (("source:csharp:" + r,) for (r,) in stale))
    for repo, declarations in batch.csharp.items():
        store._write_meta_json(conn, "source:csharp:" + repo, declarations)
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
        if any(effect.has_unknown for s in file.symbols for effect in s.effects):
            files.add((file.repo, file.path, "dynamic expressions not summarized"))
        issues = {k for s in file.symbols for k in s.issues if k not in labels}
        files.update((file.repo, file.path, k[7:]) for k in issues if k.startswith("limit: "))
        if any(not k.startswith("limit: ") for k in issues):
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


def symbol_settings(item: Symbol) -> list[tuple[str, str]]:
    return [(key, e.action) for e in item.effects if (key := e.setting_key)]


def symbol_guards(item: Symbol) -> list[tuple[int, str]]:
    if item.kind == "guard_site":
        return [(-1, item.name)]
    return [(slot, key) for slot, e in enumerate(item.effects) for key in e.guards]
