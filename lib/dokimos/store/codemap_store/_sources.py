"""Keep offline source identities in the map without a verification timestamp."""

import sqlite3
from collections import Counter
from pathlib import Path

import msgspec

from dokimos.core.config import WorkspaceConfig
from dokimos.core.models import Symbol
from dokimos.core.sanitize import shown
from dokimos.store import db
from dokimos.store.codemap_store import _base

NOTED_REASONS = frozenset({"asset import", "target excluded"})


def warning_counts(conn: sqlite3.Connection) -> tuple[int, int]:
    (unresolved,) = conn.execute(
        """SELECT count(*) FROM code_nodes WHERE kind='unresolved'
           AND CASE WHEN json_valid(attrs) THEN json_extract(attrs,'$.reason') END IS NOT 'asset import'"""
    ).fetchone()
    return unresolved, sum(reason not in NOTED_REASONS for _, _, reason, _ in aliases(conn))


def aliases(conn: sqlite3.Connection, include_targets: bool = False) -> list[tuple[str, str, str, str]]:
    """Return the source, path, reason and target of each failed alias. Unavailable targets are empty."""
    rows = _base.read_meta_json(conn, "source:aliases", [], schema=list[tuple[str, str, str]])
    refs: list[str] = []
    if include_targets and (saved := db.meta(conn, "source:alias-targets")):
        digest, refs = msgspec.json.decode(saved, type=tuple[str, list[str]])
        if digest != db.fingerprint(rows) or len(refs) != len(rows):
            refs = []
    return [(*row, refs[i].rpartition(":")[0] if refs else "") for i, row in enumerate(rows)]


def excluded_alias_followup(conn: sqlite3.Connection, cfg: WorkspaceConfig) -> str:
    """Point to configured sources with excluded alias targets without exposing paths."""
    sql = """WITH excluded AS (
                 SELECT json_extract(a.value,'$[0]') AS repo
                 FROM meta, json_each(CASE WHEN json_valid(meta.value) THEN meta.value ELSE '[]' END) a
                 WHERE meta.key='source:aliases'
                   AND CASE WHEN a.type='array' THEN json_extract(a.value,'$[2]') END='target excluded'
             )
             SELECT min(s.key)+1, count(*) FROM json_each(?) s
             WHERE s.value IN (SELECT repo FROM excluded)"""
    first, count = conn.execute(
        sql, (msgspec.json.encode([repo.id for repo in cfg.repos]).decode(),)
    ).fetchone()
    if not count:
        return ""
    extra = f" ({count - 1} other sources affected)" if count > 1 else ""
    return (
        f"Note: Alias targets excluded in Source {first}{extra}. "
        f'Check map unresolved --source {first} --files --reason "target excluded".'
    )


def excluded_targets(conn: sqlite3.Connection) -> dict[str, Counter[str]]:
    """Count excluded imports by source and display-safe module, ignoring the imported names."""
    counts: dict[str, Counter[str]] = {}
    for repo, path, reason, target in aliases(conn, include_targets=True):
        if reason == "target excluded":
            ref = target and target.rpartition("#")[0] + "#all"
            label = _base.target_label(path, ref).removesuffix("#all")
            counts.setdefault(repo, Counter())[label] += 1
    return counts


def limitations(conn: sqlite3.Connection) -> dict[tuple[str, str], int]:
    rows = _base.read_meta_json(conn, "source:limitations", [], schema=list[tuple[str, str, str]])
    return Counter((r, k) for r, _, k in rows)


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
