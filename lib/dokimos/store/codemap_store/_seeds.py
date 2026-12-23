"""Reconcile navigation evidence from source with browser-learned controls."""

import sqlite3
from collections import Counter, defaultdict
from collections.abc import Iterator

import msgspec

from dokimos.core.models import Locator, Symbol
from dokimos.core.sanitize import evidence_text, shown
from dokimos.store import db
from dokimos.store import navigation as nav
from dokimos.store.codemap_store import _base, _graph
from dokimos.store.codemap_store._batch import LINK_LABEL, Seeds, SpecTest


def _retire(conn: sqlite3.Connection) -> None:
    conn.execute("""UPDATE pages SET frame_chain='' WHERE frame_chain<>'' AND
                 frame_chain=(SELECT value FROM meta WHERE key='source:frame:'||page_id)""")
    conn.execute("DELETE FROM meta WHERE key GLOB 'source:frame:*'")
    seeds = _base.read_meta_json(conn, "spec_seeds", [], schema=list[Locator])
    rows = conn.execute("SELECT value FROM meta WHERE key GLOB 'source:locator:*'")
    seeds.extend(msgspec.json.decode(raw, type=Locator) for (raw,) in rows)
    conn.execute("DELETE FROM meta WHERE key='spec_seeds' OR key GLOB 'source:locator:*'")
    conn.executemany(
        """DELETE FROM locator_cache WHERE page_id=? AND intent=? AND frame_chain=?
           AND test_id IS ? AND aria_role IS ? AND aria_name IS ? AND stable_selector IS ?
           AND hit_count=0 AND heal_count=0""",
        map(msgspec.structs.astuple, seeds),
    )
    conn.execute("DELETE FROM route_samples WHERE source='playwright'")


type Candidates = dict[tuple[int, str], set[Locator]]


def _declared(conn: sqlite3.Connection, path: str) -> str | None:
    """The route of the declared Page a link opens."""
    route = nav.mapped_route(conn, path) if path.startswith("/") and not path.startswith("//") else None
    sql = "SELECT 1 FROM pages JOIN page_nodes USING(page_id) WHERE route_pattern=?"
    return route if route and conn.execute(sql, (route,)).fetchone() else None


def _labels(conn: sqlite3.Connection, rendered: list[tuple[int, list[Symbol]]]) -> dict[str, str]:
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


def _specs(conn: sqlite3.Connection, stamp: int, candidates: Candidates, labels: dict[str, str]) -> None:
    pages: dict[str, tuple[str, int]] = {}
    tests: dict[int, set[nav.Spec]] = defaultdict(set)
    conn.execute("DELETE FROM meta WHERE key GLOB 'spec_tests:*' OR key GLOB 'spec_more:*'")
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
    conn.executemany(
        "INSERT OR IGNORE INTO route_samples VALUES(?,?,'playwright',?)",
        ((route, path, stamp) for path, (route, _) in pages.items() if not path.startswith(LINK_LABEL)),
    )
    for page_id, links in tests.items():
        _save_tests(conn, page_id, sorted(links))


def _save_tests(conn: sqlite3.Connection, page_id: int, links: list[nav.Spec]) -> None:
    """Keep a bounded preview for the Context Packet and the tests it has no room for beside it."""
    pairs, more = [], []
    room = 4096
    for link in links:
        size = len(msgspec.json.encode(link)) + 1
        if size <= room and len(link.title.encode()) <= nav.TEST_PREVIEW:
            pairs.append(link)
            room -= size
        else:
            more.append(link)
    _base.write_meta_json(conn, f"spec_tests:{page_id}", (len(links), pairs))
    if more:
        _base.write_meta_json(conn, f"spec_more:{page_id}", more)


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


def _frame(conn: sqlite3.Connection, page: int, symbols: list[Symbol]) -> None:
    frames = [frame for symbol in symbols for frame in symbol.frames]
    if len(frames) == 1 and frames[0]:
        result = conn.execute(
            "UPDATE pages SET frame_chain=? WHERE page_id=? AND frame_chain=''", (frames[0], page)
        )
        if result.rowcount:
            db.put(conn, f"source:frame:{page}", frames[0])


def _components(
    conn: sqlite3.Connection, rendered: list[tuple[int, list[Symbol]]], candidates: Candidates
) -> dict[int, dict[str, str]]:
    conn.execute("DELETE FROM meta WHERE key GLOB 'source:handlers:*' OR key GLOB 'source:ambiguous:*'")
    handlers: dict[int, dict[str, str]] = defaultdict(dict)
    for page, symbols in rendered:
        _frame(conn, page, symbols)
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
    _retire(conn)
    candidates: Candidates = defaultdict(set)
    rendered = list(_pages(conn))
    _specs(conn, stamp, candidates, _labels(conn, rendered))
    handlers = _components(conn, rendered, candidates)
    ambiguous = {(page,) for (page, _), options in candidates.items() if len(options) != 1}
    conn.executemany(
        """INSERT OR IGNORE INTO meta SELECT 'source:ambiguous:'||node_id,node_id
           FROM page_nodes WHERE page_id=?""",
        ambiguous,
    )
    seeds = {key: items.pop() for key, items in candidates.items() if len(items) == 1}
    if not seeds:
        return 0
    sql = """SELECT page_id,intent,frame_chain,test_id,aria_role,aria_name,stable_selector
             FROM json_each(?) JOIN locator_cache
             ON page_id=json_extract(value,'$[0]') AND intent=json_extract(value,'$[1]')"""
    for row in db.tuple_cursor(conn).execute(sql, (msgspec.json.encode(list(seeds)).decode(),)):
        saved = Locator(*row)
        if seeds.pop((saved.page_id, saved.intent)) != saved:
            handlers[saved.page_id].pop(saved.intent, None)
    for page, mapping in handlers.items():
        if mapping:
            _base.write_meta_json(conn, f"source:handlers:{page}", mapping)
    conn.executemany(
        """INSERT INTO locator_cache(page_id,intent,frame_chain,test_id,aria_role,aria_name,
           stable_selector,updated_ms) VALUES(?,?,?,?,?,?,?,?)""",
        ((*msgspec.structs.astuple(seed), saved_ms) for seed in seeds.values()),
    )
    conn.executemany("INSERT INTO meta VALUES(?,?)", map(nav.source_marker, seeds.values()))
    return len(seeds)
