"""Read-only evidence for one behavior. Never derive intent from an implementation."""

import re
import sqlite3
import time
from collections import defaultdict
from graphlib import CycleError, TopologicalSorter

from dokimos.codemap.graph import FOCUS, FORWARD, Graph, Node, Partial, ids
from dokimos.codemap.impact import api_callers, api_label
from dokimos.codemap.search import find, note_unavailable, route, shown_pattern
from dokimos.codemap.search import shown as safe
from dokimos.core.config import WorkspaceConfig
from dokimos.core.endpoints import matches as endpoint_matches
from dokimos.core.models import Effect
from dokimos.core.sanitize import evidence_text, fence
from dokimos.store.evidence import PRIVATE, Entry, check_label, fingerprint
from dokimos.store.findings import normalize_route


def title(node: Node) -> str:
    if node.item.kind not in {"api", "route"}:
        return safe(node.item.name)
    return shown_pattern(normalize_route(node.item.name.partition(" ")[0]))


def rules(node: Node) -> list[str]:
    result = []
    for field, kind, value in node.item.rules:
        if kind in {"guard_branch", "authorize"}:
            result.append("guard present" if kind == "guard_branch" else "authorization required")
        elif kind in {"required", "optional"} and value in {
            "",
            "true",
            "false",
            "String",
            "Int",
            "Boolean",
            "Float",
            "ID",
        }:
            result.append(f"{safe(field)} {kind}")
        elif kind in {"min", "max"} and re.fullmatch(r"-?\d{1,4}", value):
            result.append(f"{safe(field)} {kind} {value}")
        elif (
            kind == "enum"
            and len(value) <= 120
            and re.fullmatch(r"[A-Za-z_]\w*(?:\|[A-Za-z_]\w*)*", value, re.ASCII)
            and not PRIVATE.search(value)
        ):
            result.append(f"{safe(field)} enum {value}")
        else:
            result.append(f"{safe(field)} constraint, check owner")
    return result


def describe(effect: Effect) -> str:
    if effect.action not in {
        "event",
        "transition",
        "calls",
        "sets",
        "reads",
        "writes",
        "renders",
        "binds",
        "displays",
        "requests",
        "handles",
        "throws",
        "returns",
    }:
        raise ValueError("Invalid effect")
    detail = " ".join(filter(None, [effect.action, effect.subject, effect.value]))
    if effect.when:
        detail += " if " + effect.when
    if PRIVATE.search(detail) or not re.fullmatch(r"[\w .?!,()/&|<>=-]{1,520}", detail):
        return "condition or effect withheld"
    return detail


def claim(entry: Entry, label: str) -> str:
    f = entry.fact
    scope = "/".join(filter(None, [f.scope, f.role, f.build]))
    bound = f" {f.bound}" if f.bound is not None else ""
    cond = " if " + f.when.render() if f.when else ""
    return (
        f"{label} [{entry.spec.id} {scope}] {safe(f.subject)} {f.relation} {f.target}{bound}{cond}"
        f" because {f.reason} ({safe((entry.spec.source_repo or entry.spec.repo) + ':' + f.source)}:{f.line})"
    )


def memories(g: Graph, path: str) -> list[str]:
    row = g.conn.execute("SELECT page_id FROM pages WHERE route_pattern=?", (path,)).fetchone()
    if not row:
        return []
    names = [
        safe(r[0])
        for r in g.conn.execute(
            "SELECT intent FROM locator_cache WHERE page_id=? ORDER BY intent LIMIT 9", (row[0],)
        )
    ]
    macros = g.conn.execute("SELECT target_page_id,name FROM nav_macros ORDER BY name LIMIT 2001").fetchall()
    if len(macros) > 2000 or len(names) > 8:
        g.gaps.add("Page hints truncated.")
    names.extend(safe(name) for page, name in macros[:2000] if page == row[0])
    return ["Page memory, effects unknown: " + ", ".join(names[:8])] if names else []


def substitute(text: str, args: dict[str, str]) -> str:
    if not args:
        return text
    # Never substitute a member name or a literal setting key.
    return re.sub(r"\w+\([\w.]*\)|(?<![\w.])\w+(?![\w(])", lambda m: args.get(m[0], m[0]), text)


def paths(g: Graph, selected: set[int]) -> dict[int, set[tuple[str, tuple[str, ...]]]]:
    """Carry alternative caller guards and positional inputs separately, without unrolling cycles."""
    contexts: dict[int, set[tuple[str, tuple[str, ...]]]] = defaultdict(set)
    sorter: TopologicalSorter[int] = TopologicalSorter()
    calls: dict[int, list[tuple[int, Effect]]] = defaultdict(list)
    for src in selected:
        owner = g.nodes[src]
        g.check()
        effects: dict[tuple[str, str], list[Effect]] = defaultdict(list)
        for effect in owner.item.effects:
            if effect.action == "event":
                effects["event", effect.value].append(effect)
            elif effect.action == "calls":
                effects["call", "" if src in g.jumps else effect.subject].append(effect)
            elif effect.action == "renders":
                effects["render", effect.subject].append(effect)
        for kind, dest in g.out[src]:
            if dest not in selected or kind not in {"event", "call", "render"}:
                continue
            child = g.nodes[dest]
            if owner.item.ambiguous or (src, kind, dest) in g.tentative:
                contexts[dest].add(("", ()))
                continue
            matched = effects.get((kind, "" if src in g.jumps else child.item.name))
            if matched:
                sorter.add(dest, src)
                calls[src].extend((dest, e) for e in matched)
            else:
                # Routes have no call effect. Keep the direct path alongside conditional callers.
                contexts[dest].add(("", ()))
    try:
        sorter.prepare()
    except CycleError:
        g.gaps.add("Cyclic dependencies. Check independent support.")
    while sorter.is_active():
        for src in sorter.get_ready():
            sorter.done(src)
            owner = g.nodes[src]
            for guard, values in contexts[src] or {("", ())}:
                args = dict(zip(owner.item.parameters, values, strict=False))
                g.check()
                for dst, e in calls[src]:
                    when = substitute(e.when, args)
                    event = e.subject if e.action == "event" else ""
                    chain = " && ".join(filter(None, (guard, when, event)))
                    actual = (
                        tuple(substitute(v, args) for v in e.value.split(", "))
                        if e.action == "calls" and e.value
                        else ()
                    )
                    if len(chain) > 300 or any(len(v) > 160 for v in actual) or len(contexts[dst]) >= 32:
                        g.gaps.add(
                            "partial: additional caller conditions unknown at " + safe(g.nodes[dst].site)
                        )
                        continue
                    contexts[dst].add((chain, actual))
            g.check()
    return contexts


class Explanation:
    def __init__(self, g: Graph):
        self.g = g
        self.head: list[str] = []
        self.facts: list[str] = []
        self.proof: list[str] = []
        self.sites: set[str] = set()
        self.wrappers: set[int] = set()
        self.keys: set[str] = set()
        self.nodes: set[int] = set()
        self.refs: set[str] = set()
        self.contexts: dict[int, set[tuple[str, tuple[str, ...]]]] = {}
        self.focus: int | None = None
        self.field_owner: int | None = None
        self.callers: set[int] = set()
        self.caller_events: dict[str, bool] = {}
        self.selection_setters: set[tuple[int, str]] = set()
        self.highlights: dict[str, str] = {}
        self.events = False
        self.expected = False

    def include(self, root: int, focus: int | None = None, reachable: set[int] | None = None) -> None:
        g = self.g
        origin = g.nodes[root]
        self.head.append(f"Saved {title(origin)} ({safe(origin.site)}), parent coverage unchecked")
        if focus is not None:
            self.focus = self.field_owner = focus
            target = g.nodes[focus]
            self.head.append(f"Focus {safe(target.key)} ({safe(target.site)})")
            # Keep all route-to-focus parents, never other consumers of a shared child.
            parents = {focus}
            pending = [focus]
            if reachable is None:
                reachable = g.focus_paths(root, {focus}, g.raw(FORWARD, {root}, 65))
            if focus not in reachable:
                raise Partial("unverified route to focus")
            g.kept = self.head.copy()
            note_unavailable(g, reachable)
            g.stage = "focus dependencies"
            for k in pending:
                for _, parent in g.parents[k]:
                    if parent in reachable and parent not in parents:
                        parents.add(parent)
                        pending.append(parent)
            # The panel and its callers are verified before any potentially wide dependency walk.
            self.nodes.update(parents)
            # Remote prerequisite editors add their own wrappers later. Keep them out of caller priority.
            self.callers = parents - {focus}
            self.wrappers = self.callers.copy()
            self.keep_local()
            descendants = g.walk({focus})
            self.nodes.update(descendants)
            self.wrappers.difference_update(descendants)
            # Choose the display before adding parent inputs or remote editors.
            if not any(e.action == "displays" for e in target.item.effects):
                self.field_owner = min(
                    (
                        n
                        for n in descendants - self.callers
                        if not g.nodes[n].item.ambiguous
                        and any(e.action == "displays" for e in g.nodes[n].item.effects)
                    ),
                    key=lambda n: g.nodes[n].key,
                    default=None,
                )
                if self.field_owner is not None:
                    self.keep_local()
            g.stage = "parent inputs and handlers"
            self.parent_inputs()
        else:
            self.nodes.update(g.walk({root}))
            self.head.extend(memories(g, origin.item.name))
        self.refs.add(self.citation(g.nodes[focus] if focus is not None else origin))

    def parent_inputs(self) -> None:
        """Only expand parent dependencies feeding a selected render, including props."""
        g = self.g
        selected = {g.nodes[i].item.name for i in self.nodes}
        uses = set()
        for n in self.nodes:
            for e in g.nodes[n].item.effects:
                if n not in self.wrappers or e.action == "renders" and e.subject in selected:
                    uses.update(re.findall(r"\w+", " ".join((e.subject, e.value, e.when, e.binding))))
        feeds_by_name: dict[str, set[str]] = defaultdict(set)
        for src in self.wrappers:
            for e in g.nodes[src].item.effects:
                if e.action == "binds" or e.action == "calls" and e.binding:
                    feeds_by_name[e.subject if e.action == "binds" else e.binding].update(
                        re.findall(r"\w+", e.value + " " + e.when)
                    )
        pending = list(uses)
        for name in pending:
            more = feeds_by_name.get(name, set()) - uses
            pending.extend(more)
            uses.update(more)
        g.check()
        setters = {"set" + v[:1].upper() + v[1:] for v in uses}
        handlers = {n for src in self.wrappers for kind, n in g.out[src] if kind == "event"}
        g.get(handlers)
        note_unavailable(g, handlers)
        feeds = set()
        for src in self.wrappers:
            owners = g.nodes[src].item.effects
            names = set()
            for effect in owners:
                if effect.binding in uses or effect.subject in uses:
                    names.add(effect.subject)
                    if effect.action in {"calls", "requests"} and effect.binding:
                        self.facts.append(
                            f"Possible input {safe(effect.binding)} from {describe(effect)} "
                            f"({safe(g.nodes[src].repo + ':' + g.nodes[src].path)}:{effect.line})"
                        )
            for kind, n in g.out[src]:
                item = g.nodes[n].item
                if kind == "event":
                    for e in item.effects:
                        if e.action == "sets" and e.subject in setters:
                            self.selection_setters.add((n, e.subject))
                            feeds.add(n)
                elif kind in {"call", "store", "api", "operation"} and n not in self.nodes:
                    if names.intersection([item.name, *item.aliases]):
                        feeds.add(n)
                    else:
                        g.gaps.add("Other parent calls excluded. Check bindings if needed.")
        self.nodes.update(g.walk(feeds))

    def consumers(self, starts: set[int]) -> dict[int, str]:
        """Keep behavior through the nearest component, then only its path to the page."""
        g = self.g
        ancestors = g.walk(starts, reverse=True)
        owners = set(starts)
        pending = list(owners)
        for n in pending:
            if g.nodes[n].item.kind in {"component", "route"}:
                continue
            for _, src in g.parents[n]:
                if src in ancestors and src not in owners:
                    owners.add(src)
                    pending.append(src)
        self.wrappers.update(ancestors - owners - self.nodes)
        # When an editor is itself a parent, retain its actions without pulling in sibling views.
        related = {n for owner in owners for kind, n in g.out[owner] if kind != "render"}
        expanded = owners | g.walk(related)
        self.wrappers.difference_update(expanded)
        self.nodes.update(ancestors | expanded)
        note_unavailable(g, ancestors | expanded)
        return g.roots(ancestors)

    def citation(self, node: Node) -> str:
        return self.g.generation[:12] + "." + node.item.kind + ":" + safe(node.key)

    def expand(self) -> None:
        g = self.g
        seen: set[int] = set()
        settings: set[str] = set()
        seen_records: set[str] = set()
        dependencies: TopologicalSorter[str] = TopologicalSorter()
        while True:
            g.check()
            for k in self.nodes - seen:
                node = g.nodes[k]
                self.sites.add(node.key)
                self.keys.update(
                    e.subject
                    for e in node.item.effects
                    if e.action in {"reads", "writes"} and e.subject != "?"
                )
            seen.update(self.nodes)
            for entry, label in g.entries:
                f = entry.fact
                if entry.spec.id in seen_records or f.subject not in self.sites | self.keys:
                    continue
                seen_records.add(entry.spec.id)
                if label == "expected":
                    self.expected = True
                self.facts.append(claim(entry, label))
                self.proof.append(claim(entry, label))
                if label not in {"unverified lead", "observed"}:
                    if f.when:
                        self.keys.update(f.when.keys())
                    if f.relation in {"requires", "depends", "precedes", "maps"}:
                        self.keys.add(f.target)
                        dependencies.add(f.subject, f.target)
            todo = self.keys - settings
            if not todo and seen == self.nodes:
                break
            settings.update(todo)
            g.stage = "setting prerequisites"
            if len(settings) > 256:
                raise Partial(f"settings {len(settings)} > 256")
            for key in sorted(todo):
                g.stage = "prerequisite " + safe(key)
                g.check()
                links = g.setting(key)
                writers = {i for i, op in links if op == "writes"}
                if len(writers) > 1:
                    g.gaps.add("Multiple possible writers for " + safe(key))
                if not links:
                    g.gaps.add(
                        "No recognized setting access for "
                        + safe(key)
                        + ". Check a component or configured declaration."
                    )
                elif not writers:
                    g.gaps.add("No indexed writer for " + safe(key))
                elif not any(op == "reads" for _, op in links):
                    g.gaps.add("No indexed reader for " + safe(key))
                if not writers:
                    continue
                g.stage = "editor for " + safe(key)
                editors = self.consumers(writers)
                if writers and not editors:
                    g.gaps.add("No mapped editor for " + safe(key))
                for idx, path in sorted(editors.items(), key=lambda pair: pair[1]):
                    self.facts.append(
                        f"Possible editor {safe(normalize_route(path))} for {safe(key)} "
                        f"({safe(g.nodes[idx].site)})"
                    )
        try:
            dependencies.prepare()
        except CycleError:
            g.gaps.add("Circular prerequisite. Independent support missing.")
        if not self.expected:
            g.gaps.add("No reviewed expectation in scope.")
        g.stage = "conflict checks"

    def keep_local(self) -> None:
        """Save cited local effects before further expansion can exhaust the shared budget."""
        g = self.g
        local = Explanation(g)
        local.focus = self.focus
        local.field_owner = self.field_owner
        local.callers = self.callers
        local.selection_setters = self.selection_setters
        local.nodes = self.nodes
        local.wrappers = self.wrappers
        local.contexts = paths(g, self.nodes)
        core = self.callers | {n for n, _ in self.selection_setters}
        core.update(n for n in (self.focus, self.field_owner) if n is not None)
        ordered = sorted(self.nodes, key=lambda n: (n not in core, n != self.focus, g.nodes[n].key))
        omitted = 0
        for i, k in enumerate(ordered):
            if len(local.facts) >= 40 and k not in core:
                omitted = len(ordered) - i
                break
            g.check()
            local.explain_node(g.nodes[k])

        # The editor may render the same panel under a different condition.
        self.highlights.update(local.highlights)
        facts = local.prioritize(local.facts)
        kept = self.head[:3]
        if len(facts) > 12 or omitted:
            kept.append(
                f"partial: {max(0, len(facts) - 12)} local facts omitted. {omitted} definitions unchecked."
            )
        g.kept = kept + facts[:12]

    def prioritize(self, facts: list[str]) -> list[str]:
        """Keep caller clicks ahead of panel actions such as closing the panel."""
        first = sorted(self.caller_events, key=self.caller_events.__getitem__, reverse=True)[:4]
        first.extend(line for line in self.highlights.values() if line in facts)
        return list(dict.fromkeys(first + facts))

    def render(self) -> list[str]:
        g = self.g
        note_unavailable(g, self.nodes)
        if self.nodes and (
            self.keys
            or g.entries
            or any(e.action in {"reads", "writes"} for k in self.nodes for e in g.nodes[k].item.effects)
        ):
            self.keep_local()
        self.expand()
        conflicts: dict[tuple[str, ...], set[str]] = defaultdict(set)
        for entry, label in g.entries:
            f = entry.fact
            if f.subject not in self.keys | self.sites or label == "unverified lead":
                continue
            family = "access" if f.relation in {"allows", "denies"} else f.relation
            if family not in {"access", "minimum", "maximum"}:
                continue
            group = conflicts[f.subject, f.target, f.scope, f.role, f.build, family]
            group.add(f.relation if family == "access" else str(f.bound))
            if f.bound is not None:
                for idx in self.nodes:
                    g.check()
                    owner = g.nodes[idx]
                    if owner.key != f.subject and not any(
                        e.action in {"reads", "writes"} and e.subject == f.subject for e in owner.item.effects
                    ):
                        continue
                    for field, rule, value in owner.item.rules:
                        if field == f.target and rule == family[:3] and value.isdecimal():
                            group.add(value)
                    operator = ">=" if family == "minimum" else "<="
                    for e in owner.item.effects:
                        group.update(
                            re.findall(
                                r"(?<![\w.])" + re.escape(f.target) + r"\s*" + operator + r"\s*(\d+)\b",
                                e.when,
                            )
                        )
        for (subject, target, *_), values in conflicts.items():
            if len(values) > 1:
                g.gaps.add(
                    f"Potential conflict for {safe(subject)} {safe(target)}. Compare scope and conditions."
                )
        if any("declared," in line for line in self.facts):
            g.gaps.add("Check declarations against implementation for conflicts.")
        g.check()
        if self.nodes:
            for repo, path in g.conn.execute(
                """SELECT DISTINCT w.repo_id,w.rel_path FROM code_nodes n
                JOIN code_nodes w ON w.repo_id=n.repo_id AND w.rel_path=n.rel_path AND w.kind='unresolved'
                WHERE n.node_id IN (SELECT value FROM json_each(?)) LIMIT 9""",
                (ids(self.nodes),),
            ):
                g.gaps.add("Unresolved file reference at " + safe(repo + ":" + path))
        g.stage = "caller conditions"
        self.contexts = paths(g, self.nodes)
        g.stage = "evidence"
        for k in sorted(self.nodes, key=lambda i: (g.nodes[i].key, g.nodes[i].item.kind)):
            g.check()
            self.explain_node(g.nodes[k])
        if any(src in self.nodes and dst in self.nodes for src, _, dst in g.tentative):
            g.gaps.add("Name-only binding. Check before relying on it.")
        if not self.events:
            g.gaps.add("Event wiring unverified.")
        if g.jumps:
            self.head.append("Forwarding calls grouped. Expand proof for all definitions.")
        summary = [
            f"Indexed evidence, {len(self.nodes)} definitions. Static links do not prove runtime effects."
        ]
        if self.refs and g.generation and "[withheld]" not in sorted(self.refs)[0]:
            summary.append("Proof --cite " + sorted(self.refs)[0])
        g.check()

        def priority(line: str) -> int:
            if line.startswith(("expected ", "declared", "observed ")):
                return 0
            if line.startswith(("Component ", "Candidate ", "Guard present")):
                return 3
            return 1 if " if " in line or "event " in line else 2

        facts = sorted(dict.fromkeys(self.facts), key=priority)
        return self.head + summary + (self.prioritize(facts) if self.focus is not None else facts)

    def explain_node(self, node: Node) -> None:
        g = self.g
        item = node.item
        site = safe(node.site)
        name = title(node)
        defn = f"{item.kind} {name} ({site})"
        self.proof.append(defn)
        if node.id in g.unavailable:
            return
        if item.kind == "api" and len([e for e in item.effects if e.action == "handles"]) != 1:
            g.gaps.add(f"Endpoint {name} method or action ambiguous. Check owner.")
        note_unavailable(g, g.alternatives[node.id])
        for candidate in g.alternatives[node.id]:
            g.gaps.add("Possible definition " + safe(g.nodes[candidate].key))
        for label, location in g.wrapped[node.id]:
            g.gaps.add(label + " at " + safe(location))
        for msg in g.unmatched[node.id]:
            g.gaps.add(f"{msg} at {site}")
        for kind, idx in g.out[node.id]:
            if idx in self.nodes:
                other = g.nodes[idx]
                self.proof.append(f"  {safe(kind)} → {title(other)} ({safe(other.site)})")
        for kind, ref in item.refs:
            if kind == "guard":
                self.facts.append(f"Guard present ({site})")
            elif kind in {"storage_key", "query_param", "flag"}:
                self.facts.append(f"{kind} {safe(ref)} ({site})")
        if item.ambiguous:
            g.gaps.add("Rules withheld for merged definitions at " + site)
            return
        if node.id not in self.wrappers:
            for line_no, called in item.clients:
                self.facts.append(
                    f"{name} calls {safe(called)} ({safe(node.repo + ':' + node.path)}:{line_no})"
                )
        details = rules(node)
        for effect in item.effects:
            if node.id in self.wrappers:
                if effect.action in {"requests", "calls", "displays", "writes"}:
                    continue
                if effect.action == "renders" and not any(
                    n in self.nodes and g.nodes[n].item.name == effect.subject for _, n in g.out[node.id]
                ):
                    continue
            self.events |= effect.action == "event"
            line = f"{name} {describe(effect)} ({safe(node.repo + ':' + node.path)}:{effect.line})"
            if effect.action == "event" and node.id in self.callers:
                self.caller_events[line] = effect.subject.endswith(".onClick")
            self.proof.append(line)
            if "?" in line.replace("??", ""):
                g.gaps.add("Unsupported expression at " + site)
            if effect.action == "calls" and not effect.when:
                continue
            if effect.action == "renders" and not effect.when:
                continue
            variants = []
            if effect.action in {"sets", "writes", "returns", "throws", "requests", "displays", "reads"}:
                for guard, values in sorted(self.contexts.get(node.id, ())):
                    args = dict(zip(item.parameters, values, strict=False))
                    when = " && ".join(filter(None, (guard, substitute(effect.when, args))))
                    value = (
                        substitute(effect.value, args)
                        if effect.action in {"writes", "sets"}
                        else effect.value
                    )
                    subject = (
                        substitute(effect.subject, args)
                        if effect.action in {"returns", "displays"}
                        else effect.subject
                    )
                    if (when, value, subject) == (effect.when, effect.value, effect.subject):
                        variants.append(line)
                    else:
                        bound = Effect(effect.line, effect.action, subject, value, when)
                        at = safe(node.repo + ":" + node.path) + ":" + str(effect.line)
                        variants.append(f"Via caller {name} {describe(bound)} ({at})")
            if variants:
                self.facts.extend(variants)
                self.proof.extend(v for v in variants if v != line)
            else:
                self.facts.append(line)
            if (
                effect.action == "displays"
                and node.id == self.field_owner
                or node.id == self.focus
                and effect.action in {"returns", "throws"}
                and effect.when
                or effect.action == "renders"
                and node.id in self.callers
                and self.focus is not None
                and effect.subject == g.nodes[self.focus].item.name
                or effect.action == "sets"
                and (node.id, effect.subject) in self.selection_setters
            ):
                self.highlights.setdefault(effect.action, variants[0] if variants else line)
            if any("?" in v.replace("??", "") for v in variants):
                g.gaps.add("Unsupported expression at " + site)
        if (
            node.id not in self.wrappers
            and any(e.action == "requests" for e in item.effects)
            and not any(e.action == "sets" and "===" in e.when and ".key" in e.when for e in item.effects)
        ):
            g.gaps.add("Response ordering unverified at " + site)
        if item.kind == "component" and not any(e.action == "renders" and e.when for e in item.effects):
            self.facts.append(f"Component {name} ({site})")
        for rule in details:
            self.proof.append("  " + rule)
            self.facts.append(f"{name} {rule} ({site})")
        if (
            item.kind
            in {"operation", "fragment", "handler", "resolver", "validator", "input", "api", "store"}
            and not details
        ):
            self.facts.append("Candidate " + defn)


def choices(g: Graph, keys: set[int]) -> list[str]:
    g.get(keys, headers=True)
    return sorted(
        {g.nodes[i].item.kind + ":" + safe(g.nodes[i].key) for i in keys if g.nodes[i].item.kind in FOCUS}
    )[:5]


def candidates_for(g: Graph, focus: str, probe: set[int]) -> set[int]:
    if len(probe) <= 64:
        g.get(probe, headers=True)
        options = probe
    elif "#" in focus:
        kind, _, key = focus.partition(":")
        options = g.named(key if kind in FOCUS and ":" in key.partition("#")[0] else focus)
        g.get(options, headers=True)
    else:
        if re.fullmatch(r"[A-Za-z0-9]+", focus):
            rows = g.conn.execute(
                """
                SELECT n.node_id FROM code_fts JOIN code_nodes n ON n.node_id=code_fts.rowid
                WHERE code_fts MATCH ? AND n.name=? AND n.kind IN
                ('component','store','operation','fragment','symbol','function') LIMIT 101""",
                (f'name:"{focus}"', focus),
            )
        else:
            # Punctuation and Unicode names may not produce a searchable token.
            rows = g.conn.execute(
                """
                SELECT node_id FROM code_nodes WHERE name=? AND kind IN
                ('component','store','operation','fragment','symbol','function') LIMIT 101""",
                (focus,),
            )
        options = {row[0] for row in rows}
        if len(options) > 100:
            raise Partial("more than 100 names. Qualify the definition")
        g.get(options, headers=True)
    return {
        i
        for i in options
        if g.nodes[i].item.kind in FOCUS
        and focus in {g.nodes[i].item.name, g.nodes[i].key, g.nodes[i].item.kind + ":" + g.nodes[i].key}
    }


def lookup(g: Graph, target: str, focus: str | None = None, phrase: bool = False) -> tuple[list[str], bool]:
    report = Explanation(g)
    if phrase:
        g.stage = "phrase search"
        match, candidates = find(g, target)
        if not match:
            return candidates, True
        report.include(*match)
        report.head.append("Name-based selection. Weaker matches omitted.")
    elif re.fullmatch(r"[A-Za-z_$][\w.$]*", target):
        return [
            "Trace expects a route beginning with /. For a symbol use find -- NAME or impact -- NAME.",
            "To follow a definition on a known route, use trace --focus NAME -- /route.",
        ], True
    else:
        roots, notes = route(g, target)
        if not roots and not focus:
            lines: list[str] = []
            for idx, name in g.conn.execute(
                "SELECT node_id,name FROM code_nodes WHERE kind='api' ORDER BY name,repo_id,rel_path,line"
            ):
                g.check()
                if not endpoint_matches(name, target):
                    continue
                if len(lines) >= 50:
                    g.gaps.add("partial: additional endpoint matches omitted")
                    break
                g.get([idx])
                endpoint = g.nodes[idx]
                if idx in g.unavailable:
                    note_unavailable(g, {idx})
                    continue
                lines.append(api_label(endpoint.item, safe(endpoint.site)))
                lines.extend(api_callers(g.conn, idx, endpoint.item))
            if lines:
                return ["Saved HTTP actions and possible callers. Runtime routing unverified.", *lines], False
        if len(roots) != 1:
            g.get(roots, headers=True)
            leads = [safe(g.nodes[i].key) for i in roots]
            return (
                ["Competing roots. Check the definition."]
                if roots
                else ["No source root. Check nested routes or refresh."]
            ) + sorted(leads)[:5] + notes, True
        root = next(iter(roots))
        g.stage = "page"
        g.get(roots)
        note_unavailable(g, roots)
        g.kept = [f"Saved {title(g.nodes[root])} ({safe(g.nodes[root].site)})"]
        report.head.extend(notes)
        if focus:
            g.stage = "focus selection"
            probe = g.raw(FORWARD, roots, 65)
            leads = choices(g, g.raw(FORWARD, roots, 6) if len(probe) > 6 else probe)
            g.kept.extend("Possible " + lead for lead in leads)
            options = candidates_for(g, focus, probe)
            reachable = g.focus_paths(root, options, probe) if options else set()
            options.intersection_update(reachable)
            if len(options) != 1:
                note_unavailable(g, reachable | roots | {n for src in reachable for n in g.alternatives[src]})
                reason = "reachability unverified. Leads unverified."
                if len(probe) <= 64:
                    g.neighbors(probe, False)
                    visited = g.bound(roots, probe)
                    issues = sorted({issue for n in visited for issue in g.unmatched[n]})
                    issues.extend(label for n in sorted(visited) for label, _ in sorted(g.wrapped[n]))
                    if not probe.intersection(g.unavailable):
                        if len(options) > 1:
                            if not any(g.alternatives[n] for n in visited):
                                reason = "multiple reachable matches."
                        elif issues:
                            reason = issues[0] + "."
                        elif not any(g.alternatives[n] for n in visited):
                            reason = "no supported link found from this route in the saved map."
                            leads = choices(g, visited)
                return ["Choose one reachable definition. " + reason] + (choices(g, options) or leads), True
            report.include(root, next(iter(options)), reachable)
        else:
            g.kept.extend("Possible " + lead for lead in choices(g, g.raw(FORWARD, roots, 6)))
            report.include(root)
    return report.render(), False


def possible_guards(report: Explanation, key: str) -> None:
    g = report.g
    hits = g.guard_sites(key)
    if not hits:
        return
    if len(hits) > 5:
        g.gaps.add("partial: additional possible guards omitted. Check a component.")
    elif len(hits) > 1:
        g.gaps.add("Multiple possible guards. Check each owner separately.")
    g.get(i for i, _ in hits[:5])
    for idx, slot in hits[:5]:
        node = g.nodes[idx]
        if idx in g.unavailable:
            g.gaps.add(f"partial: {g.unavailable[idx]} for guard at {safe(node.site)}. Check source.")
            continue
        if node.item.ambiguous or not 0 <= slot < len(node.item.effects):
            g.gaps.add("Ambiguous guard owner at " + safe(node.site))
            continue
        effect = node.item.effects[slot]
        if key not in effect.guards:
            raise ValueError("Invalid guard index")
        report.head.append(
            f"Possible guard {safe(node.item.name)} {describe(effect)} "
            f"({safe(node.repo + ':' + node.path)}:{effect.line})"
        )
    g.kept = report.head.copy()


def subject(g: Graph, key: str, criterion: bool) -> list[str]:
    report = Explanation(g)
    check_label(key)
    if criterion:
        entries = [e for e, label in g.entries if label == "expected" and e.spec.id == key]
        if len(entries) != 1:
            return ["No active reviewed criterion."]
        key = entries[0].fact.subject
    if "#" in key:
        starts = g.named(key)
        report.sites.add(key)
    else:
        starts = {idx for idx, _ in g.setting(key)}
        report.keys.add(key)
        if not criterion:
            if "." in key:
                possible_guards(report, key)
            elif not starts:
                report.head.append(
                    "A display field or column may have no setting. Try a dotted name or component."
                )
    if "#" not in key:
        affected = {key}
        while True:
            more = {
                e.fact.subject
                for e, label in g.entries
                if label not in {"observed", "unverified lead"}
                and (
                    e.fact.relation in {"requires", "depends", "maps", "precedes"}
                    and e.fact.target in affected
                    or e.fact.when
                    and e.fact.when.keys() & affected
                )
            }
            if more <= affected:
                break
            affected.update(more)
            g.check()
        for name in sorted(affected - {key}):
            if "#" in name:
                starts.update(g.named(name))
                report.sites.add(name)
            else:
                starts.update(i for i, _ in g.setting(name))
                report.keys.add(name)
    roots = report.consumers(starts)
    for root, path in sorted(roots.items(), key=lambda pair: pair[1]):
        report.head.append(
            ("Possible Page " if report.nodes & g.unavailable.keys() else "Related Page ")
            + safe(normalize_route(path))
            + " ("
            + safe(g.nodes[root].site)
            + ")"
        )
    if starts:
        report.refs.add(report.citation(min((g.nodes[i] for i in starts), key=lambda n: n.key)))
    return report.render()


def proof(g: Graph, reference: str, page: int) -> list[str]:
    generation, _, selector = reference.partition(".")
    kind, _, key = selector.partition(":")
    if not generation or generation != g.generation[:12] or page < 1:
        raise ValueError("Expired proof")
    found = g.named(key)
    g.get(found)
    chosen = {i for i in found if g.nodes[i].item.kind == kind}
    if len(chosen) != 1:
        raise ValueError("Invalid citation")
    report = Explanation(g)
    g.gaps.add("Parent conditions and permissions unverified.")
    report.nodes = g.walk(chosen)
    report.render()
    if (page - 1) * 10 >= len(report.proof):
        raise ValueError("Invalid page")
    return [f"Proof {page}/{(len(report.proof) + 9) // 10}"] + report.proof[(page - 1) * 10 : page * 10]


def output(
    lines: list[str],
    gaps: set[str],
    start: float,
    short: bool,
    stop: str = "",
    scope: str = "",
    cursor: str | None = None,
    *,
    timed_out: bool = False,
) -> str:
    cap = 1200 if short else 3000
    body: list[str] = []
    grouped: dict[str, list[str]] = defaultdict(list)
    for warning in sorted(gaps):
        grouped[warning.partition(" at ")[0]].append(warning)
    notices = []
    for group in grouped.values():
        notices.append("Gap: " + group[0] + (f" (+{len(group) - 1} more)" if len(group) > 1 else ""))
    notices.sort(
        key=lambda line: (
            0
            if line.startswith("Gap: partial:")
            else 1
            if line.startswith(
                (
                    "Gap: Rules withheld for merged",
                    "Gap: Potential",
                    "Gap: Historical",
                    "Gap: Reviewed",
                    "Gap: resolver binding",
                    "Gap: wrapped component",
                    "Gap: configured alias",
                    "Gap: unsupported project",
                    "Gap: ambiguous project",
                )
            )
            else 2
        )
    )
    limit = 2 if short else 6
    flags = [
        label
        for prefixes, label in (
            (("Historical only.",), "offline"),
            (("Missing or stale evidence input.",), "stale"),
            (("Reviewed evidence withheld.", "Rules withheld for merged"), "withheld"),
            (("ambiguous ", "Ambiguous ", "endpoint method ambiguous", "Endpoint "), "ambiguous"),
            (("Multiple possible writers", "Multiple possible guards"), "competing"),
            (("Potential conflict",), "conflict"),
        )
        if any(warning.startswith(prefixes) for warning in gaps)
    ]
    entries = [stop] if stop else []
    if cursor is None and lines and lines[0].startswith("Saved "):
        entries.append(lines[0])
        lines = lines[1:]
    if flags:
        entries.append("Status " + ", ".join(flags))
    for index, notice in enumerate(notices):
        safe_notice = evidence_text(notice.replace("\n", " ").replace("\r", " "))
        if PRIVATE.search(safe_notice):
            safe_notice = "Gap: Sensitive detail withheld. Check source."
        if len(safe_notice.encode()) > 400:
            safe_notice = safe_notice.encode()[:390].decode(errors="ignore") + "..."
        notices[index] = safe_notice
    scope_id = fingerprint(scope)[:12] + "."
    prefix = scope_id + fingerprint(scope, notices, stop, flags)[:16] + "."
    offset = 0
    # A timed walk can discover new groups before the old offset on its next run.
    restart = scope_id + "restart"
    if timed_out and cursor and (not scope or cursor.startswith(scope_id)):
        return fence(stop + " Retry the same --gaps lookup. The full gap list could not be checked.")
    if scope and timed_out and cursor is None:
        entries.append(f"Restart the gap list with --gaps {restart}")
    elif scope and cursor == restart:
        entries.append(
            "Gap list restarted after a timeout." if notices else "Gap list restarted. No gaps found."
        )
    elif cursor is not None:
        suffix = cursor.removeprefix(prefix)
        if suffix == cursor or not re.fullmatch(r"[1-9][0-9]{0,7}", suffix) or int(suffix) >= len(notices):
            return fence("Saved gaps changed or continuation invalid. Restart the original query.")
        offset = int(suffix)
    available = cap - 300 - sum(len(x.encode()) + 1 for x in entries)
    end = offset
    for safe_notice in notices[offset : offset + limit]:
        cost = len(safe_notice.encode()) + 1
        if cost > available:
            break
        entries.append(safe_notice)
        available -= cost
        end += 1
    if end < len(notices):
        hint = (
            f"Repeat with --gaps {prefix}{end}"
            if scope and not timed_out and end > offset
            else "Narrow the scope."
        )
        entries.append(f"partial: {len(notices) - end} gap groups omitted. {hint}")
    if cursor is None:
        entries += lines
    size = 0
    for line in entries:
        line = evidence_text(line.replace("\n", " ").replace("\r", " "))
        if PRIVATE.search(line):
            line = "Sensitive detail withheld. Check source."
        if len(body) >= 53 or size + len(line.encode()) > cap - 180:
            body.append(f"partial: {len(entries) - len(body)} lines omitted. Narrow or expand a citation.")
            break
        body.append(line)
        size += len(line.encode()) + 1
    wrapped = fence("\n".join(body))
    elapsed = max(0, int((time.monotonic() - start) * 1000))
    return f"{wrapped}\nmap saved freshness=unchecked bytes={len(wrapped.encode())} ms={elapsed}"


def query(
    conn: sqlite3.Connection,
    cfg: WorkspaceConfig,
    start: float,
    target: str = "",
    focus: str | None = None,
    phrase: bool = False,
    setting: str | None = None,
    criterion: str | None = None,
    cite: str | None = None,
    page: int = 1,
    cursor: str | None = None,
) -> str:
    g: Graph | None = None
    gaps: set[str] = set()
    stop = ""
    scope = ""
    try:
        g = Graph(conn, cfg, start, gaps, continuing=bool(cursor))
        if not cite:
            scope = g.generation[:12] + fingerprint(g.generation, target, focus, phrase, setting, criterion)
        g.check()
        short = False
        if cite or setting or criterion:
            g.compress = False
        if cite:
            lines = proof(g, cite, page)
        elif setting or criterion:
            lines = subject(g, setting or criterion or "", bool(criterion))
        else:
            lines, short = lookup(g, target, focus, phrase)
        g.check()
        return output(lines, gaps, start, short, scope=scope, cursor=cursor)
    except Partial as exc:
        stop = str(exc)
    except sqlite3.OperationalError as exc:
        if exc.sqlite_errorcode == sqlite3.SQLITE_INTERRUPT:
            stop = "database time limit"
        else:
            raise
    if g:
        note_unavailable(g, set(g.nodes) - g.headers)
    if g and (g.contested or any(g.alternatives.values())):
        gaps.add("ambiguous bindings")
    stage = g.stage if g else "workspace checks (state unknown)"
    return output(
        g.kept if g else [],
        gaps,
        start,
        not g or len(g.kept) <= 1,
        f"partial: {stage} stopped ({stop}). Remaining dependencies and conflict checks incomplete. "
        "Check a cited location or specify a definition.",
        scope,
        cursor,
        timed_out=stop.endswith(("ms deadline", "database time limit")),
    )
