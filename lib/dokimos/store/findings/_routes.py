"""Match Findings to Pages, including Pages that an older map grouped differently."""

import sqlite3

import msgspec

from dokimos.core.endpoints import normalize_route
from dokimos.store.db import fingerprint, meta, put
from dokimos.store.navigation import ensure_page, mapped_route


def _legacy_routes(conn: sqlite3.Connection) -> set[str]:
    """Old numeric or UUID grouping could have folded these declarations into a record Page."""
    routes = conn.execute("SELECT DISTINCT route_pattern FROM pages JOIN page_nodes USING(page_id)")
    return {key for (route,) in routes if "?" not in route and (key := normalize_route(route)) != route}


def legacy_routes(conn: sqlite3.Connection) -> str:
    """Only maps without the route index need the old declarations as a fallback."""
    return meta(conn, "finding:legacy") or msgspec.json.encode(sorted(_legacy_routes(conn))).decode()


def refresh_routes(conn: sqlite3.Connection, previous: str) -> list[str]:
    """Keep uncertain history through a map refresh. Return the Pages that Findings still cite."""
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
    cited = conn.execute(
        """SELECT route_pattern FROM pages JOIN findings USING(page_id)
           UNION SELECT substr(key,14) FROM meta WHERE key GLOB 'finding:page:*'"""
    )
    return [route for (route,) in cited]


def is_mapped(conn: sqlite3.Connection, route: str) -> bool:
    base = route.partition("#")[0]
    return ":id" in base and bool(
        meta(conn, "finding:legacy:" + base)
        or base in msgspec.json.decode(legacy_routes(conn), type=set[str])
    )


def finding_route(conn: sqlite3.Connection, value: str) -> str | None:
    path, _, fragment = value.partition("#")
    route = mapped_route(conn, path)
    return route + "#" + fragment if route and fragment else route


def route_prefix(conn: sqlite3.Connection, route: str) -> str:
    return "finding:route:" + fingerprint(route, is_mapped(conn, route)) + ":"


def link_page(conn: sqlite3.Connection, route: str, key: str) -> None:
    ensure_page(conn, route)
    put(conn, "finding:page:" + route, route.partition("#")[0])
    put(conn, route_prefix(conn, route) + key, key)
