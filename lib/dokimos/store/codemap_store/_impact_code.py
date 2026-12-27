"""Read the saved code behind one search, so that any of its Pages can be described without SQL."""

import sqlite3
from collections.abc import Iterable, Set

import msgspec

from dokimos.core.models import Symbol
from dokimos.store import db
from dokimos.store.codemap_store import _base
from dokimos.store.codemap_store._impact import ImpactSearch
from dokimos.store.codemap_store._impact_match import Definition, Summaries


class Callers(msgspec.Struct, frozen=True):
    """The requests that reach one endpoint, and the definitions that make them."""

    lines: tuple[str, ...]
    symbols: dict[int, Symbol]


class ImpactCode(msgspec.Struct, frozen=True):
    """What the search reached. `fields` holds each rule as definition, file, line, field, rule and value."""

    search: ImpactSearch
    helpers: tuple[str, ...]
    nodes: dict[int, Definition]
    symbols: dict[int, Symbol]
    fields: list[tuple[int, str, int, str, str, str]]
    mapped: list[str]
    callers: dict[int, Callers]


def read_code(
    conn: sqlite3.Connection,
    search: ImpactSearch,
    helpers: tuple[str, ...] = (),
    *,
    pages: Iterable[int] | None = None,
    details: bool = False,
) -> ImpactCode:
    """Read all code the search reached, or only what the `pages` declared here lead to.

    `details` adds the summary of every kind of definition.
    """
    reached: Set[int] = search.reachable.keys()
    declared = {node for node in search.page_nodes if node}
    if pages is not None:
        declared = set(pages)
        reached = reached & _base.reachable(search.graph, declared)
    summaries = Summaries(db.tuple_cursor(conn), dict(search.root_nodes), dict(search.root_symbols))
    summaries.load(reached | declared)
    if details:
        summaries.load(reached, every_kind=True)
    nodes, symbols = summaries.nodes, summaries.symbols
    fields = conn.execute(
        """SELECT node_id,repo_id||':'||rel_path,line,field,rule,value
        FROM schema_constraints JOIN code_nodes USING(node_id)
        WHERE node_id IN (SELECT value FROM json_each(?))
        ORDER BY repo_id,rel_path,line,field,rule,id""",
        (_base.ids(reached),),
    ).fetchall()
    mapped = "SELECT DISTINCT route_pattern FROM pages JOIN page_nodes USING(page_id)"
    guarded = any(node in reached and item.kind == "guard" for node, item in nodes.items())
    endpoints = [n for n, hint in search.hints.items() if hint.endpoint and n in reached and n in symbols]
    return ImpactCode(
        search,
        helpers,
        nodes,
        symbols,
        fields,
        [route for (route,) in conn.execute(mapped)] if guarded else [],
        {node: _callers(conn, node, symbols) for node in endpoints if nodes[node].kind == "api"},
    )


def _callers(conn: sqlite3.Connection, node: int, symbols: dict[int, Symbol]) -> Callers:
    known = dict(symbols)
    lines, sources = _base.api_callers(conn, node, symbols[node], known)
    return Callers(tuple(lines), {src: known[src] for src in sources})
