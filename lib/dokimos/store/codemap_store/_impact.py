"""Rank Pages by directed paths and shared business dependencies inside the Source Map store."""

import sqlite3
from collections import Counter, defaultdict
from collections.abc import Callable, Sequence

import msgspec

from dokimos.core.config import WorkspaceConfig
from dokimos.core.endpoints import declared_page_route, normalize_route
from dokimos.core.endpoints import matches as endpoint_matches
from dokimos.core.sanitize import access_check, describe_effect, describe_rule, shown
from dokimos.store import codemap_store as store
from dokimos.store import db
from dokimos.store.codemap_store._evidence import CODE_LEAD, OBSERVED, Entry, format_claim


class ImpactedPage(msgspec.Struct, frozen=True):
    page_id: int
    route_pattern: str
    churn_30d: int
    frame_chain: str
    reason: str
    component: str = ""


class Impact(msgspec.Struct, frozen=True):
    pages: tuple[ImpactedPage, ...] = ()
    chain: tuple[str, ...] = ()
    rules: tuple[str, ...] = ()
    # Declared requires and depends, each Page's flag and setting reads, then conditioned actions.
    prerequisites: tuple[str, ...] = ()
    # Routes of affected Pages ranked below the top.
    more: tuple[str, ...] = ()
    # The shown Page each rule sits under, or "" for none: its Candidate Rules.
    rule_pages: tuple[str, ...] = ()


_WIDE_LIMIT = 1000
_DIRECT_MAX_HOPS = 16
_DIRECT_NODE_LIMIT = 8000
_BIZ_KINDS = frozenset({"render", "store", "operation", "api", "inner"})
# Each takes the summary limit and store._SEARCH_ONLY_JSON first.
_MATCH_ALL_SQL = (
    "SELECT node_id,kind,name,repo_id,rel_path,line,"
    "CASE WHEN kind='resolver' THEN coalesce(length(attrs),0) NOT BETWEEN 1 AND ? END "
    "FROM code_nodes WHERE kind NOT IN (SELECT value FROM json_each(?))"
)
_MATCH_NAME_SQL = (
    "SELECT node_id,kind,name,repo_id,rel_path,line,"
    "CASE WHEN kind='resolver' THEN coalesce(length(attrs),0) NOT BETWEEN 1 AND ? END "
    "FROM code_nodes WHERE kind NOT IN (SELECT value FROM json_each(?))"
    " AND name COLLATE NOCASE IN (SELECT value FROM json_each(?))"
)
_MATCH_PATH_SQL = (
    "SELECT node_id,kind,name,repo_id,rel_path,line,"
    "CASE WHEN kind='resolver' THEN coalesce(length(attrs),0) NOT BETWEEN 1 AND ? END "
    "FROM code_nodes WHERE kind NOT IN (SELECT value FROM json_each(?))"
    " AND rel_path IN (SELECT value FROM json_each(?))"
)
_MATCH_REPO_PATH_SQL = (
    "SELECT node_id,kind,name,repo_id,rel_path,line,"
    "CASE WHEN kind='resolver' THEN coalesce(length(attrs),0) NOT BETWEEN 1 AND ? END "
    "FROM code_nodes WHERE kind NOT IN (SELECT value FROM json_each(?))"
    " AND repo_id=? AND rel_path=?"
)
_BACKWARD_SQL = {
    False: (
        "SELECT e.src,e.dst,e.kind FROM code_edges e JOIN code_nodes d ON d.node_id=e.dst "
        "WHERE e.dst IN (SELECT value FROM json_each(?)) AND e.kind NOT IN ('call','event') "
        "AND (d.kind!='function' OR e.kind='inner')"
    ),
    True: (
        "SELECT e.src,e.dst,e.kind FROM code_edges e JOIN code_nodes d ON d.node_id=e.dst "
        "WHERE e.dst IN (SELECT value FROM json_each(?)) "
        "AND e.kind IN ('render','store','operation','api','inner') "
        "AND (d.kind!='function' OR e.kind='inner')"
    ),
}


def _label(kind: str, name: str) -> str:
    if kind == "guard":
        return describe_rule("", "guard", name)
    return declared_page_route(name) if kind == "route" else name


class _ImpactRun:
    def __init__(self, conn: sqlite3.Connection, targets: list[str], names: set[str]) -> None:
        self.conn, self.targets, self.names = conn, targets, names
        self.cur = conn.cursor()
        self.cur.row_factory = None
        self.targets_lower = {s.lower() for s in names}
        self.labels, self.anchors, self.reasons, self.annotated = (dict[int, str]() for _ in range(4))
        self.roots: dict[int, int] = {}
        # Each start node's earliest target, for ranked targets.
        self.order: dict[int, int] = {}
        self.first = {x.lower(): i for i, x in reversed(list(enumerate(targets)))}
        self.declarations: Counter[int] = Counter()
        self.primary, self.reachable = (dict[int, tuple[int, ...]]() for _ in range(2))
        self.notes: set[str] = set()
        self.near: dict[int, tuple[int, ...]] = {}
        self.start, self.components, self.operations, self.helpers = (set[int]() for _ in range(4))
        self.unavailable, self.endpoints, self.competing = (set[int]() for _ in range(3))
        self.graph, self.renders = (defaultdict[int, list[int]](list) for _ in range(2))

    def match_targets(self) -> None:
        definitions: dict[str, set[int]] = defaultdict(set)
        slash_targets = [x for x in self.targets if x.startswith("/")]
        path_names = [x for x in self.names if not x.startswith("/")]
        repo_paths = [x.split(":", 1) for x in path_names if ":" in x]
        plain_paths = [x for x in path_names if ":" not in x]
        matched_rows: list[tuple[int, str, str, str, str, int, int | None]] = []
        if self.targets_lower:
            if all(s.isascii() for s in self.targets_lower):
                matched_rows.extend(
                    self.cur.execute(
                        _MATCH_NAME_SQL,
                        (
                            store._MAX_SUMMARY,
                            store._SEARCH_ONLY_JSON,
                            msgspec.json.encode(sorted(self.targets_lower)).decode(),
                        ),
                    )
                )
            else:
                for row in self.cur.execute(_MATCH_ALL_SQL, (store._MAX_SUMMARY, store._SEARCH_ONLY_JSON)):
                    if row[2].lower() in self.targets_lower:
                        matched_rows.append(row)
        if plain_paths:
            matched_rows.extend(
                self.cur.execute(
                    _MATCH_PATH_SQL,
                    (store._MAX_SUMMARY, store._SEARCH_ONLY_JSON, msgspec.json.encode(plain_paths).decode()),
                )
            )
        for repo, rel in repo_paths:
            matched_rows.extend(
                self.cur.execute(
                    _MATCH_REPO_PATH_SQL, (store._MAX_SUMMARY, store._SEARCH_ONLY_JSON, repo, rel)
                )
            )
        if slash_targets:
            for node, name, prefix in self.cur.execute(
                """SELECT node_id,name,
                   CASE WHEN length(attrs) BETWEEN 1 AND ? THEN json_extract(attrs,'$.owner') END
                   FROM code_nodes WHERE kind='api'""",
                (store._MAX_SUMMARY,),
            ):
                if any(
                    endpoint_matches(name, x) or prefix and endpoint_matches(prefix, x) for x in slash_targets
                ):
                    self.endpoints.add(node)
                    self.start.add(node)
                    self.labels[node] = name
        seen: set[int] = set()
        for node, kind, name, repo, path, line_no, missing in matched_rows:
            if node in seen:
                continue
            seen.add(node)
            if missing:
                self.unavailable.add(node)
            self.labels[node] = _label(kind, name)
            if kind == "function":
                self.helpers.add(node)
                continue
            if kind == "component":
                self.components.add(node)
            elif kind == "operation":
                self.operations.add(node)
            low = name.lower()
            if low in self.targets_lower and kind in {"store", "value", "symbol", "component"}:
                definitions[low].add(node)
                self.anchors[node] = shown(f"{repo}:{path}:{line_no}")
            if low in self.targets_lower or path in self.names or f"{repo}:{path}" in self.names:
                self.start.add(node)
                keys = (low, path.lower(), f"{repo}:{path}".lower())
                self.order[node] = min(self.first.get(k, len(self.targets)) for k in keys)
        self.competing = {i for group in definitions.values() if len(group) > 1 for i in group}
        for node in self.competing:
            self.labels[node] += f" ({self.anchors[node]})"

    def hydrate(self, node_ids: set[int]) -> None:
        missing = node_ids - self.labels.keys()
        if not missing:
            return
        for node, kind, name, unavail in self.cur.execute(
            """SELECT node_id,kind,name,
               CASE WHEN kind='resolver' THEN coalesce(length(attrs),0) NOT BETWEEN 1 AND ? END
               FROM code_nodes WHERE node_id IN (SELECT value FROM json_each(?))""",
            (store._MAX_SUMMARY, store._ids(missing)),
        ):
            if unavail:
                self.unavailable.add(node)
            self.labels[node] = _label(kind, name)
            if kind == "function":
                self.helpers.add(node)
            elif kind == "component":
                self.components.add(node)
            elif kind == "operation":
                self.operations.add(node)

    def hydrate_all(self) -> None:
        for node, kind, name, unavail in self.cur.execute(
            "SELECT node_id,kind,name,"
            "CASE WHEN kind='resolver' THEN coalesce(length(attrs),0) NOT BETWEEN 1 AND ? END "
            "FROM code_nodes WHERE kind NOT IN (SELECT value FROM json_each(?))",
            (store._MAX_SUMMARY, store._SEARCH_ONLY_JSON),
        ):
            if unavail:
                self.unavailable.add(node)
            if node not in self.competing:
                self.labels[node] = _label(kind, name)
            if kind == "function":
                self.helpers.add(node)
            elif kind == "component":
                self.components.add(node)
            elif kind == "operation":
                self.operations.add(node)

    def prerequisites(self, pages: dict[int, str], declared: Sequence[tuple[Entry, str]]) -> tuple[str, ...]:
        near = self.near
        actions: list[tuple[tuple[bool, bool, int, int], str]] = []
        reads: dict[int, set[str]] = defaultdict(set)
        # Role and permission checks: route conditions and condition nodes.
        gates: dict[int, list[str]] = defaultdict(list)
        flags: set[str] = set()
        keys: set[str] = set()
        for node, kind, name, repo, path, line, attrs in self.cur.execute(
            """SELECT node_id,kind,name,repo_id,rel_path,line,attrs FROM code_nodes
            WHERE node_id IN (SELECT value FROM json_each(?)) ORDER BY node_id""",
            (store._ids(self.reachable.keys() | pages.keys()),),
        ):
            for effect in symbol.effects if node in pages and (symbol := store._safe_symbol(attrs)) else ():
                if effect.action == "renders" and access_check(effect.when):
                    anchor = shown(f"{repo}:{path}:{effect.line}")
                    gates[node].append(f"{describe_effect(effect)[0]} ({anchor})")
            if node not in self.reachable:
                continue
            if kind == "guard" and access_check(name):
                gates[node].append(f"{describe_rule('', 'guard', name)} ({shown(f'{repo}:{path}:{line}')})")
            keys.add(f"{repo}:{path}#{name}")
            if kind == "flag":
                flags.add(name)
                reads[node].add(name)
            symbol = store._safe_symbol(attrs)
            for effect in symbol.effects if symbol else ():
                if effect.action in {"reads", "writes"} and effect.subject != "?":
                    keys.add(effect.subject)
                    if effect.action == "reads":
                        reads[node].add(effect.subject)
                # The chain already shows each route's conditional renders.
                elif effect.when and (
                    effect.action == "event" or effect.action == "renders" and kind != "route"
                ):
                    rank = (
                        node not in near,
                        effect.action != "event",
                        len(near.get(node) or self.reachable[node]),
                    )
                    detail = f"{shown(name)} {describe_effect(effect)[0]}"
                    actions.append(
                        ((*rank, effect.line), f"{detail} ({shown(f'{repo}:{path}:{effect.line}')})")
                    )
        lines: list[str] = []
        for page, route in pages.items():
            seen = store._paths_from(self.graph, {page}, allowed=self.reachable.keys())
            names = sorted({x for n in seen for x in reads.get(n, ())})
            if names:
                lines.append(
                    f"{route} reads " + ", ".join(("flag " if x in flags else "") + shown(x) for x in names)
                )
            if gated := list(dict.fromkeys(x for n in seen for x in gates.get(n, ()))):
                lines.append(f"{route} gated by " + "; ".join(gated))
        # Follow requires and depends from what the Pages define, read or write, as Trace does.
        chosen: dict[int, tuple[Entry, str]] = {}
        while found := [
            (i, e)
            for i, e in enumerate(declared)
            if i not in chosen and e[0].fact.relation in {"requires", "depends"} and e[0].fact.subject in keys
        ]:
            for i, (entry, label) in found:
                chosen[i] = entry, label
                if label not in {CODE_LEAD, OBSERVED}:
                    keys.add(entry.fact.target)
        claims = [format_claim(entry, label) for entry, label in chosen.values()]
        return (*claims, *lines, *(line for _, line in sorted(dict.fromkeys(actions))))

    def format_chain(
        self, markers: Callable[..., str], pages: dict[int, str]
    ) -> tuple[tuple[str, ...], tuple[tuple[str, str], ...]]:
        included = store._ids(self.reachable)
        chain, rules, constraints = sorted(self.notes), list[tuple[tuple[bool, int], str, str]](), []
        # Conditions nearest a shown Page come first, so a full rules section keeps them.
        near = self.near = store._paths_from(self.graph, set(pages))

        def distance(node: int) -> tuple[bool, int]:
            return node not in near, len(near.get(node) or self.reachable[node])

        def page(node: int) -> str:
            return pages[near[node][0]] if node in near else ""

        direct: list[tuple[int, str]] = []
        matches: list[tuple[str, str]] = []
        for row in self.conn.execute(
            """SELECT n.* FROM code_nodes n
                WHERE n.kind!='function' AND n.node_id IN (SELECT value FROM json_each(?))
                ORDER BY n.node_id""",
            (included,),
        ):
            anchor = shown(f"{row['repo_id']}:{row['rel_path']}:{row['line']}")
            label = f"{row['kind']} {_label(row['kind'], row['name'])} ({anchor})"
            if row["kind"] == "api" and (endpoint := store._safe_symbol(row["attrs"])):
                label = store._api_label(endpoint, anchor)
                if row["node_id"] in self.endpoints:
                    chain.extend(store._api_callers(self.conn, row["node_id"], endpoint))
            if row["kind"] == "guard":
                rule = describe_rule("", "guard", row["name"])
                rules.append((distance(row["node_id"]), page(row["node_id"]), f"{rule} ({anchor})"))
                continue
            if row["kind"] in {"flag", "query_param", "storage_key"}:
                rules.append((distance(row["node_id"]), page(row["node_id"]), label))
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
        for node, repo, path, line, field, rule, value in self.conn.execute(
            """SELECT node_id,repo_id,rel_path,line,field,rule,value
            FROM schema_constraints JOIN code_nodes USING(node_id)
            WHERE node_id IN (SELECT value FROM json_each(?)) ORDER BY repo_id,rel_path,line,field,rule""",
            (included,),
        ):
            anchor = shown(f"{repo}:{path}:{line}")
            constraints.append((page(node), f"{describe_rule(field, rule, value)} ({anchor})"))
        # A shown Page's own route conditions, such as a role gate, lead its other rules.
        for node, repo, path, attrs in self.conn.execute(
            "SELECT node_id,repo_id,rel_path,attrs FROM code_nodes "
            "WHERE node_id IN (SELECT value FROM json_each(?))",
            (store._ids(pages),),
        ):
            for effect in symbol.effects if (symbol := store._safe_symbol(attrs)) else ():
                if effect.action == "renders" and effect.when:
                    anchor = shown(f"{repo}:{path}:{effect.line}")
                    rules.append(((False, 0), pages[node], f"{describe_effect(effect)[0]} ({anchor})"))
        # Field Constraints lead: they seed validation cases.
        return tuple(chain), (*constraints, *(r[1:] for r in sorted(rules, key=lambda r: r[0])))


def compute_impact(
    conn: sqlite3.Connection,
    cfg: WorkspaceConfig,
    target: str | list[str],
    top: int = 10,
    declared: Sequence[tuple[Entry, str]] = (),
    *,
    ranked: bool = False,
) -> Impact:
    """`ranked` targets list the most relevant first, and Pages reached from them rank higher."""
    if top < 1:
        raise ValueError("Expected a positive page limit")
    store.check_workspace(conn, cfg)
    targets = [target] if isinstance(target, str) else target
    # A route names its Page, never a row filed by its old name (test_named_id_route_joins_browser_knowledge).
    names = {
        x
        for x in targets
        for x in ((declared_page_route(x), normalize_route(x)) if x.startswith("/") else (x,))
    }
    t = _ImpactRun(conn, targets, names)
    t.match_targets()
    pages = conn.execute(
        "SELECT p.*,pn.node_id FROM pages p LEFT JOIN page_nodes pn USING(page_id)"
    ).fetchall()
    matched = bool(t.start) or any(p["route_pattern"] in names for p in pages)
    has_links = conn.execute("SELECT 1 FROM meta WHERE key GLOB 'source:links:*'").fetchone()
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
    if not matched:
        for fact in alias_links.values():
            t.notes.update(
                note for note, keys in fact.failed_aliases.items() if not t.targets_lower.isdisjoint(keys)
            )
        return Impact(chain=tuple(sorted(t.notes)))

    t.roots = {p["node_id"]: p["page_id"] for p in pages if p["route_pattern"] in names and p["node_id"]}
    # A record URL reaches its declared route through the Page, not by the route's written name.
    t.start.update(t.roots)
    edge_set: set[tuple[int, int, str]] = set()
    touched: set[int] = set(t.start)
    sources: set[int] = set(t.start)

    def fetch_forward(seeds: set[int], *, cap: int | None) -> list[tuple[int, int, str]] | None:
        visited = set(seeds)
        frontier = set(seeds)
        added: list[tuple[int, int, str]] = []
        for _ in range(7):
            if not frontier:
                break
            sources.update(frontier)
            nxt: set[int] = set()
            for src, dst, kind in t.cur.execute(
                """SELECT e.src,e.dst,e.kind FROM code_edges e
                   JOIN code_nodes d ON d.node_id=e.dst
                   WHERE e.src IN (SELECT value FROM json_each(?))
                     AND e.kind NOT IN ('call','event')
                     AND (d.kind!='function' OR e.kind='inner')""",
                (store._ids(frontier),),
            ):
                key = (src, dst, kind)
                if key not in edge_set:
                    edge_set.add(key)
                    added.append(key)
                touched.add(src)
                touched.add(dst)
                if dst not in visited:
                    visited.add(dst)
                    nxt.add(dst)
                if cap is not None and len(touched) > cap:
                    return None
            frontier = nxt
        return added

    def fetch_backward(seeds: set[int], *, business_only: bool, max_hops: int = 7) -> bool:
        visited = set(seeds)
        frontier = set(seeds)
        sql = _BACKWARD_SQL[business_only]
        for _ in range(max_hops):
            if not frontier:
                break
            nxt: set[int] = set()
            for src, dst, kind in t.cur.execute(sql, (store._ids(frontier),)):
                edge_set.add((src, dst, kind))
                touched.add(src)
                touched.add(dst)
                if src not in visited:
                    visited.add(src)
                    nxt.add(src)
                if len(touched) > _WIDE_LIMIT:
                    return False
            frontier = nxt
        return True

    ok = fetch_forward(t.start, cap=_WIDE_LIMIT) is not None
    if ok:
        biz_adj: dict[int, list[int]] = defaultdict(list)
        for s, d, k in edge_set:
            if k in _BIZ_KINDS:
                biz_adj[s].append(d)
        fwd_biz = set(store._paths_from(biz_adj, t.start)) - t.start
        ok = fetch_backward(t.start, business_only=False, max_hops=_DIRECT_MAX_HOPS + 1)
        if ok and fwd_biz:
            ok = fetch_backward(fwd_biz, business_only=True)

    full_scan = not ok
    raw_edges: list[tuple[int, int, str]]
    if full_scan:
        t.hydrate_all()
        raw_edges = [
            (src, dst, kind)
            for src, dst, kind in t.cur.execute("SELECT src,dst,kind FROM code_edges ORDER BY src,dst")
            if kind not in {"call", "event"} and (dst not in t.helpers or kind == "inner")
        ]
        if has_links:
            adj: dict[int, list[int]] = defaultdict(list)
            for src, dst, _ in raw_edges:
                adj[src].append(dst)
            sources = set()
            pending = t.start | {p["node_id"] for p in pages if p["node_id"]}
            for _ in range(_DIRECT_MAX_HOPS + 1):
                if not pending:
                    break
                sources.update(pending)
                pending = {dst for src in pending for dst in adj.get(src, ())} - sources
            sources.update(t.operations)
    else:
        if has_links:
            page_roots = {p["node_id"] for p in pages if p["node_id"]} & touched
            if page_roots:
                raw_adj: dict[int, list[int]] = defaultdict(list)
                for src, dst, _ in edge_set:
                    raw_adj[src].append(dst)
                pending = set(page_roots)
                seen_pages = set(page_roots)
                for _ in range(_DIRECT_MAX_HOPS + 1):
                    if not pending:
                        break
                    sources.update(pending)
                    nxt_p = {dst for src in pending for dst in raw_adj.get(src, ())} - seen_pages
                    seen_pages.update(nxt_p)
                    pending = nxt_p
            if t.start:
                op_srcs = {
                    r[0]
                    for r in t.cur.execute(
                        """SELECT DISTINCT src FROM code_edges
                           WHERE dst IN (SELECT value FROM json_each(?)) AND kind='resolver'""",
                        (store._ids(t.start),),
                    )
                }
                sources.update(op_srcs)
                touched.update(op_srcs)
        t.hydrate(touched)
        raw_edges = sorted(edge_set)

    links: dict[int, store._Links] = dict(alias_links)
    selected: dict[int, set[int]] = {}
    rejected: set[int] = set()
    warnings: dict[int, set[str]] = defaultdict(set)

    def apply_links(items: dict[int, store._Links]) -> None:
        if not full_scan:
            res_targets = {dst for fact in items.values() for g in fact.resolvers.values() for dst in g}
            if res_targets:
                t.hydrate(res_targets)
        for key, fact in items.items():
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

    if alias_links:
        apply_links(alias_links)
    if has_links:
        todo = sources - links.keys()
        if todo:
            fetched = store._load_links(conn, todo)
            links.update(fetched)
            apply_links(fetched)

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

    def index_edges(rows: list[tuple[int, int, str]], *, resort: bool = False) -> None:
        dirty: set[int] = set()
        for src, dst, kind in rows:
            if kind in {"call", "event"} or (dst in t.helpers and kind != "inner"):
                continue
            if kind == "resolver" and src in selected and dst not in selected[src]:
                continue
            t.graph[src].append(dst)
            rev_graph[dst].append(src)
            if resort:
                dirty.add(src)
            if kind == "render" and (src not in links or dst not in links[src].tentative):
                t.renders[src].append(dst)
            if kind in _BIZ_KINDS:
                business[src].append(dst)
                if src not in t.start:
                    rev_business[dst].append(src)
        for src in dirty:
            t.graph[src].sort()

    index_edges(raw_edges)
    overflow: set[int] = set()
    direct_overflow: set[int] = set()
    forward = store._paths_from(business, t.start, overflow=overflow)
    t.primary = store._paths_from(t.renders, set(t.roots), overflow=overflow)
    t.declarations = Counter(t.roots.values())
    rev_start = store._paths_from(
        rev_graph,
        t.start,
        overflow=direct_overflow,
        max_hops=_DIRECT_MAX_HOPS,
        node_limit=_DIRECT_NODE_LIMIT,
    )
    shared_targets = set(forward) - t.start
    rev_forward = store._paths_from(rev_business, shared_targets, overflow=overflow) if shared_targets else {}
    rev_start_keys = set(rev_start)
    rev_forward_keys = set(rev_forward)
    shared = {
        p["node_id"]: store._paths_from(business, {p["node_id"]}, allowed=rev_forward_keys, overflow=overflow)
        for p in pages
        if p["node_id"] in rev_forward
    }
    consumers = Counter(
        node for _, node in {(p["page_id"], n) for p in pages for n in shared.get(p["node_id"], {})}
    )
    found = []
    for i, p in enumerate(pages):
        root = p["node_id"]
        paths = (
            store._paths_from(
                t.graph,
                {root},
                allowed=rev_start_keys,
                overflow=direct_overflow,
                max_hops=_DIRECT_MAX_HOPS,
            )
            if root in rev_start
            else {}
        )
        hits = t.start & paths.keys()
        choices = [(1, len(paths[hit]) - 1, paths[hit], hit) for hit in hits]
        if p["route_pattern"] in names:
            choices.append((0, 0, (root,) if root else (), root))
        for hit, path_to in shared.get(root, {}).items():
            if hit in forward and consumers[hit] < 5 and len(path_to) + len(forward[hit]) <= 8:
                choices.append((2, len(path_to) + len(forward[hit]) - 2, path_to, hit))
        if choices:
            tier, length, steps, via = min(choices)
            # A Page reaching more of the leading ranked targets comes first.
            score = -sum(1 / (1 + o) for o in {t.order[h] for h in hits if h in t.order}) if ranked else 0
            found.append((tier, score, length, -p["churn_30d"], p["route_pattern"], i, steps, via))
    chosen: list[sqlite3.Row] = []
    related, relevant = set(t.start), set(t.start)
    more: list[str] = []
    for tier, _, _, _, route, i, steps, via in sorted(found):
        page = pages[i]
        if len(chosen) == top:
            if page["page_id"] not in t.reasons:
                more.append(route)
            continue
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
    if not full_scan and (extra_related := related - t.start):
        added = fetch_forward(extra_related, cap=None)
        if added:
            t.hydrate({n for s, d, _ in added for n in (s, d)})
            if has_links:
                todo = sources - links.keys()
                if todo:
                    fetched = store._load_links(conn, todo)
                    links.update(fetched)
                    apply_links(fetched)
                    has_markers = bool(t.competing or any(f.wrapped or f.tentative for f in links.values()))
            index_edges(sorted(added), resort=True)
    t.reachable = store._paths_from(t.graph, related, overflow=overflow)
    relevant.update(t.reachable)
    t.notes.update(note for n in relevant for note in warnings.get(n, set()))
    if rejected:
        t.notes.add(store._UNVERIFIED)
    if -1 in direct_overflow:
        t.notes.add(f"partial: reverse search stopped at {_DIRECT_NODE_LIMIT} nodes. Check source.")
    elif direct_overflow:
        t.notes.add(f"partial: paths deeper than {_DIRECT_MAX_HOPS} links not checked. Check source.")
    if overflow:
        t.notes.add("partial: paths deeper than 6 links not checked. Check source.")
    shown_pages = {p["node_id"]: p["route_pattern"] for p in chosen if p["node_id"]}
    chain, rules = t.format_chain(markers, shown_pages)
    prerequisites = t.prerequisites(shown_pages, declared)
    components = dict(
        conn.execute(
            """SELECT pn.page_id, min(n.repo_id || ':' || n.rel_path || ':' || n.line) FROM page_nodes pn
               JOIN code_edges e ON e.src=pn.node_id AND e.kind='render' JOIN code_nodes n ON n.node_id=e.dst
               WHERE pn.page_id IN (SELECT value FROM json_each(?)) GROUP BY pn.page_id""",
            (store._ids(p["page_id"] for p in chosen),),
        )
    )
    impacted = tuple(
        ImpactedPage(
            p["page_id"],
            p["route_pattern"],
            p["churn_30d"],
            p["frame_chain"] or "",
            t.reasons[p["page_id"]],
            shown(components[p["page_id"]]) if p["page_id"] in components else "",
        )
        for p in chosen
    )
    return Impact(
        impacted,
        chain,
        tuple(line for _, line in rules),
        prerequisites,
        tuple(dict.fromkeys(more)),
        tuple(route for route, _ in rules),
    )
