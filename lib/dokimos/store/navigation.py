"""Local navigation memory. The caller groups related writes with db.write()."""

import sqlite3
from urllib.parse import urljoin, urlsplit

import msgspec

from dokimos.core.endpoints import declared_page_route, normalize_route
from dokimos.core.models import Locator
from dokimos.core.sanitize import evidence_text, mask, private, shown
from dokimos.store.db import busy, meta, now_ms, put, put_json, tuple_cursor, write

AMBIGUOUS_PAGE = "Page unknown. Multiple route patterns match."
SAVED_ROUTE = "saved route (no source declaration)"


def saved_page_gap(conn: sqlite3.Connection, route: str, page_id: int) -> str:
    """Explain which saved evidence exists for a Page without a source declaration."""
    sql = """SELECT
        EXISTS(SELECT 1 FROM route_samples WHERE route_pattern=?1 AND source='playwright')
            OR EXISTS(SELECT 1 FROM meta WHERE key=?3),
        EXISTS(SELECT 1 FROM route_samples WHERE route_pattern=?1 AND source='browser'),
        EXISTS(SELECT 1 FROM findings WHERE page_id=?2)
            OR EXISTS(SELECT 1 FROM meta WHERE key=?4),
        EXISTS(SELECT 1 FROM locator_cache WHERE page_id=?2)"""
    saved = conn.execute(sql, (route, page_id, f"spec_tests:{page_id}", f"finding:page:{route}")).fetchone()
    labels = ("Playwright test", "browser visit", "saved Finding", "Intent Locator")
    evidence = ", ".join(label for label, present in zip(labels, saved, strict=True) if present)
    suffix = f" Saved evidence: {evidence}." if evidence else ""
    return f"{shown(route)}. Saved Page without a source root. Effects unknown.{suffix}" + _prefix_candidates(
        conn, route
    )


def _prefixes(saved: str, declared: str) -> tuple[str, str] | None:
    left, right = saved.strip("/").split("/"), declared.strip("/").split("/")
    shared = 0
    concrete = False
    for a, b in zip(reversed(left), reversed(right), strict=False):
        a, b = a.casefold(), b.casefold()
        if a != b and ":id" not in (a, b):
            break
        shared += 1
        concrete |= bool(a) and a == b and a != ":id"
    if not concrete:
        return None
    before, after = "/" + "/".join(left[:-shared]), "/" + "/".join(right[:-shared])
    return (before, after) if before.casefold() != after.casefold() else None


def _prefix_candidates(conn: sqlite3.Connection, route: str) -> str:
    sql = """SELECT route_pattern FROM pages
             WHERE EXISTS(SELECT 1 FROM page_nodes WHERE page_nodes.page_id=pages.page_id)
             ORDER BY route_pattern LIMIT 2001"""
    notes = []
    for index, (declared,) in enumerate(conn.execute(sql)):
        if index == 2000:
            notes.append("Prefix candidate scan incomplete.")
            break
        if prefixes := _prefixes(route.partition("#")[0], declared):
            if len(notes) == 2:
                notes.append("Further prefix candidates omitted.")
                break
            display = shown(declared)
            before = shown(prefixes[0]) if shown(route) == route else "[withheld]"
            after = shown(prefixes[1]) if display == declared else "[withheld]"
            notes.append(f"Unverified candidate {display} (prefix {before} vs {after}).")
    return " " + " ".join(notes) if notes else ""


def _literal_routes(
    conn: sqlite3.Connection, path: str, *, declarations: bool, ignore_case: bool
) -> list[str]:
    sql = (
        "SELECT DISTINCT route_pattern FROM pages JOIN page_nodes USING(page_id) WHERE route_pattern"
        if declarations
        else "SELECT route_pattern FROM pages WHERE route_pattern"
    )
    if conn.execute(sql + "=? LIMIT 1", (path,)).fetchone():
        return [path]
    if ignore_case:
        if path.isascii():
            return [row[0] for row in conn.execute(sql + "=? COLLATE NOCASE LIMIT 2", (path,))]
        return [
            route for (route,) in conn.execute(sql + " IS NOT NULL") if route.casefold() == path.casefold()
        ]
    return []


def _declared_matches(conn: sqlite3.Connection, paths: tuple[str, ...], ignore_case: bool) -> list[str]:
    """Prefer an exact saved Page to a declaration from a different spelling."""
    for path in paths:
        if found := _literal_routes(conn, path, declarations=True, ignore_case=ignore_case):
            if path not in found and _literal_routes(conn, path, declarations=False, ignore_case=False):
                return [path]
            return found
    return []


def mapped_route(conn: sqlite3.Connection, url: str, *, ignore_case: bool = False) -> str | None:
    """Prefer a literal declaration. Decline ambiguous pattern matches."""
    path = declared_page_route(urlsplit(url).path)
    written = declared_page_route(url) if url.startswith("/") and "?" in url else path
    if found := _declared_matches(conn, tuple(dict.fromkeys((written, path))), ignore_case):
        return found[0] if len(found) == 1 else None
    parts = path.casefold().split("/") if ignore_case else path.split("/")
    patterns = """
        SELECT DISTINCT route_pattern FROM pages JOIN page_nodes USING(page_id)
        WHERE instr(route_pattern,'/:id')
          AND length(route_pattern) - length(replace(route_pattern, '/', '')) = ?"""
    match: str | None = None
    for (pattern,) in conn.execute(patterns, (len(parts) - 1,)):
        template = pattern.casefold().split("/") if ignore_case else pattern.split("/")
        if all(a == b or b == ":id" for a, b in zip(parts, template, strict=True)):
            if match:
                return None
            match = pattern
    if match:
        return match
    saved = normalize_route(url)
    if ignore_case:
        for literal in dict.fromkeys((saved,) if "#" in saved else (written, path, saved)):
            if found := _literal_routes(conn, literal, declarations=False, ignore_case=True):
                return found[0] if len(found) == 1 else None
    return saved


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


def locate(conn: sqlite3.Connection, url: str) -> tuple[str | None, int]:
    """Find the visited Page and remember its URL. A busy database keeps the known Page without the sample."""
    try:
        with write(conn, busy_ms=100):
            if (route := mapped_route(conn, url)) is None:
                return None, 0
            learn_route_sample(conn, route, url, "browser")
            return route, ensure_page(conn, route)
    except sqlite3.Error as exc:
        if not busy(exc):
            raise
    route = mapped_route(conn, url)
    row = conn.execute("SELECT page_id FROM pages WHERE route_pattern=?", (route,)).fetchone()
    return route, int(row[0]) if row else 0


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
        put_json(conn, "spec_seeds", remaining)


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


def _source_marker(locator: Locator) -> tuple[str, str]:
    return f"source:locator:{locator.page_id}:{locator.intent}", msgspec.json.encode(locator).decode()


def upsert_locator(conn: sqlite3.Connection, locator: Locator, *, source: bool = False) -> None:
    _save_locator(conn, locator, healed=False, regressed=False)
    if source:
        put(conn, *_source_marker(locator))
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
        handlers = _handlers(conn, locator.page_id)
        if handlers.pop(locator.intent, None):
            put_json(conn, f"source:handlers:{locator.page_id}", handlers)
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
               FROM locator_cache"""


def get_locator(conn: sqlite3.Connection, page_id: int, intent: str) -> Locator | None:
    row = conn.execute(_LOCATORS + " WHERE page_id = ? AND intent = ?", (page_id, intent)).fetchone()
    return Locator(**dict(row)) if row else None


def list_locators(conn: sqlite3.Connection, page_id: int) -> list[Locator]:
    rows = conn.execute(_LOCATORS + " WHERE page_id = ? ORDER BY hit_count DESC, intent", (page_id,))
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
    conn: sqlite3.Connection, page_id: int, route: str, frame: str, base_url: str = "", limit: int = 0
) -> tuple[list[str], list[str], int]:
    samples = list_route_samples(conn, route, limit or 2)
    hints = [urljoin(base_url, "/" + s.lstrip("/")) for s in samples if shown(s) == s]
    hints.extend([f"frame:{_hint(frame)}"] if frame else [])
    sources = control_sources(conn, page_id)
    rows = conn.execute(
        """SELECT intent,frame_chain,aria_role,aria_name,test_id,stable_selector,
                  sum(a11y_regressed) OVER () AS regressed
           FROM locator_cache WHERE page_id=? ORDER BY hit_count DESC, intent LIMIT ?""",
        (page_id, limit or 25),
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


def refresh_pages(conn: sqlite3.Connection, cited: list[str]) -> None:
    """Finish a map refresh. Drop Pages with no source, no saved memory and no citing Finding."""
    conn.execute("CREATE INDEX IF NOT EXISTS samples_by_path ON route_samples(sample_path,route_pattern)")
    conn.execute(
        """DELETE FROM pages WHERE frame_chain=''
           AND NOT EXISTS (SELECT 1 FROM page_nodes WHERE page_id=pages.page_id)
           AND NOT EXISTS (SELECT 1 FROM locator_cache WHERE page_id=pages.page_id)
           AND NOT EXISTS (SELECT 1 FROM route_samples WHERE route_pattern=pages.route_pattern)
           AND route_pattern NOT IN (SELECT value FROM json_each(?))
           AND page_id NOT IN (SELECT target_page_id FROM nav_macros)""",
        (msgspec.json.encode(cited).decode(),),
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


def linked_tests(conn: sqlite3.Connection, page_id: int) -> tuple[int, list[Spec]]:
    """Every test linked to a Page, including those `existing_tests` has no room for."""
    count, specs = existing_tests(conn, page_id)
    raw = meta(conn, f"spec_more:{page_id}")
    more = msgspec.json.decode(raw, type=list[Spec]) if raw else []
    return count, sorted([*specs, *more])


def _handlers(conn: sqlite3.Connection, page_id: int) -> dict[str, str]:
    raw = meta(conn, f"source:handlers:{page_id}")
    return msgspec.json.decode(raw, type=dict[str, str]) if raw else {}


def control_sources(conn: sqlite3.Connection, page_id: int) -> tuple[set[str], dict[str, str]]:
    prefix = f"source:locator:{page_id}:"
    sql = "SELECT substr(key, ?) FROM meta WHERE key GLOB ?"
    seeds = {row[0] for row in conn.execute(sql, (len(prefix) + 1, prefix + "*"))}
    return seeds, _handlers(conn, page_id)


class SourceSeeds(msgspec.Struct):
    """What one map refresh found in source. What a browser learned wins over it."""

    samples: dict[str, str]
    tests: dict[int, list[Spec]]
    frames: dict[int, str]
    controls: dict[tuple[int, str], Locator]
    handlers: dict[int, dict[str, str]]


def replace_source_seeds(conn: sqlite3.Connection, found: SourceSeeds, stamp: int, saved_ms: int) -> int:
    """Swap the last refresh's unused seeds for these ones. Return how many Intent Locators were seeded."""
    _retire(conn)
    samples = ((route, path, stamp) for path, route in found.samples.items())
    conn.executemany("INSERT OR IGNORE INTO route_samples VALUES(?,?,'playwright',?)", samples)
    for page_id, links in found.tests.items():
        _save_tests(conn, page_id, links)
    for page_id, chain in found.frames.items():
        sql = "UPDATE pages SET frame_chain=? WHERE page_id=? AND frame_chain=''"
        if conn.execute(sql, (chain, page_id)).rowcount:
            put(conn, f"source:frame:{page_id}", chain)
    return _save_controls(conn, found, saved_ms)


def _retire(conn: sqlite3.Connection) -> None:
    conn.execute("""UPDATE pages SET frame_chain='' WHERE frame_chain<>'' AND
                 frame_chain=(SELECT value FROM meta WHERE key='source:frame:'||page_id)""")
    seeds = msgspec.json.decode(meta(conn, "spec_seeds") or "[]", type=list[Locator])
    rows = conn.execute("SELECT value FROM meta WHERE key GLOB 'source:locator:*'")
    seeds.extend(msgspec.json.decode(raw, type=Locator) for (raw,) in rows)
    conn.execute("""DELETE FROM meta WHERE key GLOB 'spec_*' OR key GLOB 'source:locator:*'
                    OR key GLOB 'source:frame:*' OR key GLOB 'source:handlers:*'""")
    conn.executemany(
        """DELETE FROM locator_cache WHERE page_id=? AND intent=? AND frame_chain=?
           AND test_id IS ? AND aria_role IS ? AND aria_name IS ? AND stable_selector IS ?
           AND hit_count=0 AND heal_count=0""",
        map(msgspec.structs.astuple, seeds),
    )
    conn.execute("DELETE FROM route_samples WHERE source='playwright'")


def _save_tests(conn: sqlite3.Connection, page_id: int, links: list[Spec]) -> None:
    """Keep a bounded preview for the Context Packet and the tests it has no room for beside it."""
    pairs, more = [], []
    room = 4096
    for link in links:
        size = len(msgspec.json.encode(link)) + 1
        if size <= room and len(link.title.encode()) <= TEST_PREVIEW:
            pairs.append(link)
            room -= size
        else:
            more.append(link)
    put_json(conn, f"spec_tests:{page_id}", (len(links), pairs))
    if more:
        put_json(conn, f"spec_more:{page_id}", more)


def _save_controls(conn: sqlite3.Connection, found: SourceSeeds, saved_ms: int) -> int:
    seeds, handlers = found.controls, found.handlers
    sql = f"""{_LOCATORS} JOIN json_each(?)
              ON page_id=json_extract(value,'$[0]') AND intent=json_extract(value,'$[1]')"""
    for row in tuple_cursor(conn).execute(sql, (msgspec.json.encode(list(seeds)).decode(),)):
        saved = Locator(*row)
        if seeds.pop((saved.page_id, saved.intent)) != saved:
            handlers.get(saved.page_id, {}).pop(saved.intent, None)
    for page_id, mapping in handlers.items():
        if mapping:
            put_json(conn, f"source:handlers:{page_id}", mapping)
    conn.executemany(
        """INSERT INTO locator_cache(page_id,intent,frame_chain,test_id,aria_role,aria_name,
           stable_selector,updated_ms) VALUES(?,?,?,?,?,?,?,?)""",
        ((*msgspec.structs.astuple(seed), saved_ms) for seed in seeds.values()),
    )
    conn.executemany("INSERT INTO meta VALUES(?,?)", map(_source_marker, seeds.values()))
    return len(seeds)
