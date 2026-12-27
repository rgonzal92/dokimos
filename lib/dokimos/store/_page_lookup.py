"""Resolve routes and explain saved Pages on the caller's database snapshot."""

import sqlite3
from urllib.parse import urlsplit

from dokimos.core.endpoints import declared_page_route, normalize_route
from dokimos.core.sanitize import shown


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


def mapped_route(
    conn: sqlite3.Connection, url: str, *, ignore_case: bool = False, literal_only: bool = False
) -> str | None:
    """Prefer a literal declaration. Decline ambiguous pattern matches."""
    if literal_only:
        found = _literal_routes(conn, declared_page_route(url), declarations=False, ignore_case=ignore_case)
        return found[0] if len(found) == 1 else None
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
