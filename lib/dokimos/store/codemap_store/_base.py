"""Leaf helpers shared by the private Source Map store modules. Import no sibling here."""

import posixpath
import re
import sqlite3
from collections.abc import Callable, Iterable, Mapping, Set
from typing import Any

import msgspec

from dokimos.core.endpoints import matches as endpoint_matches
from dokimos.core.models import Symbol
from dokimos.core.sanitize import evidence_text, shown, shown_pattern
from dokimos.store import db

MAX_SUMMARY = 65536
MAX_SAVED_MS = 253_402_300_799_999
TENTATIVE = "[tentative: name-only binding]"
UNVERIFIED = "resolver binding unverified"
# Rows that only help keyword search and never link to code.
SEARCH_ONLY_KINDS: frozenset[str] = frozenset({"unresolved", "ui_text"})
EXCLUDED = {"guard", "query_param", "storage_key", "flag", "unresolved"}
# Bind as `kind NOT IN (SELECT value FROM json_each(?))`.
SEARCH_ONLY_JSON = msgspec.json.encode(sorted(SEARCH_ONLY_KINDS)).decode()
UNLINKED_JSON = msgspec.json.encode(sorted(EXCLUDED | SEARCH_ONLY_KINDS)).decode()
SYM_DECODER = msgspec.json.Decoder(Symbol)
REASONS = {
    "nonliteral import": "The import path is calculated at runtime.",
    "GraphQL parse failure": "The document could not be parsed.",
    "no local target": "No eligible local file matched. Check paths and Git-ignored untracked files.",
    "target excluded": "A mapped file exists outside the index. It may be ignored by Git.",
    "constructed default export unsupported": "Cannot link this instance to one local class.",
    "outside root": "The path would leave this source.",
    "multiple candidates": "More than one local target matched.",
    "no matching export": "The module has definitions but no matching export.",
    "no indexed definitions": "The module has no indexed definitions for this lookup.",
    "exported but unindexed": "The export has no matching indexed definition.",
    "export cycle": "Following exports led back to an earlier lookup.",
    "export limit": "Following exports reached the lookup limit.",
    "external re-export": "A local export points outside the resolved modules.",
    "asset import": "A JSON, SVG or PNG file matched. Asset contents are not indexed.",
    "unknown": "The link could not be classified or the saved reason is missing or unrecognized.",
    "unsupported project config": "The project settings could not be resolved safely.",
    "ambiguous project": "Multiple project configurations could apply.",
}


class MapRefreshRequired(ValueError):
    """Saved map extraction revision or generation needs a sync."""


class MapChanged(ValueError):
    """Transient conflict while assembling a generation."""


class Links(msgspec.Struct, omit_defaults=True):
    readers: dict[int, str] = {}
    issues: list[str] = []
    failed_aliases: dict[str, set[str]] = {}
    tentative: set[int] = set()
    wrapped: dict[int, tuple[int, str]] = {}
    # One group per root field, including rejected candidates for availability checks.
    resolvers: dict[str, dict[int, str]] = {}


def wrapper(name: str) -> str:
    return (
        f"wrapped component ({name})"
        if name in {"memo", "React.memo", "observer"}
        else "wrapped component, permission unverified"
    )


def ids(values: Iterable[int]) -> str:
    return msgspec.json.encode(list(values)).decode()


def read_meta_json(conn: sqlite3.Connection, key: str, default: Any = None, *, schema: Any = Any) -> Any:
    raw = db.meta(conn, key)
    if not raw:
        return default
    return msgspec.json.decode(raw, type=schema) if schema is not Any else msgspec.json.decode(raw)


def load_links(conn: sqlite3.Connection, keys: set[int]) -> dict[int, Links]:
    wanted = ids(keys)
    sql = "SELECT key,value FROM meta WHERE key IN (SELECT 'source:links:'||value FROM json_each(?))"
    links = {
        int(k.split(":")[-1]): msgspec.json.decode(v, type=Links) for k, v in conn.execute(sql, (wanted,))
    }
    sql = "SELECT value FROM meta WHERE key IN (SELECT 'source:ambiguous:'||value FROM json_each(?))"
    for (idx,) in conn.execute(sql, (wanted,)):
        links.setdefault(int(idx), Links()).issues.append("ambiguous control")
    return links


def matching_endpoints(
    cur: sqlite3.Cursor, paths: list[str], *, owners: bool = False, check: Callable[[], None] | None = None
) -> list[tuple[int, str]]:
    """Find saved endpoints by URL path. `owners` also matches the route prefix of the class around one."""
    rows = cur.execute(
        """SELECT node_id,name,prefix.value FROM code_nodes
           LEFT JOIN json_each(CASE WHEN ? AND length(attrs) BETWEEN 1 AND ? THEN attrs END,'$.owner') prefix
           WHERE kind='api' ORDER BY name,repo_id,rel_path,line""",
        (owners, MAX_SUMMARY),
    )
    found = {}
    for node, name, prefix in rows:
        if check:
            check()
        if any(endpoint_matches(name, x) or prefix and endpoint_matches(prefix, x) for x in paths):
            found[node] = name
    return list(found.items())


def api_name(endpoint: Symbol) -> str:
    return f"api {shown_pattern(endpoint.name.partition(' ')[0])} {endpoint.category}"


def api_label(endpoint: Symbol, anchor: str) -> str:
    return f"{api_name(endpoint)} ({anchor})"


def api_callers(
    conn: sqlite3.Connection, node: int, endpoint: Symbol, symbols: dict[int, Symbol] | None = None
) -> tuple[list[str], set[int]]:
    """List the requests that reach an endpoint, and the definitions that make them."""
    if symbols is None:
        symbols = {}
    rows = conn.execute(
        """SELECT src,repo_id,rel_path,CASE WHEN src NOT IN (SELECT value FROM json_each(?)) THEN attrs END
         FROM code_edges JOIN code_nodes ON src=node_id
         WHERE dst=? AND code_edges.kind='api' AND length(attrs) BETWEEN 1 AND ?
         ORDER BY repo_id,rel_path,line,node_id LIMIT 51""",
        (ids(symbols), node, MAX_SUMMARY),
    )
    lines, callers = [], set[int]()
    for index, (src, repo, path, data) in enumerate(rows):
        if index == 50:
            lines.append("partial: additional callers omitted")
            break
        callers.add(src)
        if data is not None:
            symbols[src] = SYM_DECODER.decode(data)
        for e in symbols[src].effects:
            if (
                e.action == "requests"
                and e.value == endpoint.category
                and endpoint_matches(endpoint.name, e.subject)
            ):
                lines.append(
                    f"caller {e.value} {shown_pattern(e.subject)} ({shown(f'{repo}:{path}:{e.line}')})"
                )
    return lines, callers


def selected(groups: Links, unavailable: Set[int]) -> tuple[set[int], set[int], bool]:
    accepted: set[int] = set()
    rejected: set[int] = set()
    for group in groups.resolvers.values():
        possible = {k for k, v in group.items() if v == "marked"}
        if len(possible) != 1 or not unavailable.isdisjoint(group):
            possible = set()
        accepted.update(possible)
        rejected.update(group.keys() - possible)
    removed = rejected - accepted
    unverified = bool(
        removed and any(not accepted.intersection(group) for group in groups.resolvers.values())
    )
    return accepted, removed, unverified


def target_label(path: str, ref: str) -> str:
    if not ref:
        return "target unavailable"
    module, _, name = ref.rpartition("#")
    if (
        not re.fullmatch(r"@?[\w./-]+(?:\?raw)?", module)
        or not re.fullmatch(r"\w+|\*", name)
        or module.startswith("/")
    ):
        return "[withheld]"
    if module.startswith("."):
        module = posixpath.normpath(posixpath.join(posixpath.dirname(path), module))
    label = module + "#" + name
    check = label.removeprefix("@").replace("?raw", "").replace("*", "all")
    return label if shown(check) == check and evidence_text(label) == label else "[withheld]"


def paths_from(
    graph: Mapping[int, Iterable[int]],
    start: set[int],
    *,
    allowed: Set[int] | None = None,
    overflow: set[int] | None = None,
    max_hops: int = 6,
    node_limit: int | None = None,
) -> dict[int, tuple[int, ...]]:
    return _walk(graph, start, allowed, overflow, (max_hops, node_limit), keep_paths=True)


def reachable(
    graph: Mapping[int, Iterable[int]],
    start: set[int],
    *,
    overflow: set[int] | None = None,
    max_hops: int = 6,
    node_limit: int | None = None,
) -> Set[int]:
    """Visit in breadth-first order, using one empty tuple instead of constructing paths."""
    return _walk(graph, start, None, overflow, (max_hops, node_limit), keep_paths=False).keys()


def _walk(
    graph: Mapping[int, Iterable[int]],
    start: set[int],
    allowed: Set[int] | None,
    overflow: set[int] | None,
    limits: tuple[int, int | None],
    *,
    keep_paths: bool,
) -> dict[int, tuple[int, ...]]:
    max_hops, node_limit = limits
    frontier = sorted(start)
    paths: dict[int, tuple[int, ...]] = {n: (n,) if keep_paths else () for n in frontier}
    for _ in range(max_hops):
        following = []
        for src in frontier:
            for dst in graph.get(src, ()):
                if dst not in paths and (allowed is None or dst in allowed):
                    if node_limit is not None and len(paths) >= node_limit:
                        if overflow is not None:
                            overflow.add(-1)
                        return paths
                    paths[dst] = (*paths[src], dst) if keep_paths else ()
                    following.append(dst)
        frontier = following
        if not frontier:
            break
    if overflow is not None:
        overflow.update(
            dst
            for src in frontier
            for dst in graph.get(src, ())
            if dst not in paths and (allowed is None or dst in allowed)
        )
    return paths
