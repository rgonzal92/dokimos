"""Reconcile navigation evidence from source with browser-learned controls."""

import sqlite3
from collections import defaultdict

import msgspec

from dokimos.core.models import Locator
from dokimos.core.sanitize import shown
from dokimos.store import codemap_store as store
from dokimos.store import navigation as nav

type Seeds = list[tuple[str, Locator | str]]


def _retire(conn: sqlite3.Connection) -> None:
    # Retire only untouched seeds. Browser hits and healed locators belong to the user.
    for seed in store._read_meta_json(conn, "spec_seeds", [], schema=list[Locator]):
        if nav.get_locator(conn, seed.page_id, seed.intent) == seed:
            conn.execute(
                "DELETE FROM locator_cache WHERE page_id=? AND intent=? AND hit_count=0 AND heal_count=0",
                (seed.page_id, seed.intent),
            )
    conn.execute("DELETE FROM route_samples WHERE source='playwright'")


def seed_navigation(conn: sqlite3.Connection, stamp: int) -> int:
    _retire(conn)
    candidates: dict[tuple[int, str], set[Locator]] = defaultdict(set)
    seeds = []
    pages: dict[str, tuple[str, int]] = {}
    tests: dict[int, set[tuple[str, str]]] = defaultdict(set)
    conn.execute("DELETE FROM meta WHERE key GLOB 'spec_tests:*'")
    sql = "SELECT rel_path,module_json FROM indexed_files WHERE module_json LIKE '[%' ORDER BY 1"
    for file, raw in conn.execute(sql):
        for path, locator in msgspec.json.decode(raw, type=Seeds):
            if path not in pages:
                if (route := nav.mapped_route(conn, path)) is None:
                    continue
                pages[path] = route, nav.ensure_page(conn, route)
            route, page_id = pages[path]
            if isinstance(locator, str):
                if locator:
                    tests[page_id].add((shown(file), locator))
                conn.execute(
                    "INSERT OR IGNORE INTO route_samples VALUES(?,?,'playwright',?)",
                    (route, path, stamp),
                )
            else:
                candidates[page_id, locator.intent].add(msgspec.structs.replace(locator, page_id=page_id))
    for page_id, links in tests.items():
        store._write_meta_json(conn, f"spec_tests:{page_id}", sorted(links))
    for (page_id, intent), options in candidates.items():
        if len(options) == 1 and not nav.get_locator(conn, page_id, intent):
            saved = options.pop()
            nav.upsert_locator(conn, saved)
            seeds.append(saved)
    store._write_meta_json(conn, "spec_seeds", seeds)
    return len(seeds)
