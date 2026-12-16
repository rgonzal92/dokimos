"""Rank pages by directed paths and shared business dependencies."""

import sqlite3
from collections import Counter, defaultdict
from typing import NamedTuple

import msgspec

from dokimos.store.codemap_store import paths_from
from dokimos.store.findings import normalize_route


class Impact(NamedTuple):
    pages: list[sqlite3.Row]
    chain: list[str]
    rules: list[str]
    reasons: dict[int, str]


def compute_impact(conn: sqlite3.Connection, target: str | list[str], top: int = 10) -> Impact:
    if top < 1:
        raise ValueError("Expected a positive page limit")
    targets = [target] if isinstance(target, str) else target
    names = {normalize_route(t) if t.startswith("/") else t for t in targets}
    targets_lower = {s.lower() for s in names}
    labels = {}
    start = set()
    components = set()
    helpers = set()
    for node, kind, name, repo, path in conn.execute(
        "SELECT node_id,kind,name,repo_id,rel_path FROM code_nodes WHERE kind!='unresolved'"
    ):
        labels[node] = name
        if kind == "function":
            helpers.add(node)
            continue
        if kind == "component":
            components.add(node)
        if name.lower() in targets_lower or path in names or f"{repo}:{path}" in names:
            start.add(node)
    graph: dict[int, list[int]] = defaultdict(list)
    business: dict[int, list[int]] = defaultdict(list)
    for src, dst, kind in conn.execute("SELECT src,dst,kind FROM code_edges ORDER BY src,dst"):
        if kind in {"call", "event"} or (dst in helpers and kind != "inner"):
            continue
        graph[src].append(dst)
        if kind in {"render", "store", "operation", "api", "inner"}:
            business[src].append(dst)
    forward = paths_from(business, start)
    pages = conn.execute(
        "SELECT p.*,pn.node_id FROM pages p LEFT JOIN page_nodes pn USING(page_id)"
    ).fetchall()
    shared = {p["node_id"]: paths_from(business, {p["node_id"]}) for p in pages if p["node_id"]}
    consumers = Counter(
        node for _, node in {(p["page_id"], n) for p in pages for n in shared.get(p["node_id"], {})}
    )
    ranked = []
    for i, p in enumerate(pages):
        root = p["node_id"]
        paths = paths_from(graph, {root}) if root else {}
        choices = [(1, len(paths[t]) - 1, paths[t], t) for t in start & paths.keys()]
        if p["route_pattern"] in names:
            choices.append((0, 0, (root,) if root else (), root))
        for t, path_to in shared.get(root, {}).items():
            if t in forward and consumers[t] < 5 and len(path_to) + len(forward[t]) <= 8:
                choices.append((2, len(path_to) + len(forward[t]) - 2, path_to, t))
        if choices:
            tier, length, steps, via = min(choices)
            ranked.append((tier, length, -p["churn_30d"], p["route_pattern"], i, steps, via))
    chosen = []
    reasons = {}
    related = set(start)
    for tier, _, _, route, i, steps, via in sorted(ranked):
        page = pages[i]
        if page["page_id"] in reasons:
            continue
        chosen.append(page)
        reason = (
            "exact route"
            if not tier
            else " → ".join(labels[n] for n in steps[1:] if n not in helpers) or route
        )
        if tier == 2:
            reason = (
                "shared "
                + reason
                + " ← "
                + " ← ".join(labels[n] for n in reversed(forward[via][:-1]) if n not in helpers)
            )
        reasons[page["page_id"]] = reason
        if tier == 1:
            related.add(next((n for n in reversed(steps) if n in components), via))
        if len(chosen) == top:
            break
    included = msgspec.json.encode(list(paths_from(graph, related))).decode()
    chain, rules = [], []
    for row in conn.execute(
        """SELECT n.*,group_concat(DISTINCT d.name) AS targets FROM code_nodes n
            LEFT JOIN code_edges e ON e.src=n.node_id
            LEFT JOIN code_nodes d ON d.node_id=e.dst AND d.kind!='function'
            WHERE n.kind!='function' AND n.node_id IN (SELECT value FROM json_each(?))
            GROUP BY n.node_id ORDER BY n.node_id""",
        (included,),
    ):
        anchor = f"{row['repo_id']}:{row['rel_path']}:{row['line']}"
        label = f"{row['kind']} {row['name']} ({anchor})"
        if row["kind"] in {"flag", "query_param", "storage_key", "guard"}:
            rules.append(label)
        else:
            chain.append(label + (" -> " + row["targets"] if row["targets"] else ""))
    for repo, path, line, field, rule, value in conn.execute(
        """SELECT repo_id,rel_path,line,field,rule,value
        FROM schema_constraints JOIN code_nodes USING(node_id)
        WHERE node_id IN (SELECT value FROM json_each(?)) ORDER BY repo_id,rel_path,line,field,rule""",
        (included,),
    ):
        rules.append(f"{field} {rule} {value} ({repo}:{path}:{line})")
    return Impact(chosen, chain, rules, reasons)
