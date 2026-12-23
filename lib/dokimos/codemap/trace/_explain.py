"""Explain one selection: its parents, setting prerequisites, declarations and conflicts."""

import re
from collections import defaultdict
from graphlib import CycleError, TopologicalSorter
from typing import Literal

import msgspec

from dokimos.codemap.trace import _format as fmt
from dokimos.codemap.trace._collect import FactCollector, TraceSelection
from dokimos.codemap.trace._contexts import Contexts, paths
from dokimos.codemap.trace._format import Fact
from dokimos.codemap.trace._routes import focus_paths, probe
from dokimos.codemap.trace._run import Run
from dokimos.core.endpoints import declared_page_route
from dokimos.core.sanitize import describe_effect
from dokimos.core.sanitize import shown as safe
from dokimos.store import codemap_store as store
from dokimos.store import navigation as nav


def _prioritize(facts: list[str], caller_events: dict[str, bool], highlights: dict[str, str]) -> list[str]:
    """Keep caller clicks ahead of panel actions such as closing the panel."""
    first = sorted(caller_events, key=caller_events.__getitem__, reverse=True)[:4]
    first.extend(line for line in highlights.values() if line in facts)
    return list(dict.fromkeys(first + facts))


def _claim_tier(entry: store.Entry, label: str) -> Literal[0, 1, 2]:
    if label in {"expected", store.OBSERVED} or label.startswith("declared"):
        return 0
    return 1 if entry.fact.when else 2


class Explanation:
    def __init__(self, run: Run, g: store.SourceGraph) -> None:
        self.run, self.g = run, g
        self.wrappers, self.nodes, self.callers = (set[int]() for _ in range(3))
        self.focus: int | None = None
        self.field_owner: int | None = None
        self.setters: set[tuple[int, str]] = set()
        self.head, self.proof = list[str](), list[str]()
        self.facts: list[Fact] = []
        self.sites, self.keys, self.refs = (set[str]() for _ in range(3))
        self.claims: dict[str, tuple[store.Entry, str]] = {}
        self.highlights: dict[str, str] = {}

    def include(self, root: int, focus: int | None = None, reachable: set[int] | None = None) -> None:
        g = self.g
        origin = g.nodes[root]
        self.sites.update(g.roots({root}).values())
        self.head.append(f"Saved {fmt.title(origin.item)} ({safe(origin.site)}), parent coverage unchecked")
        if focus is None:
            self.nodes.update(g.walk({root}))
            self.head.extend(origin.readers.values())
            names, truncated = nav.page_memories(self.run.conn, declared_page_route(origin.item.name))
            if truncated:
                self.run.add_gap("Page hints truncated.")
            if names:
                self.head.append("Page memory, effects unknown: " + ", ".join(names))
        else:
            target = g.nodes[focus]
            self.head.append(f"Focus {safe(target.key)} ({safe(target.site)})")
            if reachable is None:
                reachable = focus_paths(g, root, {focus}, probe(g, {root}))
            if focus not in reachable:
                raise store.Partial("unverified route to focus")
            self._include_focus(focus, reachable)
        self.refs.add(self.citation(g.nodes[root if focus is None else focus]))

    def _include_focus(self, focus: int, reachable: set[int]) -> None:
        run, g = self.run, self.g
        self.focus = self.field_owner = focus
        run.kept = self.head.copy()
        run.note_unavailable(g, reachable)
        run.stage = "focus dependencies"
        parents = g.bound({focus}, reachable, reverse=True)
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
        if not any(e.action == "displays" for e in g.nodes[focus].item.effects):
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
        self._parent_inputs()

    def _used_names(self) -> set[str]:
        """Names the selection uses, with the parent bindings that feed them."""
        nodes = self.g.nodes
        selected = {nodes[i].item.name for i in self.nodes}
        uses = set[str]()
        for n in self.nodes:
            for e in nodes[n].item.effects:
                if n not in self.wrappers or e.action == "renders" and e.subject in selected:
                    uses.update(re.findall(r"\w+", " ".join((e.subject, e.value, e.when, e.binding))))
        feeds_by_name: dict[str, set[str]] = defaultdict(set)
        for e in (e for src in self.wrappers for e in nodes[src].item.effects):
            if e.action == "binds" or e.action == "calls" and e.binding:
                name = e.subject if e.action == "binds" else e.binding
                feeds_by_name[name].update(re.findall(r"\w+", e.value + " " + e.when))
        pending = list(uses)
        for name in pending:
            more = feeds_by_name.get(name, set()) - uses
            pending.extend(more)
            uses.update(more)
        return uses

    def _parent_inputs(self) -> None:
        """Only expand parent dependencies feeding a selected render, including props."""
        run, g = self.run, self.g
        uses = self._used_names()
        g.check()
        setters = {"set" + v[:1].upper() + v[1:] for v in uses}
        handlers = {n for src in self.wrappers for kind, n in g.out[src] if kind == "event"}
        g.get(handlers)
        run.note_unavailable(g, handlers)
        for n in handlers:
            subjects = {e.subject for e in g.nodes[n].item.effects if e.action == "sets"}
            self.setters.update((n, subject) for subject in subjects & setters)
        feeds = {n for n, _ in self.setters}
        for src in self.wrappers:
            names = self._inputs(g.nodes[src], uses)
            for kind, n in g.out[src]:
                if kind in {"call", "store", "api", "operation"} and n not in self.nodes:
                    if names.intersection([g.nodes[n].item.name, *g.nodes[n].item.aliases]):
                        feeds.add(n)
                    else:
                        run.add_gap("Other parent calls excluded. Check bindings if needed.")
        self.nodes.update(g.walk(feeds))

    def _inputs(self, node: store.Node, uses: set[str]) -> set[str]:
        """Report the calls whose results feed the selection, and return every name that does."""
        names = set()
        for effect in node.item.effects:
            if effect.binding in uses or effect.subject in uses:
                names.add(effect.subject)
                if effect.action in {"calls", "requests"} and effect.binding:
                    detail, withheld = describe_effect(effect)
                    at = safe(node.repo + ":" + node.path)
                    msg = f"Possible input {safe(effect.binding)} from {detail} ({at}:{effect.line})"
                    self.facts.append(Fact(msg, tier=fmt.effect_tier(effect, withheld)))
        return names

    def consumers(self, starts: set[int]) -> dict[int, str]:
        """Keep behavior through the nearest component, then only its path to the page."""
        run, g = self.run, self.g
        ancestors = g.walk(starts, reverse=True)
        owners = self._nearest_owners(starts, ancestors)
        self.wrappers.update(ancestors - owners - self.nodes)
        # When an editor is itself a parent, retain its actions without pulling in sibling views.
        related = {n for owner in owners for kind, n in g.out[owner] if kind != "render"}
        expanded = owners | g.walk(related)
        self.wrappers.difference_update(expanded)
        self.nodes.update(ancestors | expanded)
        run.note_unavailable(g, ancestors | expanded)
        return g.roots(ancestors)

    def _nearest_owners(self, starts: set[int], ancestors: set[int]) -> set[int]:
        seen = set(starts)
        pending = list(seen)
        for node in pending:
            if self.g.nodes[node].item.kind not in {"component", "route"}:
                above = {parent for _, parent in self.g.parents[node]} & ancestors - seen
                seen.update(above)
                pending.extend(above)
        return seen

    def citation(self, node: store.Node) -> str:
        return self.g.generation[:12] + "." + node.item.kind + ":" + safe(node.key)

    def _subjects(self, nodes: set[int]) -> None:
        for k in nodes:
            node = self.g.nodes[k]
            self.sites.add(node.key)
            self.keys.update(key for e in node.item.effects if (key := e.setting_key))

    def _expand(self) -> Contexts | None:
        """Follow settings to their editors and matching claims until neither adds more."""
        run, g = self.run, self.g
        seen = self.nodes.copy()
        self._subjects(seen)
        can_expand = self.keys or any(e.fact.subject in self.sites for e, _ in run.entries)
        contexts = self.checkpoint() if seen and can_expand else None
        settings: set[str] = set()
        dependencies: TopologicalSorter[str] = TopologicalSorter()
        while True:
            g.check()
            self._match_claims(dependencies)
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
                self._setting(key)
            self._subjects(self.nodes - seen)
            seen.update(self.nodes)
        try:
            dependencies.prepare()
        except CycleError:
            run.add_gap("Circular prerequisite. Independent support missing.")
        if not any(label == "expected" for _, label in self.claims.values()):
            run.add_gap("No reviewed expectation in scope.")
        run.stage = "conflict checks"
        return contexts

    def _match_claims(self, dependencies: TopologicalSorter[str]) -> None:
        found = store.matched_claims(self.run.entries, self.keys, self.sites, self.claims, self.keys)
        for entry, label, target in found:
            rendered = store.format_claim(entry, label)
            self.facts.append(Fact(rendered, tier=_claim_tier(entry, label)))
            self.proof.append(rendered)
            if target:
                dependencies.add(entry.fact.subject, target)

    def _setting(self, key: str) -> None:
        run, g, name = self.run, self.g, safe(key)
        writers, readers = store.setting_writers(g, key)
        if len(writers) > 1:
            run.add_gap("Multiple possible writers for " + name, flag="competing")
        if not writers | readers:
            hint = "Check a component or configured declaration."
            run.add_gap(f"No recognized setting access for {name}. {hint}")
        elif not writers:
            run.add_gap("No indexed writer for " + name)
        elif not readers:
            run.add_gap("No indexed reader for " + name)
        if not writers:
            return
        run.stage = "editor for " + name
        editors = self.consumers(writers)
        if not editors:
            run.add_gap("No mapped editor for " + name)
        for idx, path in sorted(editors.items(), key=lambda pair: pair[1]):
            route = safe(declared_page_route(path))
            self.facts.append(Fact(f"Possible editor {route} for {name} ({safe(g.nodes[idx].site)})"))

    def _selection(self) -> TraceSelection:
        nodes, wrappers, callers = map(frozenset, (self.nodes, self.wrappers, self.callers))
        return TraceSelection(nodes, wrappers, callers, frozenset(self.setters), self.focus, self.field_owner)

    def checkpoint(self) -> Contexts:
        """Save cited local effects before further expansion can exhaust the shared budget."""
        run, g = self.run, self.g
        contexts = paths(run, g, self.nodes)
        selection = self._selection()
        core = selection.core()
        ordered = sorted(self.nodes, key=lambda n: (n not in core, n != self.focus, g.nodes[n].key))
        collected = FactCollector(run, g, selection).collect(ordered, contexts, limit=40)
        # The editor may render the same panel under a different condition.
        self.highlights.update(collected.highlights)
        facts = [f.text for f in collected.facts]
        facts = _prioritize(facts, collected.caller_events, collected.highlights)
        kept, omitted = self.head[:3], max(0, len(facts) - 12)
        if omitted or collected.omitted:
            kept.append(f"partial: {omitted} local facts omitted. {collected.omitted} definitions unchecked.")
        run.kept = kept + facts[:12]
        return contexts

    def _note_conflicts(self) -> None:
        conflicts: dict[tuple[str, ...], set[str]] = defaultdict(set)
        for entry, label in self.run.entries:
            f = entry.fact
            if (f.subject not in self.keys and f.subject not in self.sites) or label == store.CODE_LEAD:
                continue
            family = "access" if f.relation in {"allows", "denies"} else f.relation
            if family not in {"access", "minimum", "maximum"}:
                continue
            group = conflicts[f.subject, f.target, f.scope, f.role, f.build, family]
            group.add(f.relation if family == "access" else str(f.bound))
            if f.bound is not None:
                group.update(self._coded_bounds(f))
        for (subj, target, *_), values in conflicts.items():
            if len(values) > 1:
                msg = f"Potential conflict for {safe(subj)} {safe(target)}. Compare scope and conditions."
                self.run.add_gap(msg, tier=1, flag="conflict")
        if any(label.startswith("declared") for _, label in self.claims.values()):
            self.run.add_gap("Check declarations against implementation for conflicts.")

    def _coded_bounds(self, fact: store.Record) -> set[str]:
        """Limits that the code applies to the field a claim bounds."""
        bounds = set[str]()
        operator = ">=" if fact.relation == "minimum" else "<="
        compared = re.compile(r"(?<![\w.])" + re.escape(fact.target) + r"\s*" + operator + r"\s*(\d+)\b")
        for idx in self.nodes:
            self.g.check()
            owner = self.g.nodes[idx]
            effects = owner.item.effects
            if owner.key == fact.subject or any(
                e.action in {"reads", "writes"} and e.subject == fact.subject for e in effects
            ):
                bounds.update(
                    value
                    for field, rule, value in owner.item.rules
                    if field == fact.target and rule == fact.relation[:3] and value.isdecimal()
                )
                bounds.update(value for e in effects for value in compared.findall(e.when))
        return bounds

    def _note_unresolved_files(self) -> None:
        sql = """SELECT DISTINCT w.repo_id,w.rel_path FROM code_nodes n
            JOIN code_nodes w ON w.repo_id=n.repo_id AND w.rel_path=n.rel_path AND w.kind='unresolved'
            WHERE n.node_id IN (SELECT value FROM json_each(?)) LIMIT 9"""
        nodes = msgspec.json.encode(list(self.nodes)).decode()
        for repo, path in self.run.conn.execute(sql, (nodes,)):
            self.run.add_gap("Unresolved file reference at " + safe(repo + ":" + path))

    def render(self) -> list[str]:
        run, g = self.run, self.g
        run.note_unavailable(g, self.nodes)
        size = len(self.nodes)
        contexts = self._expand()
        self._note_conflicts()
        g.check()
        self._note_unresolved_files()
        run.stage = "caller conditions"
        if contexts is None or size != len(self.nodes):
            contexts = paths(run, g, self.nodes)
        run.stage = "evidence"
        ordered = sorted(self.nodes, key=lambda i: (g.nodes[i].key, g.nodes[i].item.kind))
        collected = FactCollector(run, g, self._selection()).collect(ordered, contexts)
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
