"""Read inspection counts without returning any Source Map content."""

import os
import sqlite3
from pathlib import Path

import msgspec

from dokimos.core.files import regular_file, safe_file
from dokimos.store import db
from dokimos.store.codemap_store import REASONS, saved_ms


class DatabaseAudit(msgspec.Struct, frozen=True):
    status: str
    counts: dict[str, int] = {}
    warnings: dict[str, dict[str, int]] = {}
    schema_placeholders: dict[str, str] = msgspec.field(
        default_factory=lambda: {
            "nav_macros": "unbuilt",
            "pages.last_tested_ms": "unbuilt",
            "row_list_locators": "excluded_by_design",
        }
    )


_COUNTS = """
SELECT
    (SELECT count(*) FROM indexed_files) AS indexed_files,
    (SELECT count(DISTINCT page_id) FROM page_nodes) AS declared_pages,
    (SELECT count(*) FROM pages) AS stored_pages,
    (SELECT count(*) FROM route_samples WHERE source='browser') AS browser_samples,
    (SELECT count(*) FROM route_samples WHERE source='playwright') AS playwright_samples,
    (SELECT count(*) FROM pages WHERE frame_chain<>'') AS learned_frames,
    (SELECT count(*) FROM meta WHERE key GLOB 'source:locator:*') AS source_seeded_locators,
    (SELECT count(*) FROM locator_cache WHERE (typeof(hit_count)='integer' AND hit_count>0)
         OR (typeof(heal_count)='integer' AND heal_count>0)) AS browser_verified_locators,
    (SELECT count(*) FROM locator_cache WHERE typeof(hit_count)='integer' AND hit_count>0) AS reused_locators,
    (SELECT count(*) FROM locator_cache WHERE typeof(hit_count)='integer' AND hit_count=0) AS unused_locators,
    (SELECT coalesce(sum(heal_count),0) FROM locator_cache
        WHERE typeof(heal_count)='integer' AND heal_count>=0) AS heal_count,
    (SELECT count(*) FROM locator_cache
        WHERE typeof(a11y_regressed)='integer' AND a11y_regressed>0) AS a11y_regressed,
    (SELECT coalesce(sum(CASE WHEN json_valid(value) THEN
        CASE WHEN typeof(json_extract(value,'$[0]'))='integer'
             THEN max(json_extract(value,'$[0]'),0) ELSE 0 END
        ELSE 0 END),0) FROM meta WHERE key GLOB 'spec_tests:*') AS existing_tests,
    (SELECT count(*) FROM findings WHERE status='OPEN') AS open_findings,
    (SELECT count(*) FROM findings WHERE status='VERIFIED FIXED') AS verified_fixed_findings,
    (SELECT count(*) FROM findings WHERE status='REOPENED') AS reopened_findings,
    EXISTS(SELECT 1 FROM meta WHERE key='knowledge:generation' AND value<>'') AS generation_present
"""
_WARNING_SQL = {
    "unresolved": """SELECT CASE WHEN json_valid(attrs) THEN json_extract(attrs,'$.reason') END, count(*)
                     FROM code_nodes WHERE kind='unresolved' GROUP BY 1""",
    "alias": """SELECT CASE WHEN a.type='array' THEN json_extract(a.value,'$[2]') END, count(*)
                FROM meta, json_each(CASE WHEN json_valid(meta.value) THEN meta.value ELSE '[]' END) a
                WHERE meta.key='source:aliases' GROUP BY 1""",
}


def _warnings(conn: sqlite3.Connection) -> dict[str, dict[str, int]]:
    found: dict[str, dict[str, int]] = {}
    for kind, sql in _WARNING_SQL.items():
        counts = {"other": 0}
        for reason, count in conn.execute(sql):
            key = reason if isinstance(reason, str) and reason in REASONS else "other"
            counts[key] = counts.get(key, 0) + count
        found[kind] = counts
    return found


def read_database(path: Path) -> DatabaseAudit:
    try:
        with regular_file(path) as fd:
            if not safe_file(os.fstat(fd), private=False):
                return DatabaseAudit("denied")
        with db.snapshot(path, seconds=0.5) as conn:
            counts = dict(conn.execute(_COUNTS).fetchone())
            counts["last_synced_ms"] = saved_ms(conn) or 0
            return DatabaseAudit("readable", counts, _warnings(conn))
    except FileNotFoundError:
        return DatabaseAudit("missing")
    except PermissionError:
        return DatabaseAudit("denied")
    except sqlite3.Error as exc:
        return DatabaseAudit("busy" if db.busy(exc) else "unreadable")
    except (OSError, ValueError):
        return DatabaseAudit("unsafe")
