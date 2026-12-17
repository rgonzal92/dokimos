"""Rank Pages by directed paths and shared business dependencies inside the Source Map store."""

import sqlite3
from collections import Counter, defaultdict

import msgspec

from dokimos.core.config import WorkspaceConfig
from dokimos.core.endpoints import matches as endpoint_matches
from dokimos.core.endpoints import normalize_route
from dokimos.core.sanitize import shown
from dokimos.store import codemap_store as store
from dokimos.store import db


class ImpactedPage(msgspec.Struct, frozen=True):
    page_id: int
    route_pattern: str
    churn_30d: int
    frame_chain: str
    reason: str


class Impact(msgspec.Struct, frozen=True):
    pages: tuple[ImpactedPage, ...] = ()
    chain: tuple[str, ...] = ()
    rules: tuple[str, ...] = ()


def compute_impact(
    conn: sqlite3.Connection, cfg: WorkspaceConfig, target: str | list[str], top: int = 10
) -> Impact:
    if top < 1:
        raise ValueError("Expected a positive page limit")
    store.check_workspace(conn, cfg)
    targets = [target] if isinstance(target, str) else target
    names = {x for t in targets for x in ((t, normalize_route(t)) if t.startswith("/") else (t,))}
    targets_lower = {s.lower() for s in names}
    labels = {}
    start = set()
    components = set()
    operations = set()
    helpers = set()
    unavailable = set()
    endpoints = set()
    definitions: dict[str, set[int]] = defaultdict(set)
    anchors = {}
    for node, kind, name, repo, path, line_no, missing, prefix in conn.execute(
        """SELECT node_id,kind,name,repo_id,rel_path,line,
        CASE WHEN kind='resolver' THEN coalesce(length(attrs),0) NOT BETWEEN 1 AND ? END,
        CASE WHEN kind='api' AND length(attrs) BETWEEN 1 AND ?
          THEN json_extract(attrs,'$.owner') END
        FROM code_nodes WHERE kind!='unresolved'""",
        (store.MAX_SUMMARY, store.MAX_SUMMARY),
    ):
        if missing:
            unavailable.add(node)
        labels[node] = name
        if kind == "function":
            helpers.add(node)
            continue
        if kind == "component":
            components.add(node)
        if kind == "operation":
            operations.add(node)
        if kind == "api" and any(
            endpoint_matches(name, t) or prefix and endpoint_matches(prefix, t) for t in targets
        ):
            endpoints.add(node)
            start.add(node)
        if name.lower() in targets_lower and kind in {"store", "value", "symbol", "component"}:
            definitions[name.lower()].add(node)
            anchors[node] = shown(f"{repo}:{path}:{line_no}")
        if name.lower() in targets_lower or path in names or f"{repo}:{path}" in names:
            start.add(node)
    competing = {i for group in definitions.values() if len(group) > 1 for i in group}
    for node in competing:
        labels[node] += f" ({anchors[node]})"
    graph: dict[int, list[int]] = defaultdict(list)
    business: dict[int, list[int]] = defaultdict(list)
    renders: dict[int, list[int]] = defaultdict(list)
    pages = conn.execute(
        "SELECT p.*,pn.node_id FROM pages p LEFT JOIN page_nodes pn USING(page_id)"
    ).fetchall()
    matched = bool(start) or any(p["route_pattern"] in names for p in pages)
    has_links = conn.execute("SELECT 1 FROM meta WHERE key GLOB 'source:links:*'").fetchone()
    sources: set[int] = set()
    edges: list[sqlite3.Row] = []
    pending = (start | {p["node_id"] for p in pages if p["node_id"]}) if matched and has_links else set()
    # Six hops to a matching component, six more from it, plus the boundary's outgoing edges.
    for _ in range(13):
        if not pending:
            break
        sources.update(pending)
        batch = conn.execute(
            """SELECT src,dst,kind FROM code_edges WHERE src IN (SELECT value FROM json_each(?))
            AND kind NOT IN ('call','event') ORDER BY src,dst""",
            (store.ids(pending),),
        ).fetchall()
        edges.extend(batch)
        pending = {dst for _, dst, _ in batch} - sources
    # Rejected resolvers and failed aliases can warn even outside the matched paths.
    if db.meta(conn, "source:aliases") != "[]":
        sql = """SELECT key FROM meta WHERE key GLOB 'source:links:*'
                 AND json_type(value,'$.failed_aliases') IS NOT NULL"""
        sources.update(int(k.split(":")[-1]) for (k,) in conn.execute(sql))
    if matched:
        sources.update(operations)
    links = store.load_links(conn, sources) if has_links and sources else {}
    selected: dict[int, set[int]] = {}
    rejected: set[int] = set()
    warnings: dict[int, set[str]] = defaultdict(set)
    notes: set[str] = set()
    for key, fact in links.items():
        notes.update(note for note, keys in fact.failed_aliases.items() if not targets_lower.isdisjoint(keys))
        if fact.resolvers:
            selected[key], leads, removed, unverified = store.selected(fact, unavailable)
            fact.tentative.update(leads)
            rejected.update(removed & start)
            if unverified:
                warnings[key].add(store.UNVERIFIED)
        warnings[key].update(fact.issues)

    if not matched:
        return Impact(chain=tuple(sorted(notes)))

    def markers(*paths: tuple[int, ...]) -> str:
        tags = set()
        for path in paths:
            for i, n in enumerate(path):
                info = links.get(n)
                if info and i + 1 < len(path) and path[i + 1] in info.wrapped:
                    label = store.wrapper(info.wrapped[path[i + 1]][1])
                    tags.add(f"[tentative: {label}]" if "permission" in label else f"[{label}]")
                if info and i + 1 < len(path) and path[i + 1] in info.tentative:
                    tags.add(store._TENTATIVE)
        prefix = "".join(label + " " for label in sorted(tags))
        if any(not competing.isdisjoint(path) for path in paths):
            prefix += "[tentative: multiple matching definitions] "
        return prefix

    # Without link metadata, stream the edges once instead of collecting lookup keys.
    rows = edges if has_links else conn.execute("SELECT src,dst,kind FROM code_edges ORDER BY src,dst")
    for src, dst, kind in rows:
        if kind in {"call", "event"} or (dst in helpers and kind != "inner"):
            continue
        if kind == "resolver" and src in selected and dst not in selected[src]:
            continue
        graph[src].append(dst)
        if kind == "render" and (src not in links or dst not in links[src].tentative):
            renders[src].append(dst)
        if kind in {"render", "store", "operation", "api", "inner"}:
            business[src].append(dst)
    overflow: set[int] = set()
    forward = store._paths_from(business, start, overflow=overflow)
    roots = {p["node_id"]: p["page_id"] for p in pages if p["route_pattern"] in names and p["node_id"]}
    primary = store._paths_from(renders, set(roots), overflow=overflow)
    declarations = Counter(roots.values())
    shared = {
        p["node_id"]: store._paths_from(business, {p["node_id"]}, overflow=overflow)
        for p in pages
        if p["node_id"]
    }
    consumers = Counter(
        node for _, node in {(p["page_id"], n) for p in pages for n in shared.get(p["node_id"], {})}
    )
    ranked = []
    for i, p in enumerate(pages):
        root = p["node_id"]
        paths = store._paths_from(graph, {root}, overflow=overflow) if root else {}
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
    reasons: dict[int, str] = {}
    related = set(start)
    annotated: dict[int, str] = {}
    relevant = set(start)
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
        other = forward[via] if tier == 2 else ()
        prefix = markers(steps, other)
        relevant.update(steps)
        relevant.update(other)
        reasons[page["page_id"]] = prefix + reason
        # A shared page's caveats describe the match, not the exact route's own render path.
        if prefix and not roots:
            for entry in (*steps, *other):
                annotated[entry] = prefix
        if tier == 1:
            related.add(next((n for n in reversed(steps) if n in components), via))
        if len(chosen) == top:
            break
    reachable = store._paths_from(graph, related, overflow=overflow)
    relevant.update(reachable)
    included = store.ids(reachable)
    notes.update(note for n in relevant for note in warnings.get(n, set()))
    if rejected:
        notes.add(store.UNVERIFIED)
    if overflow:
        notes.add("partial: paths deeper than 6 links not checked. Check source.")
    chain, rules = sorted(notes), []
    direct: list[tuple[int, str]] = []
    matches: list[tuple[str, str]] = []
    for row in conn.execute(
        """SELECT n.* FROM code_nodes n
            WHERE n.kind!='function' AND n.node_id IN (SELECT value FROM json_each(?))
            ORDER BY n.node_id""",
        (included,),
    ):
        anchor = shown(f"{row['repo_id']}:{row['rel_path']}:{row['line']}")
        label = f"{row['kind']} {row['name']} ({anchor})"
        if row["kind"] == "api" and (endpoint := store._safe_symbol(row["attrs"])):
            label = store.api_label(endpoint, anchor)
            if row["node_id"] in endpoints:
                chain.extend(store.api_callers(conn, row["node_id"], endpoint))
        if row["kind"] in {"flag", "query_param", "storage_key", "guard"}:
            rules.append(label)
        else:
            node = row["node_id"]
            conditions: dict[str, str] = {}
            if node in roots:
                page_id = roots[node]
                symbol = store._safe_symbol(row["attrs"])
                if not symbol:
                    reasons[page_id] = "exact route (declaration unverified)"
                elif declarations[page_id] > 1 or symbol.ambiguous:
                    reasons[page_id] = "exact route (multiple declarations)"
                else:
                    reasons[page_id] = f"exact route ({anchor})"
                    for effect in symbol.effects:
                        if effect.action == "renders" and effect.when:
                            conditions[effect.subject] = " if " + effect.when
                    if not renders.get(node):
                        reasons[page_id] += " · rendered component unconfirmed"
            prefix = annotated.get(node, markers(primary.get(node, reachable[node])))
            destinations = ", ".join(
                dict.fromkeys(
                    markers((node, n)) + labels[n] + conditions.get(labels[n], "")
                    for n in graph[node]
                    if n not in helpers
                )
            )
            line = prefix + label
            if destinations:
                if (node in primary or node in anchors) and len(destinations) > 300:
                    # Keep long destination lists from crowding out the direct render path.
                    chain.append(line + " -> " + destinations)
                else:
                    line += " -> " + destinations
            if node in primary:
                direct.append((len(primary[node]), line))
            elif node in anchors:
                matches.append((anchor, line))
            else:
                chain.append(line)
    chain[len(notes) : len(notes)] = [line for _, line in sorted(matches)]
    chain[:0] = [line for _, line in sorted(direct)]
    for repo, path, line, field, rule, value in conn.execute(
        """SELECT repo_id,rel_path,line,field,rule,value
        FROM schema_constraints JOIN code_nodes USING(node_id)
        WHERE node_id IN (SELECT value FROM json_each(?)) ORDER BY repo_id,rel_path,line,field,rule""",
        (included,),
    ):
        rules.append(f"{field} {rule} {value} ({repo}:{path}:{line})")
    impacted = tuple(
        ImpactedPage(
            p["page_id"], p["route_pattern"], p["churn_30d"], p["frame_chain"] or "", reasons[p["page_id"]]
        )
        for p in chosen
    )
    return Impact(impacted, tuple(chain), tuple(rules))
