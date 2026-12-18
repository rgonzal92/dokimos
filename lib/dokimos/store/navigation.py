"""Local navigation memory. The caller groups related writes with db.write()."""

import sqlite3
from urllib.parse import urlsplit

import msgspec

from dokimos.core.endpoints import declared_page_route, normalize_route
from dokimos.core.models import Locator
from dokimos.store.db import meta, now_ms, put


def mapped_route(conn: sqlite3.Connection, url: str) -> str | None:
    """Prefer a literal declaration. Decline ambiguous or incomplete pattern matches."""
    path = declared_page_route(urlsplit(url).path)
    roots = "SELECT DISTINCT route_pattern FROM pages JOIN page_nodes USING(page_id)"
    if conn.execute(roots + " WHERE route_pattern=?", (path,)).fetchone():
        return path
    parts = path.split("/")
    match = None
    for i, (pattern,) in enumerate(conn.execute(roots + " WHERE instr(route_pattern,'/:id') LIMIT 2001")):
        if i == 2000:
            return None
        template = pattern.split("/")
        if len(parts) == len(template) and all(
            a == b or b == ":id" for a, b in zip(parts, template, strict=True)
        ):
            if match:
                return None
            match = pattern
    return match or normalize_route(url)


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


def _adopt(conn: sqlite3.Connection, page_id: int, intent: str) -> None:
    conn.execute("DELETE FROM meta WHERE key=?", (f"source:locator:{page_id}:{intent}",))
    conn.execute(
        """DELETE FROM meta WHERE key=? AND value=(
                  SELECT frame_chain FROM locator_cache WHERE page_id=? AND intent=?)""",
        (f"source:frame:{page_id}", page_id, intent),
    )
    if legacy := meta(conn, "spec_seeds"):
        seeds = msgspec.json.decode(legacy, type=list[Locator])
        remaining = [s for s in seeds if (s.page_id, s.intent) != (page_id, intent)]
        put(conn, "spec_seeds", msgspec.json.encode(remaining).decode())


def upsert_locator(conn: sqlite3.Connection, locator: Locator, *, source: bool = False) -> None:
    _save_locator(conn, locator, healed=False, regressed=False)
    if source:
        put(conn, f"source:locator:{locator.page_id}:{locator.intent}", msgspec.json.encode(locator).decode())
    else:
        _adopt(conn, locator.page_id, locator.intent)


def record_heal(conn: sqlite3.Connection, locator: Locator, *, a11y_regressed: bool = False) -> None:
    _save_locator(conn, locator, healed=True, regressed=a11y_regressed)
    _adopt(conn, locator.page_id, locator.intent)


def _save_locator(conn: sqlite3.Connection, locator: Locator, *, healed: bool, regressed: bool) -> None:
    if (old := get_locator(conn, locator.page_id, locator.intent)) and old != locator:
        _, handlers = control_sources(conn, locator.page_id)
        if handlers.pop(locator.intent, None):
            put(conn, f"source:handlers:{locator.page_id}", msgspec.json.encode(handlers).decode())
    conn.execute(
        """INSERT INTO locator_cache
           (page_id, intent, frame_chain, test_id, aria_role, aria_name, stable_selector, updated_ms,
            heal_count, a11y_regressed)
           VALUES (:page_id, :intent, :frame_chain, :test_id, :aria_role, :aria_name, :stable_selector, :ts,
                   :healed, :regressed)
           ON CONFLICT(page_id, intent) DO UPDATE SET
             frame_chain = excluded.frame_chain, test_id = excluded.test_id,
             aria_role = excluded.aria_role, aria_name = excluded.aria_name,
             stable_selector = excluded.stable_selector, updated_ms = excluded.updated_ms,
             heal_count = heal_count + excluded.heal_count,
             a11y_regressed = max(a11y_regressed, excluded.a11y_regressed)""",
        {**msgspec.structs.asdict(locator), "ts": now_ms(), "healed": healed, "regressed": regressed},
    )


_LOCATORS = """SELECT page_id, intent, frame_chain, test_id, aria_role, aria_name, stable_selector
               FROM locator_cache WHERE page_id = ?"""


def get_locator(conn: sqlite3.Connection, page_id: int, intent: str) -> Locator | None:
    row = conn.execute(_LOCATORS + " AND intent = ?", (page_id, intent)).fetchone()
    return Locator(**dict(row)) if row else None


def list_locators(conn: sqlite3.Connection, page_id: int) -> list[Locator]:
    rows = conn.execute(_LOCATORS + " ORDER BY hit_count DESC, intent", (page_id,))
    return [Locator(**dict(row)) for row in rows]


def packet_controls(conn: sqlite3.Connection, page_id: int) -> list[tuple[str, str, bool]]:
    sql = """SELECT intent, frame_chain, a11y_regressed FROM locator_cache
             WHERE page_id=? ORDER BY hit_count DESC, intent"""
    return [(name, frame, bool(regressed)) for name, frame, regressed in conn.execute(sql, (page_id,))]


def record_hit(conn: sqlite3.Connection, page_id: int, intent: str) -> bool:
    hit = conn.execute(
        "UPDATE locator_cache SET hit_count = hit_count + 1 WHERE page_id = ? AND intent = ?",
        (page_id, intent),
    )
    if hit.rowcount:
        _adopt(conn, page_id, intent)
    return hit.rowcount == 1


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


def refresh_pages(conn: sqlite3.Connection) -> None:
    """Finish a map refresh after stale source seeds and samples have been reconciled."""
    conn.execute("CREATE INDEX IF NOT EXISTS samples_by_path ON route_samples(sample_path,route_pattern)")
    conn.execute(
        """DELETE FROM pages WHERE frame_chain=''
           AND NOT EXISTS (SELECT 1 FROM page_nodes WHERE page_id=pages.page_id)
           AND NOT EXISTS (SELECT 1 FROM locator_cache WHERE page_id=pages.page_id)
           AND NOT EXISTS (SELECT 1 FROM route_samples WHERE route_pattern=pages.route_pattern)
           AND page_id NOT IN (SELECT page_id FROM findings WHERE page_id IS NOT NULL)
           AND page_id NOT IN (SELECT target_page_id FROM nav_macros)"""
    )


def existing_tests(conn: sqlite3.Connection, page_id: int) -> list[tuple[str, str]]:
    raw = meta(conn, f"spec_tests:{page_id}")
    return msgspec.json.decode(raw, type=list[tuple[str, str]]) if raw else []


def control_sources(conn: sqlite3.Connection, page_id: int) -> tuple[set[str], dict[str, str]]:
    raw = meta(conn, f"source:handlers:{page_id}")
    sql = "SELECT json_extract(value, '$.intent') FROM meta WHERE key GLOB ?"
    seeds = {row[0] for row in conn.execute(sql, (f"source:locator:{page_id}:*",))}
    return seeds, msgspec.json.decode(raw, type=dict[str, str]) if raw else {}
