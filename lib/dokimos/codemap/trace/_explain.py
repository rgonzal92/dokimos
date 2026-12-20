"""Private Source Map effect synthesis, caller conditions, and proof collection."""

import re
from collections import defaultdict
from collections.abc import Set as AbstractSet
from graphlib import CycleError, TopologicalSorter
from typing import Literal

import msgspec

from dokimos.codemap.trace import _format as fmt
from dokimos.codemap.trace._format import Budget, Fact, Gap
from dokimos.core.endpoints import declared_page_route
from dokimos.core.models import WEB_STORAGE, Effect
from dokimos.core.sanitize import describe_effect, describe_rule
from dokimos.core.sanitize import shown as safe
from dokimos.store import codemap_store as store

_CANDIDATES = frozenset("operation fragment handler resolver validator input api store".split())
FILLER = frozenset("a an the for to in on of when and with click open view select".split())
ACTIONS = {"save", "submit", "export", "delete", "cancel"}
type _Contexts = dict[int, set[tuple[str, tuple[str, ...]]]]


class _Collected(msgspec.Struct):
    facts: list[Fact]
    proof: list[str]
    caller_events: dict[str, bool]
    highlights: dict[str, str]
    has_events: bool
    omitted: int


class Run:
    """Mutable per-query execution state, kept strictly out of SourceGraph."""

    def __init__(self, budget: Budget, *, continuing: bool) -> None:
        self.budget = budget
        self.clock = budget.clock
        self.started = self.clock() if budget.started is None else budget.started
        self.timeout_s = budget.timeout if budget.timeout is not None else (1.0 if continuing else 0.25)
        self.deadline = self.started + self.timeout_s
        self.stage = "lookup"
        self.kept: list[str] = []
        self.gaps: dict[str, Gap] = {}
        self.entries: list[tuple[store.Entry, str]] = []

    def check(self) -> None:
        if self.clock() > self.deadline:
            raise store.Partial(f"{int(round(self.timeout_s * 1000))} ms deadline")

    def add_gap(self, text: str, tier: store.GapTier = 2, flag: store.StatusFlag | None = None) -> None:
        prior = self.gaps.get(text)
        if prior is None:
            self.gaps[text] = Gap(text, tier, flag)
        elif tier < prior.tier or (flag is not None and prior.flag is None):
            self.gaps[text] = Gap(text, min(tier, prior.tier), prior.flag or flag)

    def has_partial_gap(self) -> bool:
        return any(gap.tier == 0 for gap in self.gaps.values())

    def note_unavailable(self, g: store.SourceGraph, keys: set[int]) -> None:
        for idx in g.unavailable.keys() & keys:
            node = g.nodes[idx]
            self.add_gap(
                f"partial: {g.unavailable[idx]} for {safe(node.item.kind)} at {safe(node.site)}. "
                "Route and conditions unverified, conflict checks incomplete. Check source.",
                tier=0,
            )


def _memories(run: Run, g: store.SourceGraph, path: str) -> list[str]:
    names, truncated = g.page_memories(path)
    if truncated:
        run.add_gap("Page hints truncated.")
    return ["Page memory, effects unknown: " + ", ".join(names)] if names else []


def _substitute(text: str, args: dict[str, str]) -> str:
    if not args:
        return text
    # Never substitute a member name, a literal setting key or a compared value.
    return re.sub(r'"[^"]*"|\w+\([\w.]*\)|(?<![\w.])\w+(?![\w(])', lambda m: args.get(m[0], m[0]), text)


def _paths(run: Run, g: store.SourceGraph, selected: set[int]) -> _Contexts:
    """Carry alternative caller guards and positional inputs separately, without unrolling cycles."""
    contexts: _Contexts = defaultdict(set)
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
        run.add_gap("Cyclic dependencies. Check independent support.")
    while sorter.is_active():
        for src in sorter.get_ready():
            sorter.done(src)
            owner = g.nodes[src]
            for guard, values in contexts[src] or {("", ())}:
                args = dict(zip(owner.item.parameters, values, strict=False))
                g.check()
                for dst, e in calls[src]:
                    when = _substitute(e.when, args)
                    event = e.subject if e.action == "event" else ""
                    chain = " && ".join(filter(None, (guard, when, event)))
                    actual = (
                        tuple(_substitute(v, args) for v in e.value.split(", "))
                        if e.action == "calls" and e.value
                        else ()
                    )
                    if len(chain) > 300 or any(len(v) > 160 for v in actual) or len(contexts[dst]) >= 32:
                        run.add_gap(
                            "partial: additional caller conditions unknown at " + safe(g.nodes[dst].site),
                            tier=0,
                        )
                        continue
                    contexts[dst].add((chain, actual))
            g.check()
    return contexts


def _prioritize(facts: list[str], caller_events: dict[str, bool], highlights: dict[str, str]) -> list[str]:
    """Keep caller clicks ahead of panel actions such as closing the panel."""
    first = sorted(caller_events, key=caller_events.__getitem__, reverse=True)[:4]
    first.extend(line for line in highlights.values() if line in facts)
    return list(dict.fromkeys(first + facts))


class _Explanation:
    def __init__(self, run: Run, g: store.SourceGraph) -> None:
        self.run, self.g = run, g
        self.head, self.proof = list[str](), list[str]()
        self.facts: list[Fact] = []
        self.sites, self.keys, self.refs = (set[str]() for _ in range(3))
        self.wrappers, self.nodes, self.callers = (set[int]() for _ in range(3))
        self.focus: int | None = None
        self.field_owner: int | None = None
        self.selection_setters: set[tuple[int, str]] = set()
        self.highlights: dict[str, str] = {}
        self.expected = self.has_declared = False

    def _collect(
        self,
        ordered: list[int],
        contexts: _Contexts,
        *,
        core: AbstractSet[int] = frozenset(),
        non_core_limit: int | None = None,
    ) -> _Collected:
        """Read-only node collector shared by local checkpoints and final rendering."""
        run, g = self.run, self.g
        facts: list[Fact] = []
        proof_lines: list[str] = []
        caller_events: dict[str, bool] = {}
        highlights: dict[str, str] = {}
        has_events = False
        omitted = 0

        for i, node_id in enumerate(ordered):
            if non_core_limit is not None and len(facts) >= non_core_limit and node_id not in core:
                omitted = len(ordered) - i
                break
            g.check()
            node = g.nodes[node_id]
            item = node.item
            site, name = safe(node.site), fmt.title(item)
            defn = f"{item.kind} {name} ({site})"
            proof_lines.append(defn)
            proof_lines.extend(node.readers.values())
            if node.id in g.unavailable:
                continue
            if item.kind == "api" and len([e for e in item.effects if e.action == "handles"]) != 1:
                run.add_gap(f"Endpoint {name} method or action ambiguous. Check owner.", flag="ambiguous")
            run.note_unavailable(g, g.alternatives[node.id])
            for candidate in g.alternatives[node.id]:
                run.add_gap("Possible definition " + safe(g.nodes[candidate].key))
            for label, location in g.wrapped[node.id]:
                run.add_gap(label + " at " + safe(location), tier=1)
            for msg, tier, flag in g.unmatched[node.id]:
                run.add_gap(f"{msg} at {site}", tier=tier, flag=flag)
            for kind, idx in g.out[node.id]:
                if idx in self.nodes:
                    other = g.nodes[idx]
                    proof_lines.append(f"  {safe(kind)} → {fmt.title(other.item)} ({safe(other.site)})")
            at_file = safe(node.repo + ":" + node.path)
            guards = g.guard_lines(node.id) if any(kind == "guard" for kind, _ in item.refs) else {}
            for kind, ref in item.refs:
                if kind == "guard":
                    rule = describe_rule("", "guard", ref)
                    # Page gates and control states, such as a disabled button, lead a full trace.
                    lead = item.kind == "route" or not ref.startswith("(")
                    line = f"{name} {rule} ({at_file}:{guards.get(ref, item.line)})"
                    facts.append(Fact(line, tier=0 if lead else 2))
                elif kind in {"storage_key", "query_param", "flag"}:
                    facts.append(Fact(f"{kind} {safe(ref)} ({site})", tier=2))
            if item.ambiguous:
                run.add_gap("Rules withheld for merged definitions at " + site, tier=1, flag="withheld")
                continue
            if node.id not in self.wrappers:
                for line_no, called in item.clients:
                    facts.append(Fact(f"{name} calls {safe(called)} ({at_file}:{line_no})", tier=2))
            details = fmt.format_rules(item)
            for effect in item.effects:
                if node.id in self.wrappers:
                    if effect.action in {"requests", "calls", "displays", "writes"}:
                        continue
                    if effect.action == "renders" and not any(
                        n in self.nodes and g.nodes[n].item.name == effect.subject for _, n in g.out[node.id]
                    ):
                        continue
                has_events |= effect.action == "event"
                detail, withheld = describe_effect(effect)
                line = f"{name} {detail} ({at_file}:{effect.line})"
                lead = (not withheld and bool(effect.when)) or effect.action == "event"
                base_tier: Literal[1, 2] = 1 if lead else 2
                if effect.action == "event" and node.id in self.callers:
                    caller_events[line] = effect.subject.endswith(".onClick")
                proof_lines.append(line)
                if not withheld and effect.has_unknown:
                    run.add_gap("Unsupported expression at " + site)
                if effect.action in {"calls", "renders"} and not effect.when:
                    continue
                variants: list[Fact] = []
                variant_unknown = False
                if effect.action in {"sets", "writes", "returns", "throws", "requests", "displays", "reads"}:
                    for guard, values in sorted(contexts.get(node.id, ())):
                        args = dict(zip(item.parameters, values, strict=False))
                        when = " && ".join(filter(None, (guard, _substitute(effect.when, args))))
                        value = (
                            _substitute(effect.value, args)
                            if effect.action in {"writes", "sets"}
                            else effect.value
                        )
                        subject_text = (
                            _substitute(effect.subject, args)
                            if effect.action in {"returns", "displays"}
                            else effect.subject
                        )
                        if (when, value, subject_text) == (effect.when, effect.value, effect.subject):
                            variants.append(Fact(line, tier=base_tier))
                        else:
                            bound = Effect(effect.line, effect.action, subject_text, value, when)
                            bound_detail, bound_withheld = describe_effect(bound)
                            bound_tier: Literal[1, 2] = (
                                1 if (not bound_withheld and bound.when) or bound.action == "event" else 2
                            )
                            variants.append(
                                Fact(
                                    f"Via caller {name} {bound_detail} ({at_file}:{effect.line})",
                                    tier=bound_tier,
                                )
                            )
                            if not bound_withheld and bound.has_unknown:
                                variant_unknown = True
                if variants:
                    facts.extend(variants)
                    proof_lines.extend(v.text for v in variants if v.text != line)
                else:
                    facts.append(Fact(line, tier=base_tier))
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
                    highlights.setdefault(effect.action, variants[0].text if variants else line)
                if variant_unknown:
                    run.add_gap("Unsupported expression at " + site)
            if (
                node.id not in self.wrappers
                and any(e.action == "requests" for e in item.effects)
                and not any(e.action == "sets" and "===" in e.when and ".key" in e.when for e in item.effects)
            ):
                run.add_gap("Response ordering unverified at " + site)
            if item.kind == "component" and not any(e.action == "renders" and e.when for e in item.effects):
                facts.append(Fact(f"Component {name} ({site})", tier=3))
            for rule in details:
                proof_lines.append("  " + rule)
                facts.append(Fact(f"{name} {rule} ({site})", tier=2))
            if item.kind in _CANDIDATES and not details:
                facts.append(Fact("Candidate " + defn, tier=3))

        return _Collected(facts, proof_lines, caller_events, highlights, has_events, omitted)

    def include(self, root: int, focus: int | None = None, reachable: set[int] | None = None) -> None:
        run, g = self.run, self.g
        origin = g.nodes[root]
        self.sites.update(g.roots({root}).values())
        self.head.append(f"Saved {fmt.title(origin.item)} ({safe(origin.site)}), parent coverage unchecked")
        if focus is not None:
            self.focus = self.field_owner = focus
            target = g.nodes[focus]
            self.head.append(f"Focus {safe(target.key)} ({safe(target.site)})")
            if reachable is None:
                reachable = g.focus_paths(root, {focus}, g.raw("forward", {root}, 65))
            if focus not in reachable:
                raise store.Partial("unverified route to focus")
            run.kept = self.head.copy()
            run.note_unavailable(g, reachable)
            run.stage = "focus dependencies"
            parents = g.ancestors_in({focus}, reachable)
            # The panel and its callers are verified before any potentially wide dependency walk.
            self.nodes.update(parents)
            # Remote prerequisite editors add their own wrappers later. Keep them out of caller priority.
            self.callers = parents - {focus}
            self.wrappers = self.callers.copy()
            self.checkpoint()
            descendants = g.walk({focus})
            self.nodes.update(descendants)
            self.wrappers.difference_update(descendants)
            # Choose the display before adding parent inputs or remote editors.
            if not any(e.action == "displays" for e in target.item.effects):
                displays = [
                    n
                    for n in descendants - self.callers
                    if not g.nodes[n].item.ambiguous
                    and any(e.action == "displays" for e in g.nodes[n].item.effects)
                ]
                self.field_owner = min(displays, key=lambda n: g.nodes[n].key, default=None)
                if self.field_owner is not None:
                    self.checkpoint()
            run.stage = "parent inputs and handlers"
            self.parent_inputs()
        else:
            self.nodes.update(g.walk({root}))
            self.head.extend(origin.readers.values())
            self.head.extend(_memories(run, g, origin.item.name))
        self.refs.add(self.citation(g.nodes[focus] if focus is not None else origin))

    def parent_inputs(self) -> None:
        """Only expand parent dependencies feeding a selected render, including props."""
        run, g = self.run, self.g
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
        run.note_unavailable(g, handlers)
        feeds = set()
        for src in self.wrappers:
            owners = g.nodes[src].item.effects
            names = set()
            for effect in owners:
                if effect.binding in uses or effect.subject in uses:
                    names.add(effect.subject)
                    if effect.action in {"calls", "requests"} and effect.binding:
                        detail, withheld = describe_effect(effect)
                        tier: Literal[1, 2] = 1 if (not withheld and effect.when) else 2
                        at = safe(g.nodes[src].repo + ":" + g.nodes[src].path)
                        msg = f"Possible input {safe(effect.binding)} from {detail} ({at}:{effect.line})"
                        self.facts.append(Fact(msg, tier=tier))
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
                        run.add_gap("Other parent calls excluded. Check bindings if needed.")
        self.nodes.update(g.walk(feeds))

    def consumers(self, starts: set[int]) -> dict[int, str]:
        """Keep behavior through the nearest component, then only its path to the page."""
        run, g = self.run, self.g
        ancestors = g.walk(starts, reverse=True)
        owners = g.ancestors_in(starts, ancestors, stop_kinds={"component", "route"})
        self.wrappers.update(ancestors - owners - self.nodes)
        # When an editor is itself a parent, retain its actions without pulling in sibling views.
        related = {n for owner in owners for kind, n in g.out[owner] if kind != "render"}
        expanded = owners | g.walk(related)
        self.wrappers.difference_update(expanded)
        self.nodes.update(ancestors | expanded)
        run.note_unavailable(g, ancestors | expanded)
        return g.roots(ancestors)

    def citation(self, node: store.Node) -> str:
        return self.g.generation[:12] + "." + node.item.kind + ":" + safe(node.key)

    def _subjects(self, nodes: set[int]) -> None:
        for k in nodes:
            node = self.g.nodes[k]
            self.sites.add(node.key)
            self.keys.update(key for e in node.item.effects if (key := e.setting_key))

    def expand(self) -> _Contexts | None:
        run, g = self.run, self.g
        seen = self.nodes.copy()
        self._subjects(seen)
        can_expand = self.keys or any(e.fact.subject in self.sites for e, _ in run.entries)
        contexts = self.checkpoint() if seen and can_expand else None
        settings: set[str] = set()
        seen_records: set[str] = set()
        dependencies: TopologicalSorter[str] = TopologicalSorter()
        while True:
            g.check()
            for entry, label in run.entries:
                f = entry.fact
                if entry.spec.id in seen_records or not entry.matches(self.keys, self.sites):
                    continue
                seen_records.add(entry.spec.id)
                if label == "expected":
                    self.expected = True
                if label.startswith("declared"):
                    self.has_declared = True
                rendered = store.format_claim(entry, label)
                tier: Literal[0, 1, 2] = (
                    0
                    if label in {"expected", store.OBSERVED} or label.startswith("declared")
                    else 1
                    if f.when
                    else 2
                )
                self.facts.append(Fact(rendered, tier=tier))
                self.proof.append(rendered)
                if label not in {store.CODE_LEAD, store.OBSERVED}:
                    if f.when:
                        self.keys.update(f.when.keys())
                    if f.links_target():
                        self.keys.add(f.target)
                        dependencies.add(f.subject, f.target)
            todo = self.keys - settings
            if not todo:
                break
            settings.update(todo)
            run.stage = "setting prerequisites"
            if len(settings) > run.budget.max_settings:
                raise store.Partial(f"settings {len(settings)} > {run.budget.max_settings}")
            for key in sorted(todo):
                run.stage = "prerequisite " + safe(key)
                g.check()
                links = g.setting(key)
                writers = {i for i, op in links if op == "writes"}
                if len(writers) > 1:
                    run.add_gap("Multiple possible writers for " + safe(key), flag="competing")
                if not links:
                    run.add_gap(
                        "No recognized setting access for "
                        + safe(key)
                        + ". Check a component or configured declaration."
                    )
                elif not writers:
                    run.add_gap("No indexed writer for " + safe(key))
                elif not any(op == "reads" for _, op in links):
                    run.add_gap("No indexed reader for " + safe(key))
                if not writers:
                    continue
                run.stage = "editor for " + safe(key)
                editors = self.consumers(writers)
                if not editors:
                    run.add_gap("No mapped editor for " + safe(key))
                for idx, path in sorted(editors.items(), key=lambda pair: pair[1]):
                    route = safe(declared_page_route(path))
                    msg = f"Possible editor {route} for {safe(key)} ({safe(g.nodes[idx].site)})"
                    self.facts.append(Fact(msg, tier=2))
            self._subjects(self.nodes - seen)
            seen.update(self.nodes)
        try:
            dependencies.prepare()
        except CycleError:
            run.add_gap("Circular prerequisite. Independent support missing.")
        if not self.expected:
            run.add_gap("No reviewed expectation in scope.")
        run.stage = "conflict checks"
        return contexts

    def checkpoint(self) -> _Contexts:
        """Save cited local effects before further expansion can exhaust the shared budget."""
        run, g = self.run, self.g
        contexts = _paths(run, g, self.nodes)
        core = self.callers | {n for n, _ in self.selection_setters}
        core.update(n for n in (self.focus, self.field_owner) if n is not None)
        ordered = sorted(self.nodes, key=lambda n: (n not in core, n != self.focus, g.nodes[n].key))
        collected = self._collect(ordered, contexts, core=core, non_core_limit=40)
        # The editor may render the same panel under a different condition.
        self.highlights.update(collected.highlights)
        fact_lines = _prioritize(
            [f.text for f in collected.facts], collected.caller_events, collected.highlights
        )
        kept = self.head[:3]
        if len(fact_lines) > 12 or collected.omitted:
            kept.append(
                f"partial: {max(0, len(fact_lines) - 12)} local facts omitted. "
                f"{collected.omitted} definitions unchecked."
            )
        run.kept = kept + fact_lines[:12]
        return contexts

    def render(self) -> list[str]:
        run, g = self.run, self.g
        run.note_unavailable(g, self.nodes)
        size = len(self.nodes)
        contexts = self.expand()
        conflicts: dict[tuple[str, ...], set[str]] = defaultdict(set)
        for entry, label in run.entries:
            f = entry.fact
            if (f.subject not in self.keys and f.subject not in self.sites) or label == store.CODE_LEAD:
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
        for (subj, target, *_), values in conflicts.items():
            if len(values) > 1:
                msg = f"Potential conflict for {safe(subj)} {safe(target)}. Compare scope and conditions."
                run.add_gap(msg, tier=1, flag="conflict")
        if self.has_declared:
            run.add_gap("Check declarations against implementation for conflicts.")
        g.check()
        for repo, path in g.unresolved_files(self.nodes):
            run.add_gap("Unresolved file reference at " + safe(repo + ":" + path))
        run.stage = "caller conditions"
        if contexts is None or size != len(self.nodes):
            contexts = _paths(run, g, self.nodes)
        run.stage = "evidence"
        ordered = sorted(self.nodes, key=lambda i: (g.nodes[i].key, g.nodes[i].item.kind))
        collected = self._collect(ordered, contexts)
        self.facts.extend(collected.facts)
        self.proof.extend(collected.proof)
        for action, line in collected.highlights.items():
            self.highlights.setdefault(action, line)
        if any(src in self.nodes and dst in self.nodes for src, _, dst in g.tentative):
            run.add_gap("Name-only binding. Check before relying on it.")
        if not collected.has_events:
            run.add_gap("Event wiring unverified.")
        if g.jumps:
            self.head.append("Forwarding calls grouped. Expand proof for all definitions.")
        summary = [
            f"Indexed evidence, {len(self.nodes)} definitions. Static links do not prove runtime effects."
        ]
        if self.refs and g.generation and "[withheld]" not in sorted(self.refs)[0]:
            summary.append("Proof --cite " + sorted(self.refs)[0])
        g.check()

        deduped: dict[str, int] = {}
        for fact in self.facts:
            deduped.setdefault(fact.text, fact.tier)
        ordered_facts = sorted(deduped, key=deduped.__getitem__)
        if self.focus is not None:
            ordered_facts = _prioritize(ordered_facts, collected.caller_events, self.highlights)
        return self.head + summary + ordered_facts


def _choices(g: store.SourceGraph, keys: set[int]) -> list[str]:
    g.get(keys, headers=True)
    return sorted(
        {
            g.nodes[i].item.kind + ":" + safe(g.nodes[i].key)
            for i in keys
            if g.nodes[i].item.kind in store.FOCUS
        }
    )[:5]


def _find_phrase(run: Run, g: store.SourceGraph, phrase: str) -> tuple[tuple[int, int] | None, list[str]]:
    if len(phrase) > 160:
        raise ValueError("Narrow the phrase")
    phrase = re.sub(r"(?i)^(?:generate\s+)?smoke tests?\s+(?:for\s+)?", "", phrase.strip())
    terms = store.words(phrase) - FILLER
    if not terms or len(terms) > 8:
        return None, ["Specify a component, feature or control."]
    primary = g.search_ids(terms, True, run.add_gap) if len(terms) > 1 and not terms & ACTIONS else set()
    matches = primary or g.search_ids(terms, False, run.add_gap)
    reasons: list[tuple[int, str]] = []
    grouped: dict[str, set[str]] = defaultdict(set)
    qualified: dict[int, tuple[int, int]] = {}
    ancestors: dict[int, set[int]] = {}
    uncertain = run.has_partial_gap()
    g.get(matches, headers=True)
    matches = {i for i in matches if g.nodes[i].item.name == phrase} or matches
    run.kept = ["Possible match " + safe(g.nodes[i].key) for i in sorted(matches)[:5]]
    all_reach = g.raw("render" if primary else "backward", matches) if matches else set()
    batched = bool(matches) and len(all_reach) <= g.max_nodes
    if batched:
        g.neighbors(all_reach, False)
        all_roots = g.roots(all_reach)
        alt_union = set().union(*g.alternatives.values()) if g.alternatives else set()
        tent_renders = [(src, dst) for src, kind, dst in g.tentative if kind == "render"]
    else:
        all_roots, alt_union, tent_renders = {}, set(), []
    for candidate in sorted(matches):
        if batched:
            parents = g.bound({candidate}, all_reach, reverse=True, render=bool(primary))
            routes = {r: all_roots[r] for r in parents if r in all_roots}
            is_alt = candidate in alt_union
            has_tent = any(src in parents and dst in parents for src, dst in tent_renders)
        else:
            parents = g.walk({candidate}, reverse=True, render=bool(primary))
            routes = g.roots(parents)
            is_alt = any(candidate in group for group in g.alternatives.values())
            has_tent = any(
                kind == "render" and src in parents and dst in parents for src, kind, dst in g.tentative
            )
        run.note_unavailable(g, parents)
        ancestors[candidate] = parents
        node = g.nodes[candidate]
        if is_alt:
            run.add_gap("Ambiguous search binding. Check a qualified definition.", flag="ambiguous")
            uncertain = True
        if not routes:
            if len(parents) > 1:
                uncertain = True
            elif primary:
                run.add_gap("No mapped render for " + safe(node.key))
            reasons.append((0, "Unmapped lead " + safe(node.key)))
            continue
        if len(routes) > 1 or parents & g.contested or has_tent:
            uncertain = True
            run.add_gap("Ambiguous route or binding. Check a qualified definition.", flag="ambiguous")
        for root, path in routes.items():
            if len(routes) > 5 and node.item.name == phrase:
                grouped[safe(node.key)].add(fmt.choice(path, candidate in g.nodes[root].readers))
                continue
            branch = g.descend_render(root, parents)
            covered = set().union(*(store.words(g.nodes[k].item.name) for k in branch))
            hit = store.words(node.item.name) & terms
            score = len(terms & covered) * 10 + len(hit) if primary or hit else 1
            tag = "name match" if hit else "path or alias lead"
            reasons.append((-score, f"{safe(declared_page_route(path))}  {safe(node.key)}  {tag}"))
            if primary and terms <= covered:
                qualified[candidate] = root, candidate
    # Only fold descendants that have no independent path to a route.
    choices = set(qualified)
    for child in qualified:
        for parent in (ancestors[child] & qualified.keys()) - {child}:
            if not g.has_independent_route(child, parent):
                choices.discard(child)
    if len(choices) == 1 and not uncertain:
        return qualified[choices.pop()], []
    if primary:
        extra = g.search_ids(terms, False, run.add_gap) - primary
        if extra:
            ex_reach = g.raw("backward", extra)
            ex_batched = len(ex_reach) <= g.max_nodes
            if ex_batched:
                g.neighbors(ex_reach, False)
                ex_roots = g.roots(ex_reach)
            else:
                ex_roots = {}
            for candidate in sorted(extra):
                if ex_batched:
                    parents = g.bound({candidate}, ex_reach, reverse=True)
                    routes = {r: ex_roots[r] for r in parents if r in ex_roots}
                else:
                    parents = g.walk({candidate}, reverse=True)
                    routes = g.roots(parents)
                node = g.nodes[candidate]
                run.note_unavailable(g, parents)
                for path in routes.values():
                    hit_count = len(store.words(node.item.name) & terms)
                    reasons.append(
                        (-hit_count, f"{safe(declared_page_route(path))}  {safe(node.key)}  possible match")
                    )
    return None, fmt.choices(g.control_leads(terms, run.add_gap), reasons, grouped)


def lookup(
    run: Run, g: store.SourceGraph, target: str, focus: str | None = None, *, phrase: bool = False
) -> tuple[list[str], bool]:
    report = _Explanation(run, g)
    if phrase:
        run.stage = "phrase search"
        match, candidates = _find_phrase(run, g, target)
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
        roots, notes = g.find_route(target, run.add_gap)
        if (
            not roots
            and not focus
            and (lines := g.endpoint_lines(target, run.add_gap, lambda keys: run.note_unavailable(g, keys)))
        ):
            return ["Saved HTTP actions and possible callers. Runtime routing unverified.", *lines], False
        if len(roots) != 1:
            if len(roots) > 5:
                run.add_gap("partial: additional roots omitted", tier=0)
            g.get(roots, headers=True)
            leads = sorted(safe(g.nodes[i].key) for i in roots)
            missing = "No source root. Check nested routes or refresh."
            return ["Competing roots. Check the definition." if roots else missing, *leads[:5], *notes], True
        root = next(iter(roots))
        run.stage = "page"
        g.get(roots)
        run.note_unavailable(g, roots)
        run.kept = [f"Saved {fmt.title(g.nodes[root].item)} ({safe(g.nodes[root].site)})"]
        report.head.extend(notes)
        if focus:
            run.stage = "focus selection"
            probe = g.raw("forward", roots, 65)
            leads = _choices(g, g.raw("forward", roots, 6) if len(probe) > 6 else probe)
            run.kept.extend("Possible " + lead for lead in leads)
            options = g.focus_candidates(focus, probe)
            reachable = g.focus_paths(root, options, probe) if options else set()
            options.intersection_update(reachable)
            if len(options) != 1:
                alts = {n for src in reachable for n in g.alternatives[src]}
                run.note_unavailable(g, reachable | roots | alts)
                reason = "reachability unverified. Leads unverified."
                if len(probe) <= 64:
                    g.neighbors(probe, False)
                    visited = g.bound(roots, probe)
                    issues = sorted({msg for n in visited for msg, _, _ in g.unmatched[n]})
                    issues.extend(label for n in sorted(visited) for label, _ in sorted(g.wrapped[n]))
                    if not probe.intersection(g.unavailable):
                        if len(options) > 1:
                            if not any(g.alternatives[n] for n in visited):
                                reason = "multiple reachable matches."
                        elif issues:
                            reason = issues[0] + "."
                        elif not any(g.alternatives[n] for n in visited):
                            reason = "no supported link found from this route in the saved map."
                            leads = _choices(g, visited)
                return ["Choose one reachable definition. " + reason] + (_choices(g, options) or leads), True
            report.include(root, next(iter(options)), reachable)
        else:
            run.kept.extend("Possible " + lead for lead in _choices(g, g.raw("forward", roots, 6)))
            report.include(root)
    return report.render(), False


def _possible_guards(report: _Explanation, key: str) -> None:
    run, g = report.run, report.g
    hits = g.guard_sites(key)
    if not hits:
        return
    if len(hits) > 5:
        run.add_gap("partial: additional possible guards omitted. Check a component.", tier=0)
    elif len(hits) > 1:
        run.add_gap("Multiple possible guards. Check each owner separately.", flag="competing")
    g.get(i for i, _ in hits[:5])
    for idx, slot in hits[:5]:
        node = g.nodes[idx]
        if idx in g.unavailable:
            run.add_gap(
                f"partial: {g.unavailable[idx]} for guard at {safe(node.site)}. Check source.", tier=0
            )
            continue
        if node.item.ambiguous or not 0 <= slot < len(node.item.effects):
            run.add_gap("Ambiguous guard owner at " + safe(node.site), flag="ambiguous")
            continue
        effect = node.item.effects[slot]
        if key not in effect.guards:
            raise ValueError("Invalid guard index")
        detail, _ = describe_effect(effect)
        report.head.append(
            f"Possible guard {safe(node.item.name)} {detail} "
            f"({safe(node.repo + ':' + node.path)}:{effect.line})"
        )
    run.kept = report.head.copy()


def subject(run: Run, g: store.SourceGraph, key: str, *, criterion: bool) -> list[str]:
    report = _Explanation(run, g)
    store.check_label(key)
    if criterion:
        entries = [e for e, label in run.entries if label == "expected" and e.spec.id == key]
        if len(entries) != 1:
            return ["No active reviewed criterion."]
        key = entries[0].fact.subject
    if "#" in key:
        starts = g.named(key)
        report.sites.add(key)
    else:
        names = [key] if criterion else [key, *(f"{area}:{key}" for area in WEB_STORAGE)]
        links = {name: g.setting(name) for name in names}
        report.keys.update({name for name in names if links[name]} or {key})
        starts = {idx for group in links.values() for idx, _ in group}
        if not criterion and "." in key:
            _possible_guards(report, key)
        elif not criterion and not starts:
            report.head.append(
                "A display field or column may have no setting. Try a dotted name or component."
            )
        affected = {key}
        while True:
            more = {
                e.fact.subject
                for e, label in run.entries
                if label not in {store.OBSERVED, store.CODE_LEAD}
                and (
                    e.fact.links_target()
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
    tag = "Possible Page " if report.nodes & g.unavailable.keys() else "Related Page "
    for root, path in sorted(roots.items(), key=lambda pair: pair[1]):
        report.head.append(f"{tag}{safe(declared_page_route(path))} ({safe(g.nodes[root].site)})")
    if starts:
        report.refs.add(report.citation(min((g.nodes[i] for i in starts), key=lambda n: n.key)))
    return report.render()


def proof_lines(run: Run, g: store.SourceGraph, reference: str, page: int) -> list[str]:
    generation, _, selector = reference.partition(".")
    kind, _, key = selector.partition(":")
    if not generation or generation != g.generation[:12] or page < 1:
        raise ValueError("Expired proof")
    found = g.named(key)
    g.get(found)
    chosen = {i for i in found if g.nodes[i].item.kind == kind}
    if len(chosen) != 1:
        raise ValueError("Invalid citation")
    report = _Explanation(run, g)
    run.add_gap("Parent conditions and permissions unverified.")
    report.nodes = g.walk(chosen)
    report.render()
    if (page - 1) * 10 >= len(report.proof):
        raise ValueError("Invalid page")
    return [f"Proof {page}/{(len(report.proof) + 9) // 10}"] + report.proof[(page - 1) * 10 : page * 10]
