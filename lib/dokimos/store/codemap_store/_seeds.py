"""Reconcile navigation evidence from source with browser-learned controls."""

import sqlite3
from collections import Counter, defaultdict
from collections.abc import Iterator

import msgspec

from dokimos.core.models import Locator, Symbol
from dokimos.core.sanitize import evidence_text, shown
from dokimos.store import codemap_store as store
from dokimos.store import db
from dokimos.store import navigation as nav

type Seeds = list[tuple[str, Locator | str | tuple[str, int]]]


def _retire(conn: sqlite3.Connection) -> None:
    conn.execute("""UPDATE pages SET frame_chain='' WHERE frame_chain<>'' AND
                 frame_chain=(SELECT value FROM meta WHERE key='source:frame:'||page_id)""")
    conn.execute("DELETE FROM meta WHERE key GLOB 'source:frame:*'")
    seeds = store._read_meta_json(conn, "spec_seeds", [], schema=list[Locator])
    rows = conn.execute("SELECT value FROM meta WHERE key GLOB 'source:locator:*'")
    seeds.extend(msgspec.json.decode(raw, type=Locator) for (raw,) in rows)
    conn.execute("DELETE FROM meta WHERE key='spec_seeds' OR key GLOB 'source:locator:*'")
    for seed in seeds:
        if nav.get_locator(conn, seed.page_id, seed.intent) == seed:
            conn.execute(
                "DELETE FROM locator_cache WHERE page_id=? AND intent=? AND hit_count=0 AND heal_count=0",
                (seed.page_id, seed.intent),
            )
    conn.execute("DELETE FROM route_samples WHERE source='playwright'")


type Candidates = dict[tuple[int, str], set[Locator]]


def _specs(conn: sqlite3.Connection, stamp: int, candidates: Candidates) -> None:
    pages: dict[str, tuple[str, int]] = {}
    tests: dict[int, set[nav.Spec]] = defaultdict(set)
    conn.execute("DELETE FROM meta WHERE key GLOB 'spec_tests:*'")
    sql = """SELECT rel_path,module_json,repo_id,blake3_hash
             FROM indexed_files WHERE module_json LIKE '[%' ORDER BY 1"""
    for file, raw, repo, digest in conn.execute(sql):
        for path, locator in msgspec.json.decode(raw, type=Seeds):
            if path not in pages:
                if (route := nav.mapped_route(conn, path)) is None:
                    continue
                pages[path] = route, nav.ensure_page(conn, route)
            route, page_id = pages[path]
            if isinstance(locator, (str, tuple)):
                title, line = (locator, 0) if isinstance(locator, str) else locator
                if title:
                    tests[page_id].add(
                        nav.Spec(shown(file), evidence_text(title), shown(repo), line, digest[:16])
                    )
                conn.execute(
                    "INSERT OR IGNORE INTO route_samples VALUES(?,?,'playwright',?)",
                    (route, path, stamp),
                )
            else:
                candidates[page_id, locator.intent].add(msgspec.structs.replace(locator, page_id=page_id))
    for page_id, links in tests.items():
        pairs = []
        room = 4096
        for link in sorted(links):
            size = len(msgspec.json.encode(link)) + 1
            if size <= room and len(link.title.encode()) <= nav.TEST_PREVIEW:
                pairs.append(link)
                room -= size
        store._write_meta_json(conn, f"spec_tests:{page_id}", (len(links), pairs))


def _pages(conn: sqlite3.Connection) -> Iterator[tuple[int, list[Symbol]]]:
    sql = """SELECT node_id FROM code_nodes WHERE kind='component'
             AND (instr(attrs,'"controls":') OR instr(attrs,'"frames":'))"""
    owners = {i for (i,) in conn.execute(sql)}
    if not owners:
        return
    graph = store.SourceGraph(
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


def _rendered(graph: "store.SourceGraph", root: int, reach: set[int], owners: set[int]) -> list[Symbol]:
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


def _components(conn: sqlite3.Connection, candidates: Candidates) -> None:
    conn.execute("DELETE FROM meta WHERE key GLOB 'source:handlers:*' OR key GLOB 'source:ambiguous:*'")
    for page, symbols in _pages(conn):
        _frame(conn, page, symbols)
        handlers = {}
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
                if handler and nav.get_locator(conn, page, intent) in (None, control):
                    handlers[intent] = handler
            else:
                options.clear()
        if handlers:
            store._write_meta_json(conn, f"source:handlers:{page}", handlers)


def seed_navigation(conn: sqlite3.Connection, stamp: int) -> int:
    _retire(conn)
    candidates: Candidates = defaultdict(set)
    _specs(conn, stamp, candidates)
    _components(conn, candidates)
    seeded = 0
    for (page_id, intent), options in candidates.items():
        if len(options) != 1:
            conn.execute(
                """INSERT OR IGNORE INTO meta SELECT 'source:ambiguous:'||node_id,node_id
                FROM page_nodes WHERE page_id=?""",
                (page_id,),
            )
        if len(options) == 1 and not nav.get_locator(conn, page_id, intent):
            saved = options.pop()
            nav.upsert_locator(conn, saved, source=True)
            seeded += 1
    return seeded
