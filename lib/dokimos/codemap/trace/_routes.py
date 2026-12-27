"""Match a requested route to saved Pages and endpoints, and select a definition below it."""

import re

import msgspec

from dokimos.codemap.trace._run import Run
from dokimos.core.endpoints import OPTIONAL_PARAMETER, declared_page_route
from dokimos.core.endpoints import matches as endpoint_matches
from dokimos.core.sanitize import shown as safe
from dokimos.store import codemap_store as store
from dokimos.store import navigation as nav

_FOCUS = ("component", "store", "operation", "fragment", "symbol", "function")
_FOCUS_JSON = msgspec.json.encode(_FOCUS).decode()
_PROBE_LIMIT = 64


class Probe(msgspec.Struct, frozen=True):
    """The first definitions below a route. A small Page fits whole and needs no wider search."""

    nodes: set[int]
    complete: bool


def probe(g: store.SourceGraph, roots: set[int]) -> Probe:
    nodes = g.raw("forward", roots, _PROBE_LIMIT + 1)
    return Probe(nodes, len(nodes) <= _PROBE_LIMIT)


def compatible_route(a: str, b: str) -> bool:
    left = a.split("/")
    right = b.split("/")
    return len(left) == len(right) and all(
        x == y or x and y and (x.startswith(":") or y.startswith(":"))
        for x, y in zip(left, right, strict=True)
    )


def find_route(run: Run, path: str) -> tuple[set[int], list[str]]:
    plain = OPTIONAL_PARAMETER.sub(r"\1!", path)
    if not re.fullmatch(r"/(?!/)[^?\\\s\x00-\x1f\x7f]{0,511}", plain):
        raise ValueError("Expected a local pattern")
    notes: list[str] = []
    roots = "SELECT DISTINCT node_id FROM pages JOIN page_nodes USING(page_id) WHERE route_pattern"
    found = {r[0] for r in run.conn.execute(roots + "=? LIMIT 101", (path,))}
    if found:
        return found, notes
    if "#" in path:
        notes.append("Fragment not mapped separately.")
        path = path.split("#", 1)[0]
    normalized = nav.mapped_route(run.conn, path, ignore_case=True)
    if normalized is None:
        return set(), [*notes, nav.AMBIGUOUS_PAGE]
    candidates = """ IN (SELECT route_pattern FROM route_samples WHERE sample_path=?
                         UNION ALL SELECT ? UNION ALL SELECT ?) LIMIT 101"""
    found = {r[0] for r in run.conn.execute(roots + candidates, (path, path, normalized))}
    return found, notes if found else [*notes, *_related_pages(run, path, normalized)]


def _related_pages(run: Run, path: str, normalized: str) -> list[str]:
    notes: list[str] = []
    rows = list(run.conn.execute("SELECT route_pattern,page_id FROM pages ORDER BY route_pattern LIMIT 2001"))
    if len(rows) > 2000:
        run.add_gap("partial pattern scan")
    for p, page_id in rows:
        if p == normalized:
            run.add_gap(nav.saved_page_gap(run.conn, p, page_id), tier=0)
            notes.append(nav.SAVED_ROUTE)
            if followup := store.excluded_alias_followup(run.conn, run.cfg):
                notes.append(followup)
        elif compatible_route(p, normalized):
            notes.append("Possible parameter match " + safe(declared_page_route(p)) + " (separate Page)")
        elif path.endswith(p) and p != "/":
            notes.append("Parent unknown " + safe(declared_page_route(p)))
    return notes


def endpoint_lines(run: Run, g: store.SourceGraph, target: str) -> list[str]:
    matched: list[int] = []
    for idx, name in run.conn.execute(
        "SELECT node_id,name FROM code_nodes WHERE kind='api' ORDER BY name,repo_id,rel_path,line"
    ):
        run.check()
        if endpoint_matches(name, target):
            matched.append(idx)
    g.get(matched)
    lines: list[str] = []
    for idx in matched:
        if len(lines) >= 50:
            run.add_gap("partial: additional endpoint matches omitted", tier=0)
            break
        endpoint = g.nodes[idx]
        if idx in g.unavailable:
            run.note_unavailable(g, {idx})
            continue
        lines.append(store.api_label(endpoint.item, safe(endpoint.site)))
        lines.extend(store.api_callers(run.conn, idx, endpoint.item)[0])
    return lines


def focus_paths(g: store.SourceGraph, root: int, candidates: set[int], first: Probe) -> set[int]:
    """Intersect raw routes and ancestors before loading summaries, then verify bindings."""
    forward = first.nodes if first.complete else None
    parents = g.raw("backward", candidates, within=forward)
    if len(parents) > g.max_nodes:
        forward = g.raw("forward", {root})
        if len(forward) > g.max_nodes:
            raise store.Partial(f"both directions exceed {g.max_nodes} nodes")
        parents = g.raw("backward", candidates & forward, within=forward)
    if root not in parents:
        return set()
    path = g.raw("forward", {root}, within=parents)
    g.neighbors(path, False)
    return g.bound({root}, path)


def _focus_candidates(run: Run, g: store.SourceGraph, focus: str, first: Probe) -> set[int]:
    if first.complete:
        options = first.nodes
    elif "#" in focus:
        kind, _, key = focus.partition(":")
        options = g.named(key if kind in _FOCUS and ":" in key.partition("#")[0] else focus)
    else:
        # Punctuation and Unicode names may not produce a searchable token.
        sql = """SELECT n.node_id FROM code_nodes n WHERE n.name=?1
                 AND n.kind IN (SELECT value FROM json_each(?2)) LIMIT 101"""
        if re.fullmatch(r"[A-Za-z0-9]+", focus):
            sql = """SELECT n.node_id FROM code_fts JOIN code_nodes n ON n.node_id=code_fts.rowid
                     WHERE code_fts MATCH 'name:"' || ?1 || '"' AND n.name=?1
                     AND n.kind IN (SELECT value FROM json_each(?2)) LIMIT 101"""
        options = {row[0] for row in run.conn.execute(sql, (focus, _FOCUS_JSON))}
        if len(options) > 100:
            raise store.Partial("more than 100 names. Qualify the definition")
    g.get(options, headers=True)
    return {
        i
        for i in options
        if (n := g.nodes[i]).item.kind in _FOCUS and focus in {n.item.name, n.key, f"{n.item.kind}:{n.key}"}
    }


def choices(g: store.SourceGraph, keys: set[int]) -> list[str]:
    g.get(keys, headers=True)
    nodes = [g.nodes[i] for i in keys]
    return sorted({n.item.kind + ":" + safe(n.key) for n in nodes if n.item.kind in _FOCUS})[:5]


def select_focus(run: Run, g: store.SourceGraph, root: int, focus: str) -> tuple[int, set[int]] | list[str]:
    """Return the only match and the definitions on its path, or the lines that ask for a choice."""
    run.stage = "focus selection"
    first = probe(g, {root})
    leads = choices(g, g.raw("forward", {root}, 6) if len(first.nodes) > 6 else first.nodes)
    run.kept.extend("Possible " + lead for lead in leads)
    options = _focus_candidates(run, g, focus, first)
    reachable = focus_paths(g, root, options, first) if options else set()
    options &= reachable
    if len(options) == 1:
        return options.pop(), reachable
    alternatives = {n for src in reachable for n in g.alternatives[src]}
    run.note_unavailable(g, reachable | {root} | alternatives)
    reason, seen = _no_choice(g, root, options, first)
    listed = choices(g, options) or (choices(g, seen) if seen else leads)
    return ["Choose one reachable definition. " + reason, *listed]


def _no_choice(
    g: store.SourceGraph, root: int, options: set[int], first: Probe
) -> tuple[str, set[int] | None]:
    """Say why no single definition matched, with the definitions to offer when none is linked."""
    unverified = "reachability unverified. Leads unverified."
    if not first.complete:
        return unverified, None
    g.neighbors(first.nodes, False)
    visited = g.bound({root}, first.nodes)
    if first.nodes & g.unavailable.keys():
        return unverified, None
    unclear = any(g.alternatives[n] for n in visited)
    if len(options) > 1:
        return unverified if unclear else "multiple reachable matches.", None
    issues = sorted({issue for n in visited for issue in g.unmatched[n]})
    issues.extend(label for n in sorted(visited) for label, _ in sorted(g.wrapped[n]))
    if issues:
        return issues[0] + ".", None
    if unclear:
        return unverified, None
    return "no supported link found from this route in the saved map.", visited
