"""Local navigation memory. The caller groups related writes with db.write()."""

import sqlite3
from urllib.parse import urlsplit

import msgspec

from dokimos.core.models import Locator
from dokimos.store.db import now_ms


def ensure_page(conn: sqlite3.Connection, route_pattern: str) -> int:
    conn.execute("INSERT INTO pages(route_pattern) VALUES (?) ON CONFLICT DO NOTHING", (route_pattern,))
    row = conn.execute("SELECT page_id FROM pages WHERE route_pattern = ?", (route_pattern,)).fetchone()
    return int(row[0])


def learn_route_sample(conn: sqlite3.Connection, route: str, sample: str, source: str) -> None:
    conn.execute(
        """INSERT INTO route_samples(route_pattern, sample_path, source, updated_ms) VALUES (?, ?, ?, ?)
           ON CONFLICT(route_pattern, sample_path) DO UPDATE SET
             source = excluded.source, updated_ms = excluded.updated_ms""",
        (route, urlsplit(sample).path or "/", source, now_ms()),
    )
    if source == "browser":
        conn.execute(
            """DELETE FROM route_samples WHERE route_pattern = ? AND source = 'browser'
               AND sample_path NOT IN (
                   SELECT sample_path FROM route_samples
                   WHERE route_pattern = ? AND source = 'browser'
                   ORDER BY updated_ms DESC, sample_path LIMIT 2
               )""",
            (route, route),
        )


def upsert_locator(conn: sqlite3.Connection, locator: Locator) -> None:
    conn.execute(
        """INSERT INTO locator_cache
           (page_id, intent, frame_chain, test_id, aria_role, aria_name, stable_selector, updated_ms)
           VALUES (:page_id, :intent, :frame_chain, :test_id, :aria_role, :aria_name, :stable_selector, :ts)
           ON CONFLICT(page_id, intent) DO UPDATE SET
             frame_chain = excluded.frame_chain, test_id = excluded.test_id,
             aria_role = excluded.aria_role, aria_name = excluded.aria_name,
             stable_selector = excluded.stable_selector, updated_ms = excluded.updated_ms""",
        {**msgspec.structs.asdict(locator), "ts": now_ms()},
    )


_LOCATORS = """SELECT page_id, intent, frame_chain, test_id, aria_role, aria_name, stable_selector
               FROM locator_cache WHERE page_id = ?"""


def get_locator(conn: sqlite3.Connection, page_id: int, intent: str) -> Locator | None:
    row = conn.execute(_LOCATORS + " AND intent = ?", (page_id, intent)).fetchone()
    return Locator(**dict(row)) if row else None


def list_locators(conn: sqlite3.Connection, page_id: int) -> list[Locator]:
    rows = conn.execute(_LOCATORS + " ORDER BY hit_count DESC, intent", (page_id,))
    return [Locator(**dict(row)) for row in rows]


def record_hit(conn: sqlite3.Connection, page_id: int, intent: str) -> bool:
    hit = conn.execute(
        "UPDATE locator_cache SET hit_count = hit_count + 1 WHERE page_id = ? AND intent = ?",
        (page_id, intent),
    )
    return hit.rowcount == 1


def record_heal(conn: sqlite3.Connection, locator: Locator, *, a11y_regressed: bool = False) -> None:
    upsert_locator(conn, locator)
    conn.execute(
        """UPDATE locator_cache SET heal_count = heal_count + 1, a11y_regressed = max(a11y_regressed, ?)
           WHERE page_id = ? AND intent = ?""",
        (a11y_regressed, locator.page_id, locator.intent),
    )


def list_route_samples(conn: sqlite3.Connection, route: str, limit: int = 2) -> list[str]:
    sql = """SELECT sample_path FROM route_samples WHERE route_pattern=?
             ORDER BY updated_ms DESC,sample_path LIMIT ?"""
    return [r[0] for r in conn.execute(sql, (route, limit))]


def list_locator_intents(conn: sqlite3.Connection, route: str, limit: int = 8) -> tuple[list[str], bool]:
    row = conn.execute("SELECT page_id FROM pages WHERE route_pattern=?", (route,)).fetchone()
    if not row:
        return [], False
    sql = "SELECT intent FROM locator_cache WHERE page_id=? ORDER BY intent LIMIT ?"
    names = [r[0] for r in conn.execute(sql, (row[0], limit + 1))]
    return names[:limit], len(names) > limit
