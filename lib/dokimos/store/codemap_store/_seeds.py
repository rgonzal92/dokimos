"""Work out navigation seeds from source. `store/navigation.py` saves them beside browser memory."""

import sqlite3
from collections import Counter, defaultdict
from collections.abc import Iterator

import msgspec

from dokimos.core.models import Locator, Symbol
from dokimos.core.sanitize import evidence_text, shown
from dokimos.store import navigation as nav
from dokimos.store.codemap_store import _graph
from dokimos.store.codemap_store._batch import LINK_LABEL, Seeds, SpecTest

type Rendered = list[tuple[int, list[Symbol]]]
type Candidates = dict[tuple[int, str], set[Locator]]


def _declared(conn: sqlite3.Connection, path: str) -> str | None:
    """The route of the declared Page a link opens."""
    route = nav.mapped_route(conn, path) if path.startswith("/") and not path.startswith("//") else None
    sql = "SELECT 1 FROM pages JOIN page_nodes USING(page_id) WHERE route_pattern=?"
    return route if route and conn.execute(sql, (route,)).fetchone() else None


def _labels(conn: sqlite3.Connection, rendered: Rendered) -> dict[str, str]:
    """Map each label to the only Page its links open, or without links, the only Page it heads."""
    links: dict[str, set[str | None]] = defaultdict(set)
    headings: dict[str, set[str | None]] = defaultdict(set)
    sql = "SELECT json_extract(attrs,'$.links') FROM code_nodes WHERE instr(attrs,'\"links\":')"
    for (raw,) in conn.execute(sql):
        for label, path in msgspec.json.decode(raw, type=list[tuple[str, str]]):
            links[label].add(_declared(conn, path))
    routes = dict(conn.execute("SELECT page_id,route_pattern FROM pages"))
    for page, symbols in rendered:
        for heading in (heading for symbol in symbols for heading in symbol.headings):
            headings[heading].add(routes[page])
    only = {label: next(iter(found)) for label, found in (headings | links).items() if len(found) == 1}
    return {label: route for label, route in only.items() if route}


def _route(conn: sqlite3.Connection, path: str, labels: dict[str, str]) -> str | None:
    label = path.removeprefix(LINK_LABEL)
    return nav.mapped_route(conn, path) if label == path else labels.get(label)


def _specs(
    conn: sqlite3.Connection, candidates: Candidates, labels: dict[str, str]
) -> tuple[dict[str, str], dict[int, list[nav.Spec]]]:
    """Add each control in a spec to the candidates. Return the route of each literal path and Page tests."""
    pages: dict[str, tuple[str, int]] = {}
    tests: dict[int, set[nav.Spec]] = defaultdict(set)
    sql = """SELECT rel_path,module_json,repo_id,blake3_hash
             FROM indexed_files WHERE module_json LIKE '[%' ORDER BY 1"""
    for file, raw, repo, digest in conn.execute(sql):
        for path, locator in msgspec.json.decode(raw, type=Seeds):
            if path not in pages:
                if (route := _route(conn, path, labels)) is None:
                    continue
                pages[path] = route, nav.ensure_page(conn, route)
            _, page_id = pages[path]
            if isinstance(locator, (str, SpecTest)):
                title, line = (locator, 0) if isinstance(locator, str) else (locator.title, locator.line)
                if title:
                    tests[page_id].add(
                        nav.Spec(shown(file), evidence_text(title), shown(repo), line, digest[:16])
                    )
            else:
                candidates[page_id, locator.intent].add(msgspec.structs.replace(locator, page_id=page_id))
    samples = {path: route for path, (route, _) in pages.items() if not path.startswith(LINK_LABEL)}
    return samples, {page_id: sorted(links) for page_id, links in tests.items()}


def _pages(conn: sqlite3.Connection) -> Iterator[tuple[int, list[Symbol]]]:
    sql = """SELECT node_id FROM code_nodes WHERE kind='component'
             AND (instr(attrs,'"controls":') OR instr(attrs,'"frames":'))"""
    owners = {i for (i,) in conn.execute(sql)}
    if not owners:
        return
    graph = _graph.SourceGraph(
        conn,
        "",
        max_nodes=conn.execute("SELECT count(*) FROM code_nodes").fetchone()[0],
        max_links=conn.execute("SELECT count(*) FROM code_edges").fetchone()[0],
        check=lambda: None,
    )
    reach = graph.raw("render", owners)
    graph.neighbors(reach, False)
    for page, root in conn.execute(
        "SELECT page_id,node_id FROM page_nodes GROUP BY page_id HAVING count(*)=1"
    ):
        if root not in reach:
            continue
        yield page, _rendered(graph, root, reach, owners)


def _rendered(graph: _graph.SourceGraph, root: int, reach: set[int], owners: set[int]) -> list[Symbol]:
    # A second path makes every descendant ambiguous. Two visits suffice even for cycles.
    queue = [root]
    visits = Counter(queue)
    for src in queue:
        if src in graph.contested:
            continue
        renders = Counter(e.subject for e in graph.nodes[src].item.effects if e.action == "renders")
        for kind, dst in graph.out[src]:
            if kind != "render" or dst not in reach or (src, kind, dst) in graph.tentative:
                continue
            copies = min(2 - visits[dst], renders[graph.nodes[dst].item.name] or 1)
            queue.extend([dst] * copies)
            visits[dst] += copies
    return [graph.nodes[i].item for i in queue if i in owners and i not in graph.contested]


def _frames(rendered: Rendered) -> dict[int, str]:
    found = {page: [frame for symbol in symbols for frame in symbol.frames] for page, symbols in rendered}
    return {page: frames[0] for page, frames in found.items() if len(frames) == 1 and frames[0]}


def _components(rendered: Rendered, candidates: Candidates) -> dict[int, dict[str, str]]:
    handlers: dict[int, dict[str, str]] = defaultdict(dict)
    for page, symbols in rendered:
        grouped: dict[str, list[tuple[Locator, str]]] = defaultdict(list)
        for symbol in symbols:
            for item, handler in symbol.controls:
                grouped[item.intent].append((msgspec.structs.replace(item, page_id=page), handler))
        for intent, controls in grouped.items():
            options = candidates[page, intent]
            if len(controls) != 1:
                options.clear()
                continue
            ((control, handler),) = controls
            if all(
                o.frame_chain == control.frame_chain
                and (
                    o.test_id
                    and o.test_id == control.test_id
                    or o.aria_name
                    and (o.aria_name, o.aria_role) == (control.aria_name, control.aria_role)
                    or o.stable_selector
                    and o.stable_selector == control.stable_selector
                )
                for o in options
            ):
                candidates[page, intent] = {control}
                if handler:
                    handlers[page][intent] = handler
            else:
                options.clear()
    return handlers


def seed_navigation(conn: sqlite3.Connection, stamp: int, saved_ms: int) -> int:
    candidates: Candidates = defaultdict(set)
    rendered = list(_pages(conn))
    samples, tests = _specs(conn, candidates, _labels(conn, rendered))
    handlers = _components(rendered, candidates)
    ambiguous = {(page,) for (page, _), options in candidates.items() if len(options) != 1}
    conn.execute("DELETE FROM meta WHERE key GLOB 'source:ambiguous:*'")
    conn.executemany(
        """INSERT OR IGNORE INTO meta SELECT 'source:ambiguous:'||node_id,node_id
           FROM page_nodes WHERE page_id=?""",
        ambiguous,
    )
    controls = {key: items.pop() for key, items in candidates.items() if len(items) == 1}
    found = nav.SourceSeeds(samples, tests, _frames(rendered), controls, handlers)
    return nav.replace_source_seeds(conn, found, stamp, saved_ms)
