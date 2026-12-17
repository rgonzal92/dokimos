"""Rank Pages by directed paths and shared business dependencies inside the Source Map store."""

import sqlite3
from collections import Counter, defaultdict
from collections.abc import Callable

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


class _ImpactRun:
    def __init__(self, conn: sqlite3.Connection, targets: list[str], names: set[str]) -> None:
        self.conn, self.targets, self.names = conn, targets, names
        self.targets_lower = {s.lower() for s in names}
        self.labels, self.anchors, self.reasons, self.annotated = (dict[int, str]() for _ in range(4))
        self.roots: dict[int, int] = {}
        self.declarations: Counter[int] = Counter()
        self.primary, self.reachable = (dict[int, tuple[int, ...]]() for _ in range(2))
        self.notes: set[str] = set()
        self.start, self.components, self.operations, self.helpers = (set[int]() for _ in range(4))
        self.unavailable, self.endpoints, self.competing = (set[int]() for _ in range(3))
        self.graph, self.renders = (defaultdict[int, list[int]](list) for _ in range(2))

    def match_targets(self) -> None:
        definitions: dict[str, set[int]] = defaultdict(set)
        for node, kind, name, repo, path, line_no, missing, prefix in self.conn.execute(
            """SELECT node_id,kind,name,repo_id,rel_path,line,
            CASE WHEN kind='resolver' THEN coalesce(length(attrs),0) NOT BETWEEN 1 AND ? END,
            CASE WHEN kind='api' AND length(attrs) BETWEEN 1 AND ?
              THEN json_extract(attrs,'$.owner') END
            FROM code_nodes WHERE kind!='unresolved'""",
            (store._MAX_SUMMARY, store._MAX_SUMMARY),
        ):
            if missing:
                self.unavailable.add(node)
            self.labels[node] = name
            if kind == "function":
                self.helpers.add(node)
                continue
            if kind == "component":
                self.components.add(node)
            elif kind == "operation":
                self.operations.add(node)
            elif kind == "api" and any(
                endpoint_matches(name, x) or prefix and endpoint_matches(prefix, x) for x in self.targets
            ):
                self.endpoints.add(node)
                self.start.add(node)
            low = name.lower()
            if low in self.targets_lower and kind in {"store", "value", "symbol", "component"}:
                definitions[low].add(node)
                self.anchors[node] = shown(f"{repo}:{path}:{line_no}")
            if low in self.targets_lower or path in self.names or f"{repo}:{path}" in self.names:
                self.start.add(node)
        self.competing = {i for group in definitions.values() if len(group) > 1 for i in group}
        for node in self.competing:
            self.labels[node] += f" ({self.anchors[node]})"

    def format_chain(self, markers: Callable[..., str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
        included = store._ids(self.reachable)
        chain, rules = sorted(self.notes), []
        direct: list[tuple[int, str]] = []
        matches: list[tuple[str, str]] = []
        for row in self.conn.execute(
            """SELECT n.* FROM code_nodes n
                WHERE n.kind!='function' AND n.node_id IN (SELECT value FROM json_each(?))
                ORDER BY n.node_id""",
            (included,),
        ):
            anchor = shown(f"{row['repo_id']}:{row['rel_path']}:{row['line']}")
            label = f"{row['kind']} {row['name']} ({anchor})"
            if row["kind"] == "api" and (endpoint := store._safe_symbol(row["attrs"])):
                label = store._api_label(endpoint, anchor)
                if row["node_id"] in self.endpoints:
                    chain.extend(store._api_callers(self.conn, row["node_id"], endpoint))
            if row["kind"] in {"flag", "query_param", "storage_key", "guard"}:
                rules.append(label)
                continue
            node, conditions = row["node_id"], {}
            if node in self.roots:
                page_id = self.roots[node]
                symbol = store._safe_symbol(row["attrs"])
                if not symbol:
                    self.reasons[page_id] = "exact route (declaration unverified)"
                elif self.declarations[page_id] > 1 or symbol.ambiguous:
                    self.reasons[page_id] = "exact route (multiple declarations)"
                else:
                    self.reasons[page_id] = f"exact route ({anchor})"
                    for effect in symbol.effects:
                        if effect.action == "renders" and effect.when:
                            conditions[effect.subject] = " if " + effect.when
                    if not self.renders.get(node):
                        self.reasons[page_id] += " · rendered component unconfirmed"
            prefix = self.annotated.get(node, markers(self.primary.get(node, self.reachable[node])))
            destinations = ", ".join(
                dict.fromkeys(
                    markers((node, n)) + self.labels[n] + conditions.get(self.labels[n], "")
                    for n in self.graph.get(node, ())
                    if n not in self.helpers
                )
            )
            line = prefix + label
            if destinations:
                if (node in self.primary or node in self.anchors) and len(destinations) > 300:
                    chain.append(line + " -> " + destinations)
                else:
                    line += " -> " + destinations
            if node in self.primary:
                direct.append((len(self.primary[node]), line))
            elif node in self.anchors:
                matches.append((anchor, line))
            else:
                chain.append(line)
        chain[len(self.notes) : len(self.notes)] = [line for _, line in sorted(matches)]
        chain[:0] = [line for _, line in sorted(direct)]
        for repo, path, line, field, rule, value in self.conn.execute(
            """SELECT repo_id,rel_path,line,field,rule,value
            FROM schema_constraints JOIN code_nodes USING(node_id)
            WHERE node_id IN (SELECT value FROM json_each(?)) ORDER BY repo_id,rel_path,line,field,rule""",
            (included,),
        ):
            rules.append(f"{field} {rule} {value} ({repo}:{path}:{line})")
        return tuple(chain), tuple(rules)


def compute_impact(
    conn: sqlite3.Connection, cfg: WorkspaceConfig, target: str | list[str], top: int = 10
) -> Impact:
    if top < 1:
        raise ValueError("Expected a positive page limit")
    store.check_workspace(conn, cfg)
    targets = [target] if isinstance(target, str) else target
    names = {x for x in targets for x in ((x, normalize_route(x)) if x.startswith("/") else (x,))}
    t = _ImpactRun(conn, targets, names)
    t.match_targets()
    pages = conn.execute(
        "SELECT p.*,pn.node_id FROM pages p LEFT JOIN page_nodes pn USING(page_id)"
    ).fetchall()
    matched = bool(t.start) or any(p["route_pattern"] in names for p in pages)
    has_links = conn.execute("SELECT 1 FROM meta WHERE key GLOB 'source:links:*'").fetchone()
    sources: set[int] = set()
    edges: list[sqlite3.Row] = []
    pending = (t.start | {p["node_id"] for p in pages if p["node_id"]}) if matched and has_links else set()
    # Six hops to a matching component, six more from it, plus the boundary's outgoing edges.
    for _ in range(13):
        if not pending:
            break
        sources.update(pending)
        batch = conn.execute(
            """SELECT src,dst,kind FROM code_edges WHERE src IN (SELECT value FROM json_each(?))
            AND kind NOT IN ('call','event') ORDER BY src,dst""",
            (store._ids(pending),),
        ).fetchall()
        edges.extend(batch)
        pending = {dst for _, dst, _ in batch} - sources
    # Rejected resolvers and failed aliases can warn even outside the matched paths.
    alias_links: dict[int, store._Links] = {}
    if has_links and db.meta(conn, "source:aliases") not in ("", "[]"):
        sql = (
            "SELECT key,value FROM meta WHERE key GLOB 'source:links:*' "
            "AND json_type(value,'$.failed_aliases') IS NOT NULL"
        )
        alias_links = {
            int(k.split(":")[-1]): msgspec.json.decode(v, type=store._Links) for k, v in conn.execute(sql)
        }
    if matched:
        sources.update(t.operations)
    sources.difference_update(alias_links)
    links = alias_links | (store._load_links(conn, sources) if has_links and sources else {})
    selected: dict[int, set[int]] = {}
    rejected: set[int] = set()
    warnings: dict[int, set[str]] = defaultdict(set)
    for key, fact in links.items():
        t.notes.update(
            note for note, keys in fact.failed_aliases.items() if not t.targets_lower.isdisjoint(keys)
        )
        if fact.resolvers:
            selected[key], leads, removed, unverified = store._selected(fact, t.unavailable)
            fact.tentative.update(leads)
            rejected.update(removed & t.start)
            if unverified:
                warnings[key].add(store._UNVERIFIED)
        warnings[key].update(fact.issues)
    if not matched:
        return Impact(chain=tuple(sorted(t.notes)))

    has_markers = bool(t.competing or any(f.wrapped or f.tentative for f in links.values()))

    def markers(*paths: tuple[int, ...]) -> str:
        if not has_markers:
            return ""
        tags = set()
        for path in paths:
            for i, n in enumerate(path):
                info = links.get(n)
                if info and i + 1 < len(path) and path[i + 1] in info.wrapped:
                    label = store._wrapper(info.wrapped[path[i + 1]][1])
                    tags.add(f"[tentative: {label}]" if "permission" in label else f"[{label}]")
                if info and i + 1 < len(path) and path[i + 1] in info.tentative:
                    tags.add(store._TENTATIVE)
        prefix = "".join(label + " " for label in sorted(tags))
        if any(not t.competing.isdisjoint(path) for path in paths):
            prefix += "[tentative: multiple matching definitions] "
        return prefix

    business, rev_graph, rev_business = (defaultdict[int, list[int]](list) for _ in range(3))
    rows = edges if has_links else conn.execute("SELECT src,dst,kind FROM code_edges ORDER BY src,dst")
    for src, dst, kind in rows:
        if kind in {"call", "event"} or (dst in t.helpers and kind != "inner"):
            continue
        if kind == "resolver" and src in selected and dst not in selected[src]:
            continue
        t.graph[src].append(dst)
        rev_graph[dst].append(src)
        if kind == "render" and (src not in links or dst not in links[src].tentative):
            t.renders[src].append(dst)
        if kind in {"render", "store", "operation", "api", "inner"}:
            business[src].append(dst)
            rev_business[dst].append(src)
    overflow: set[int] = set()
    forward = store._paths_from(business, t.start, overflow=overflow)
    t.roots = {p["node_id"]: p["page_id"] for p in pages if p["route_pattern"] in names and p["node_id"]}
    t.primary = store._paths_from(t.renders, set(t.roots), overflow=overflow)
    t.declarations = Counter(t.roots.values())
    rev_start = store._paths_from(rev_graph, t.start, overflow=overflow)
    rev_forward = store._paths_from(rev_business, set(forward), overflow=overflow)
    shared = {
        p["node_id"]: store._paths_from(business, {p["node_id"]}, overflow=overflow)
        for p in pages
        if p["node_id"] in rev_forward
    }
    consumers = Counter(
        node for _, node in {(p["page_id"], n) for p in pages for n in shared.get(p["node_id"], {})}
    )
    ranked = []
    for i, p in enumerate(pages):
        root = p["node_id"]
        paths = store._paths_from(t.graph, {root}, overflow=overflow) if root in rev_start else {}
        choices = [(1, len(paths[hit]) - 1, paths[hit], hit) for hit in t.start & paths.keys()]
        if p["route_pattern"] in names:
            choices.append((0, 0, (root,) if root else (), root))
        for hit, path_to in shared.get(root, {}).items():
            if hit in forward and consumers[hit] < 5 and len(path_to) + len(forward[hit]) <= 8:
                choices.append((2, len(path_to) + len(forward[hit]) - 2, path_to, hit))
        if choices:
            tier, length, steps, via = min(choices)
            ranked.append((tier, length, -p["churn_30d"], p["route_pattern"], i, steps, via))
    chosen, related, relevant = [], set(t.start), set(t.start)
    for tier, _, _, route, i, steps, via in sorted(ranked):
        page = pages[i]
        if page["page_id"] in t.reasons:
            continue
        chosen.append(page)
        reason = (
            "exact route"
            if not tier
            else " → ".join(t.labels[n] for n in steps[1:] if n not in t.helpers) or route
        )
        if tier == 2:
            tail = " ← ".join(t.labels[n] for n in reversed(forward[via][:-1]) if n not in t.helpers)
            reason = f"shared {reason} ← {tail}"
        other = forward[via] if tier == 2 else ()
        prefix = markers(steps, other)
        relevant.update(steps)
        relevant.update(other)
        t.reasons[page["page_id"]] = prefix + reason
        if prefix and not t.roots:
            for entry in (*steps, *other):
                t.annotated[entry] = prefix
        if tier == 1:
            related.add(next((n for n in reversed(steps) if n in t.components), via))
        if len(chosen) == top:
            break
    t.reachable = store._paths_from(t.graph, related, overflow=overflow)
    relevant.update(t.reachable)
    t.notes.update(note for n in relevant for note in warnings.get(n, set()))
    if rejected:
        t.notes.add(store._UNVERIFIED)
    if overflow:
        t.notes.add("partial: paths deeper than 6 links not checked. Check source.")
    chain, rules = t.format_chain(markers)
    impacted = tuple(
        ImpactedPage(
            p["page_id"], p["route_pattern"], p["churn_30d"], p["frame_chain"] or "", t.reasons[p["page_id"]]
        )
        for p in chosen
    )
    return Impact(impacted, chain, rules)
