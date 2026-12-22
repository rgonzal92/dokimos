"""Local navigation memory. The caller groups related writes with db.write()."""

import re
import sqlite3
from urllib.parse import urljoin, urlsplit

import msgspec

from dokimos.core import SettingsError
from dokimos.core.endpoints import declared_page_route, normalize_route
from dokimos.core.models import Locator
from dokimos.core.report import Visit
from dokimos.core.sanitize import evidence_text, mask, private, shown
from dokimos.store.db import busy, meta, now_ms, put, write

AMBIGUOUS_PAGE = "Page unknown. Multiple route patterns match."


def mapped_route(conn: sqlite3.Connection, url: str) -> str | None:
    """Prefer a literal declaration. Decline ambiguous pattern matches."""
    path = declared_page_route(urlsplit(url).path)
    exact = "SELECT 1 FROM pages JOIN page_nodes USING(page_id) WHERE route_pattern=?"
    if url.startswith("/") and "?" in url and conn.execute(exact, (declared_page_route(url),)).fetchone():
        return declared_page_route(url)
    if conn.execute(exact, (path,)).fetchone():
        return path
    parts = path.split("/")
    patterns = """
        SELECT DISTINCT route_pattern FROM pages JOIN page_nodes USING(page_id)
        WHERE instr(route_pattern,'/:id')
          AND length(route_pattern) - length(replace(route_pattern, '/', '')) = ?"""
    match = None
    for (pattern,) in conn.execute(patterns, (len(parts) - 1,)):
        template = pattern.split("/")
        if all(a == b or b == ":id" for a, b in zip(parts, template, strict=True)):
            if match:
                return None
            match = pattern
    return match or normalize_route(url)


def verify_route(conn: sqlite3.Connection, visit: Visit, base: str) -> int:
    from dokimos.store.codemap_store import saved_ms

    route = visit.live.route
    path = route.replace(":id", str(visit.number))
    sample = route.replace(":id", str(visit.example))
    if (
        not re.fullmatch(r"(?:/[A-Za-z0-9_-]+)*/:id(?:/[A-Za-z0-9_-]+)*", route)
        or not all(0 < n <= 999999999 for n in (visit.number, visit.example))
        or not path.startswith(urlsplit(base).path.rstrip("/") + "/")
        or mapped_route(conn, path) != route
        or mapped_route(conn, sample) != route
        or visit.live.identity
        or visit.live.prepare
        or bool(visit.frame) != bool(visit.live.frame_origin)
        or visit.frame
        and not re.fullmatch(r"#[A-Za-z_][\w-]{0,79}", visit.frame)
    ):
        raise SettingsError("Verify batch.visit route, frame and record against the mapped page.")
    stamp = saved_ms(conn)
    rows = conn.execute(
        """SELECT frame_chain FROM pages JOIN page_nodes USING(page_id)
           JOIN route_samples USING(route_pattern)
           WHERE route_pattern=? AND sample_path=? AND (
              (source='playwright' AND updated_ms=?) OR (source='browser' AND EXISTS (
                 SELECT 1 FROM indexed_files, json_each(module_json) AS seed
                 WHERE module_json LIKE '[%' AND json_extract(seed.value,'$[0]')=sample_path
                   AND json_type(seed.value,'$[1]') IN ('text','array')
              )))""",
        (route, sample, stamp),
    ).fetchall()
    if not stamp or len(rows) != 1 or rows[0][0] != visit.frame or visit.generation not in (0, stamp):
        raise SettingsError("Use a current batch.visit.example on one declared page with a matching frame.")
    return stamp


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


def stored_totals(conn: sqlite3.Connection) -> tuple[int, int]:
    """Count every saved Page, declared or not, and the locators a browser run has used or repaired."""
    row = conn.execute(
        """SELECT (SELECT count(*) FROM pages),
                  (SELECT count(*) FROM locator_cache WHERE hit_count>0 OR heal_count>0)"""
    ).fetchone()
    return row[0], row[1]


def page_frame(conn: sqlite3.Connection, page_id: int) -> str:
    row = conn.execute("SELECT frame_chain FROM pages WHERE page_id=?", (page_id,)).fetchone()
    return row[0] if row else ""


def learn_frame(conn: sqlite3.Connection, page_id: int, chain: str) -> None:
    conn.execute("UPDATE pages SET frame_chain=? WHERE page_id=? AND frame_chain=''", (chain, page_id))
    conn.execute("DELETE FROM meta WHERE key=? AND value=?", (f"source:frame:{page_id}", chain))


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


def is_source(conn: sqlite3.Connection, locator: Locator) -> bool:
    return bool(meta(conn, f"source:locator:{locator.page_id}:{locator.intent}"))


def can_repair(conn: sqlite3.Connection, locator: Locator) -> bool:
    query = "SELECT 1 FROM locator_cache WHERE page_id=? AND intent=? AND NOT a11y_regressed"
    return bool(conn.execute(query, (locator.page_id, locator.intent)).fetchone())


def mark_regressed(conn: sqlite3.Connection, locator: Locator) -> None:
    with write(conn, busy_ms=100):
        if get_locator(conn, locator.page_id, locator.intent) == locator:
            conn.execute(
                "UPDATE locator_cache SET a11y_regressed=1 WHERE page_id=? AND intent=?",
                (locator.page_id, locator.intent),
            )


def upsert_locator(conn: sqlite3.Connection, locator: Locator, *, source: bool = False) -> None:
    _save_locator(conn, locator, healed=False, regressed=False)
    if source:
        put(conn, f"source:locator:{locator.page_id}:{locator.intent}", msgspec.json.encode(locator).decode())
    else:
        _adopt(conn, locator.page_id, locator.intent)


def record_heal(conn: sqlite3.Connection, locator: Locator, *, a11y_regressed: bool = False) -> None:
    _save_locator(conn, locator, healed=True, regressed=a11y_regressed)
    _adopt(conn, locator.page_id, locator.intent)


def commit_locator(
    conn: sqlite3.Connection, anchor: Locator | None, cached: Locator | None, frame: tuple[int, str] | None
) -> tuple[str | None, str | None]:
    """Persist a hit, heal or new anchor after a control action. Return (outcome, intent)."""
    if not (anchor or frame):
        return None, None
    try:
        with write(conn, busy_ms=100):
            # A different connection may have changed the identity during the browser action.
            if cached and get_locator(conn, cached.page_id, cached.intent) != cached:
                return "unknown", cached.intent
            if frame:
                learn_frame(conn, *frame)
            if not anchor:
                return None, None
            if not cached or is_source(conn, cached):
                upsert_locator(conn, anchor)
                return "stored", anchor.intent
            record_hit(conn, cached.page_id, cached.intent)
            if anchor != cached:
                record_heal(conn, anchor)
                return "healed", anchor.intent
            return "reused", cached.intent
    except sqlite3.Error as exc:
        if not busy(exc):
            raise
        return None, None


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


def _hint(value: str) -> str:
    if private(value) or mask(value) != value or len(value) > 180:
        return "[withheld]"
    return " ".join(value.split())


def _control_hint(item: sqlite3.Row, seeds: set[str], handlers: dict[str, str]) -> str:
    intent = item["intent"]
    fields = [_hint(intent), "source" if intent in seeds else "browser"]
    if role := item["aria_role"]:
        fields.append(f"role:{_hint(role)}:{_hint(item['aria_name'] or '')}")
    elif name := item["aria_name"]:
        fields.append(f"name:{_hint(name)}")
    elif (selector := item["stable_selector"]) and selector.startswith(("label:", "text:")):
        fields.append(_hint(selector))
    if test_id := item["test_id"]:
        fields.append(f"testid:{_hint(test_id)}")
    if chain := item["frame_chain"]:
        fields.append(f"frame:{_hint(chain)}")
    if handler := handlers.get(intent):
        fields.append(_hint(handler))
    return " ".join(fields)


def page_hints(
    conn: sqlite3.Connection, page_id: int, route: str, frame: str, base_url: str = ""
) -> tuple[list[str], list[str], int]:
    hints = [urljoin(base_url, "/" + s.lstrip("/")) for s in list_route_samples(conn, route) if shown(s) == s]
    if frame:
        hints.append(f"frame:{_hint(frame)}")
    sources = control_sources(conn, page_id)
    rows = conn.execute(
        """SELECT intent,frame_chain,aria_role,aria_name,test_id,stable_selector,
                  sum(a11y_regressed) OVER () AS regressed
           FROM locator_cache WHERE page_id=? ORDER BY hit_count DESC, intent LIMIT 25""",
        (page_id,),
    ).fetchall()
    return hints, [_control_hint(r, *sources) for r in rows], rows[0]["regressed"] if rows else 0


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


def page_memories(conn: sqlite3.Connection, route: str) -> tuple[list[str], bool]:
    row = conn.execute("SELECT page_id,frame_chain FROM pages WHERE route_pattern=?", (route,)).fetchone()
    if not row:
        return [], False
    hints, controls, _ = page_hints(conn, row[0], route, row[1])
    lines = [*hints, *controls]
    kept: list[str] = []
    for line in lines[:8]:
        if len(evidence_text(", ".join([*kept, line])).encode()) > 320:
            break
        kept.append(line)
    return kept, len(kept) < len(lines)


def _legacy_routes(conn: sqlite3.Connection) -> set[str]:
    """Old numeric or UUID grouping could have folded these declarations into a record Page."""
    routes = conn.execute("SELECT DISTINCT route_pattern FROM pages JOIN page_nodes USING(page_id)")
    return {key for (route,) in routes if "?" not in route and (key := normalize_route(route)) != route}


def legacy_routes(conn: sqlite3.Connection) -> str:
    """Only maps without the route index need the old declarations as a fallback."""
    return meta(conn, "finding:legacy") or msgspec.json.encode(sorted(_legacy_routes(conn))).decode()


def refresh_pages(conn: sqlite3.Connection, previous: str) -> None:
    """Finish a map refresh after stale source seeds and samples have been reconciled."""
    conn.execute(
        """INSERT OR IGNORE INTO meta SELECT 'finding:legacy:'||value,value FROM json_each(?)""",
        (previous,),
    )
    conn.execute(
        """DELETE FROM meta WHERE key GLOB 'finding:legacy:*' AND value NOT IN (
           SELECT substr(route_pattern,1,instr(route_pattern||'#','#')-1)
           FROM pages JOIN findings USING(page_id)
           UNION ALL SELECT value FROM meta WHERE key GLOB 'finding:page:*')"""
    )
    conn.executemany(
        "INSERT OR IGNORE INTO meta VALUES ('finding:legacy:'||?,?)", ((r, r) for r in _legacy_routes(conn))
    )
    put(conn, "finding:legacy", "[]")
    conn.execute("CREATE INDEX IF NOT EXISTS samples_by_path ON route_samples(sample_path,route_pattern)")
    conn.execute(
        """DELETE FROM pages WHERE frame_chain=''
           AND NOT EXISTS (SELECT 1 FROM page_nodes WHERE page_id=pages.page_id)
           AND NOT EXISTS (SELECT 1 FROM locator_cache WHERE page_id=pages.page_id)
           AND NOT EXISTS (SELECT 1 FROM route_samples WHERE route_pattern=pages.route_pattern)
           AND NOT EXISTS (SELECT 1 FROM meta WHERE key='finding:page:'||pages.route_pattern)
           AND page_id NOT IN (SELECT page_id FROM findings WHERE page_id IS NOT NULL)
           AND page_id NOT IN (SELECT target_page_id FROM nav_macros)"""
    )


TEST_PREVIEW = 450


class Spec(msgspec.Struct, array_like=True, frozen=True, order=True):
    file: str
    title: str
    repo: str = ""
    line: int = 0
    revision: str = ""

    def label(self, focused: bool) -> str:
        if focused and self.repo and self.line:
            return f"{self.repo}:{self.file}:{self.line} @{self.revision}"
        return self.file.rsplit("/", 1)[-1]


def existing_tests(conn: sqlite3.Connection, page_id: int) -> tuple[int, list[Spec]]:
    raw = meta(conn, f"spec_tests:{page_id}")
    count, pairs = msgspec.json.decode(raw, type=tuple[int, str | list[Spec]]) if raw else (0, [])
    return count, [] if isinstance(pairs, str) else pairs


def control_sources(conn: sqlite3.Connection, page_id: int) -> tuple[set[str], dict[str, str]]:
    raw = meta(conn, f"source:handlers:{page_id}")
    sql = "SELECT json_extract(value, '$.intent') FROM meta WHERE key GLOB ?"
    seeds = {row[0] for row in conn.execute(sql, (f"source:locator:{page_id}:*",))}
    return seeds, msgspec.json.decode(raw, type=dict[str, str]) if raw else {}
