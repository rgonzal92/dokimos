"""Read-only Source Map explanations and proofs. Never derive intent from an implementation."""

import re
import sqlite3
import time
from collections import defaultdict
from collections.abc import Callable, Iterable
from collections.abc import Set as AbstractSet
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import Literal

import msgspec

from dokimos.codemap.graph import ACTIONS, FILLER, FOCUS, GapTier, Graph, Node, Partial, StatusFlag, words
from dokimos.codemap.impact import api_callers, api_label
from dokimos.core.config import WorkspaceConfig
from dokimos.core.endpoints import matches as endpoint_matches
from dokimos.core.models import Effect
from dokimos.core.sanitize import PRIVATE, evidence_text, fence, shown_pattern
from dokimos.core.sanitize import shown as safe
from dokimos.store import codemap_store as store
from dokimos.store import evidence
from dokimos.store.evidence import Entry, check_label, fingerprint
from dokimos.store.findings import normalize_route

STATUS_ORDER: tuple[StatusFlag, ...] = ("offline", "stale", "withheld", "ambiguous", "competing", "conflict")
_RULE_VALUES = {"", "true", "false", "String", "Int", "Boolean", "Float", "ID"}
_EFFECT_ACTIONS = {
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
}


class Budget(msgspec.Struct, frozen=True):
    timeout: float | None = None
    max_nodes: int = 8000
    max_links: int = 32000
    max_settings: int = 256
    started: float | None = None
    clock: Callable[[], float] = time.monotonic

    def __post_init__(self) -> None:
        if (
            (self.timeout is not None and self.timeout < 0)
            or self.max_nodes < 1
            or self.max_links < 0
            or self.max_settings < 0
        ):
            raise ValueError("Budget limits must be non-negative")


DEFAULT_BUDGET = Budget()


class _Gap(msgspec.Struct, frozen=True):
    text: str
    tier: GapTier = 2
    flag: StatusFlag | None = None


class _Fact(msgspec.Struct, frozen=True):
    text: str
    tier: Literal[0, 1, 2, 3] = 2


class _Collected(msgspec.Struct):
    facts: list[_Fact]
    proof: list[str]
    caller_events: dict[str, bool]
    highlights: dict[str, str]
    has_events: bool
    omitted: int


class _Run:
    """Mutable per-query execution state, kept strictly out of Graph."""

    def __init__(self, budget: Budget, *, continuing: bool) -> None:
        self.budget = budget
        self.clock = budget.clock
        self.started = self.clock() if budget.started is None else budget.started
        self.timeout_s = budget.timeout if budget.timeout is not None else (1.0 if continuing else 0.25)
        self.deadline = self.started + self.timeout_s
        self.stage = "lookup"
        self.kept: list[str] = []
        self.gaps: dict[str, _Gap] = {}
        self.entries: list[tuple[Entry, str]] = []

    def check(self) -> None:
        if self.clock() > self.deadline:
            raise Partial(f"{int(round(self.timeout_s * 1000))} ms deadline")

    def add_gap(self, text: str, tier: GapTier = 2, flag: StatusFlag | None = None) -> None:
        prior = self.gaps.get(text)
        if prior is None:
            self.gaps[text] = _Gap(text, tier, flag)
        elif tier < prior.tier or (flag is not None and prior.flag is None):
            self.gaps[text] = _Gap(text, min(tier, prior.tier), prior.flag or flag)

    def has_partial_gap(self) -> bool:
        return any(gap.tier == 0 for gap in self.gaps.values())

    def note_unavailable(self, g: Graph, keys: set[int]) -> None:
        for idx in g.unavailable.keys() & keys:
            node = g.nodes[idx]
            self.add_gap(
                f"partial: {g.unavailable[idx]} for {safe(node.item.kind)} at {safe(node.site)}. "
                "Route and conditions unverified, conflict checks incomplete. Check source.",
                tier=0,
            )


def _title(node: Node) -> str:
    if node.item.kind not in {"api", "route"}:
        return safe(node.item.name)
    return shown_pattern(normalize_route(node.item.name.partition(" ")[0]))


def _rules(node: Node) -> list[str]:
    result = []
    for field, kind, value in node.item.rules:
        if kind in {"guard_branch", "authorize"}:
            result.append("guard present" if kind == "guard_branch" else "authorization required")
        elif kind in {"required", "optional"} and value in _RULE_VALUES:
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


def _describe(effect: Effect) -> tuple[str, bool]:
    if effect.action not in _EFFECT_ACTIONS:
        raise ValueError("Invalid effect")
    detail = " ".join(filter(None, [effect.action, effect.subject, effect.value]))
    if effect.when:
        detail += " if " + effect.when
    if PRIVATE.search(detail) or not re.fullmatch(r"[\w .?!,()/&|<>=-]{1,520}", detail):
        return "condition or effect withheld", True
    return detail, False


def _has_unknown(effect: Effect) -> bool:
    return any("?" in part.replace("??", "") for part in (effect.subject, effect.value, effect.when))


def _claim(entry: Entry, label: str) -> str:
    f = entry.fact
    scope = "/".join(filter(None, [f.scope, f.role, f.build]))
    bound = f" {f.bound}" if f.bound is not None else ""
    cond = " if " + f.when.render() if f.when else ""
    return (
        f"{label} [{entry.spec.id} {scope}] {safe(f.subject)} {f.relation} {f.target}{bound}{cond}"
        f" because {f.reason} ({safe((entry.spec.source_repo or entry.spec.repo) + ':' + f.source)}:{f.line})"
    )


def _memories(run: _Run, g: Graph, path: str) -> list[str]:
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
        run.add_gap("Page hints truncated.")
    names.extend(safe(name) for page, name in macros[:2000] if page == row[0])
    return ["Page memory, effects unknown: " + ", ".join(names[:8])] if names else []


def _substitute(text: str, args: dict[str, str]) -> str:
    if not args:
        return text
    # Never substitute a member name or a literal setting key.
    return re.sub(r"\w+\([\w.]*\)|(?<![\w.])\w+(?![\w(])", lambda m: args.get(m[0], m[0]), text)


def _paths(run: _Run, g: Graph, selected: set[int]) -> dict[int, set[tuple[str, tuple[str, ...]]]]:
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
    def __init__(self, run: _Run, g: Graph) -> None:
        self.run = run
        self.g = g
        self.head: list[str] = []
        self.facts: list[_Fact] = []
        self.proof: list[str] = []
        self.sites: set[str] = set()
        self.wrappers: set[int] = set()
        self.keys: set[str] = set()
        self.nodes: set[int] = set()
        self.refs: set[str] = set()
        self.focus: int | None = None
        self.field_owner: int | None = None
        self.callers: set[int] = set()
        self.selection_setters: set[tuple[int, str]] = set()
        self.highlights: dict[str, str] = {}
        self.expected = False
        self.has_declared = False

    def _collect(
        self,
        ordered: list[int],
        contexts: dict[int, set[tuple[str, tuple[str, ...]]]],
        *,
        core: AbstractSet[int] = frozenset(),
        non_core_limit: int | None = None,
    ) -> _Collected:
        """Read-only node collector shared by local checkpoints and final rendering."""
        run, g = self.run, self.g
        facts: list[_Fact] = []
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
            site = safe(node.site)
            name = _title(node)
            defn = f"{item.kind} {name} ({site})"
            proof_lines.append(defn)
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
                    proof_lines.append(f"  {safe(kind)} → {_title(other)} ({safe(other.site)})")
            for kind, ref in item.refs:
                if kind == "guard":
                    facts.append(_Fact(f"Guard present ({site})", tier=3))
                elif kind in {"storage_key", "query_param", "flag"}:
                    facts.append(_Fact(f"{kind} {safe(ref)} ({site})", tier=2))
            if item.ambiguous:
                run.add_gap("Rules withheld for merged definitions at " + site, tier=1, flag="withheld")
                continue
            if node.id not in self.wrappers:
                for line_no, called in item.clients:
                    facts.append(
                        _Fact(
                            f"{name} calls {safe(called)} ({safe(node.repo + ':' + node.path)}:{line_no})",
                            tier=2,
                        )
                    )
            details = _rules(node)
            for effect in item.effects:
                if node.id in self.wrappers:
                    if effect.action in {"requests", "calls", "displays", "writes"}:
                        continue
                    if effect.action == "renders" and not any(
                        n in self.nodes and g.nodes[n].item.name == effect.subject for _, n in g.out[node.id]
                    ):
                        continue
                has_events |= effect.action == "event"
                detail, withheld = _describe(effect)
                line = f"{name} {detail} ({safe(node.repo + ':' + node.path)}:{effect.line})"
                base_tier: Literal[1, 2] = (
                    1 if (not withheld and effect.when) or effect.action == "event" else 2
                )
                if effect.action == "event" and node.id in self.callers:
                    caller_events[line] = effect.subject.endswith(".onClick")
                proof_lines.append(line)
                if not withheld and _has_unknown(effect):
                    run.add_gap("Unsupported expression at " + site)
                if effect.action in {"calls", "renders"} and not effect.when:
                    continue
                variants: list[_Fact] = []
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
                        subject = (
                            _substitute(effect.subject, args)
                            if effect.action in {"returns", "displays"}
                            else effect.subject
                        )
                        if (when, value, subject) == (effect.when, effect.value, effect.subject):
                            variants.append(_Fact(line, tier=base_tier))
                        else:
                            bound = Effect(effect.line, effect.action, subject, value, when)
                            bound_detail, bound_withheld = _describe(bound)
                            at = safe(node.repo + ":" + node.path) + ":" + str(effect.line)
                            bound_tier: Literal[1, 2] = (
                                1 if (not bound_withheld and bound.when) or bound.action == "event" else 2
                            )
                            variants.append(
                                _Fact(f"Via caller {name} {bound_detail} ({at})", tier=bound_tier)
                            )
                            if not bound_withheld and _has_unknown(bound):
                                variant_unknown = True
                if variants:
                    facts.extend(variants)
                    proof_lines.extend(v.text for v in variants if v.text != line)
                else:
                    facts.append(_Fact(line, tier=base_tier))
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
                facts.append(_Fact(f"Component {name} ({site})", tier=3))
            for rule in details:
                proof_lines.append("  " + rule)
                facts.append(_Fact(f"{name} {rule} ({site})", tier=2))
            if (
                item.kind
                in {"operation", "fragment", "handler", "resolver", "validator", "input", "api", "store"}
                and not details
            ):
                facts.append(_Fact("Candidate " + defn, tier=3))

        return _Collected(facts, proof_lines, caller_events, highlights, has_events, omitted)

    def include(self, root: int, focus: int | None = None, reachable: set[int] | None = None) -> None:
        run, g = self.run, self.g
        origin = g.nodes[root]
        self.head.append(f"Saved {_title(origin)} ({safe(origin.site)}), parent coverage unchecked")
        if focus is not None:
            self.focus = self.field_owner = focus
            target = g.nodes[focus]
            self.head.append(f"Focus {safe(target.key)} ({safe(target.site)})")
            parents = {focus}
            pending = [focus]
            if reachable is None:
                reachable = g.focus_paths(root, {focus}, g.raw("forward", {root}, 65))
            if focus not in reachable:
                raise Partial("unverified route to focus")
            run.kept = self.head.copy()
            run.note_unavailable(g, reachable)
            run.stage = "focus dependencies"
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
            self.checkpoint()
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
                    self.checkpoint()
            run.stage = "parent inputs and handlers"
            self.parent_inputs()
        else:
            self.nodes.update(g.walk({root}))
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
                        detail, withheld = _describe(effect)
                        tier: Literal[1, 2] = 1 if (not withheld and effect.when) else 2
                        self.facts.append(
                            _Fact(
                                f"Possible input {safe(effect.binding)} from {detail} "
                                f"({safe(g.nodes[src].repo + ':' + g.nodes[src].path)}:{effect.line})",
                                tier=tier,
                            )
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
                        run.add_gap("Other parent calls excluded. Check bindings if needed.")
        self.nodes.update(g.walk(feeds))

    def consumers(self, starts: set[int]) -> dict[int, str]:
        """Keep behavior through the nearest component, then only its path to the page."""
        run, g = self.run, self.g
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
        run.note_unavailable(g, ancestors | expanded)
        return g.roots(ancestors)

    def citation(self, node: Node) -> str:
        return self.g.generation[:12] + "." + node.item.kind + ":" + safe(node.key)

    def expand(self) -> None:
        run, g = self.run, self.g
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
            for entry, label in run.entries:
                f = entry.fact
                if entry.spec.id in seen_records or f.subject not in self.sites | self.keys:
                    continue
                seen_records.add(entry.spec.id)
                if label == "expected":
                    self.expected = True
                if label.startswith("declared"):
                    self.has_declared = True
                rendered = _claim(entry, label)
                tier: Literal[0, 1, 2] = (
                    0
                    if label in {"expected", "observed"} or label.startswith("declared")
                    else 1
                    if f.when
                    else 2
                )
                self.facts.append(_Fact(rendered, tier=tier))
                self.proof.append(rendered)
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
            run.stage = "setting prerequisites"
            if len(settings) > run.budget.max_settings:
                raise Partial(f"settings {len(settings)} > {run.budget.max_settings}")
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
                if writers and not editors:
                    run.add_gap("No mapped editor for " + safe(key))
                for idx, path in sorted(editors.items(), key=lambda pair: pair[1]):
                    self.facts.append(
                        _Fact(
                            f"Possible editor {safe(normalize_route(path))} for {safe(key)} "
                            f"({safe(g.nodes[idx].site)})",
                            tier=2,
                        )
                    )
        try:
            dependencies.prepare()
        except CycleError:
            run.add_gap("Circular prerequisite. Independent support missing.")
        if not self.expected:
            run.add_gap("No reviewed expectation in scope.")
        run.stage = "conflict checks"

    def checkpoint(self) -> None:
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

    def render(self) -> list[str]:
        run, g = self.run, self.g
        run.note_unavailable(g, self.nodes)
        if self.nodes and (
            self.keys
            or run.entries
            or any(e.action in {"reads", "writes"} for k in self.nodes for e in g.nodes[k].item.effects)
        ):
            self.checkpoint()
        self.expand()
        conflicts: dict[tuple[str, ...], set[str]] = defaultdict(set)
        for entry, label in run.entries:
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
                run.add_gap(
                    f"Potential conflict for {safe(subject)} {safe(target)}. Compare scope and conditions.",
                    tier=1,
                    flag="conflict",
                )
        if self.has_declared:
            run.add_gap("Check declarations against implementation for conflicts.")
        g.check()
        if self.nodes:
            for repo, path in g.conn.execute(
                """SELECT DISTINCT w.repo_id,w.rel_path FROM code_nodes n
                JOIN code_nodes w ON w.repo_id=n.repo_id AND w.rel_path=n.rel_path AND w.kind='unresolved'
                WHERE n.node_id IN (SELECT value FROM json_each(?)) LIMIT 9""",
                (store.ids(self.nodes),),
            ):
                run.add_gap("Unresolved file reference at " + safe(repo + ":" + path))
        run.stage = "caller conditions"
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


def _choices(g: Graph, keys: set[int]) -> list[str]:
    g.get(keys, headers=True)
    return sorted(
        {g.nodes[i].item.kind + ":" + safe(g.nodes[i].key) for i in keys if g.nodes[i].item.kind in FOCUS}
    )[:5]


def _candidates_for(g: Graph, focus: str, probe: set[int]) -> set[int]:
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
                """SELECT n.node_id FROM code_fts JOIN code_nodes n ON n.node_id=code_fts.rowid
                   WHERE code_fts MATCH ? AND n.name=? AND n.kind IN
                   ('component','store','operation','fragment','symbol','function') LIMIT 101""",
                (f'name:"{focus}"', focus),
            )
        else:
            # Punctuation and Unicode names may not produce a searchable token.
            rows = g.conn.execute(
                """SELECT node_id FROM code_nodes WHERE name=? AND kind IN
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


def _find_phrase(run: _Run, g: Graph, phrase: str) -> tuple[tuple[int, int] | None, list[str]]:
    if len(phrase) > 160:
        raise ValueError("Narrow the phrase")
    phrase = re.sub(r"(?i)^(?:generate\s+)?smoke tests?\s+(?:for\s+)?", "", phrase.strip())
    terms = words(phrase) - FILLER
    if not terms or len(terms) > 8:
        return None, ["Specify a component, feature or control."]
    primary = g.search_ids(terms, True, run.add_gap) if len(terms) > 1 and not terms & ACTIONS else set()
    matches = primary or g.search_ids(terms, False, run.add_gap)
    reasons: list[tuple[int, str]] = []
    qualified: dict[int, int] = {}
    ancestors: dict[int, set[int]] = {}
    uncertain = run.has_partial_gap()
    g.get(matches, headers=True)
    run.kept = ["Possible match " + safe(g.nodes[i].key) for i in sorted(matches)[:5]]
    for candidate in sorted(matches):
        parents = g.walk({candidate}, reverse=True, render=bool(primary))
        run.note_unavailable(g, parents)
        ancestors[candidate] = parents
        node = g.nodes[candidate]
        routes = g.roots(parents)
        if any(candidate in group for group in g.alternatives.values()):
            run.add_gap("Ambiguous search binding. Check a qualified definition.", flag="ambiguous")
            uncertain = True
        if not routes:
            if len(parents) > 1:
                uncertain = True
            elif primary:
                run.add_gap("No mapped render for " + safe(node.key))
            reasons.append((0, "Unmapped lead " + safe(node.key)))
            continue
        if (
            len(routes) > 1
            or parents & g.contested
            or any(kind == "render" and src in parents and dst in parents for src, kind, dst in g.tentative)
        ):
            uncertain = True
            run.add_gap("Ambiguous route or binding. Check a qualified definition.", flag="ambiguous")
        for root, path in routes.items():
            branch = {root} | g.descend_render(root, parents)
            covered = set().union(*(words(g.nodes[k].item.name) for k in branch))
            hit = words(node.item.name) & terms
            score = len(terms & covered) * 10 + len(hit)
            if not primary and not hit:
                score = 1
            reasons.append(
                (
                    -score,
                    f"{safe(normalize_route(path))}  {safe(node.key)}  "
                    + ("name match" if hit else "path or alias lead"),
                )
            )
            if primary and terms <= covered:
                qualified[candidate] = root
    # Only fold descendants that have no independent path to a route.
    choices = set(qualified)
    for child in qualified:
        for parent in (ancestors[child] & qualified.keys()) - {child}:
            reachable = set()
            todo = [child]
            for k in todo:
                if k == parent or k in reachable:
                    continue
                reachable.add(k)
                todo.extend(n for kind, n in g.parents[k] if kind == "render")
            if parent in ancestors[child] and not g.roots(reachable):
                choices.discard(child)
    if len(choices) == 1 and not uncertain:
        focus = next(iter(choices))
        return (qualified[focus], focus), []
    if primary:
        for candidate in sorted(g.search_ids(terms, False, run.add_gap) - primary):
            parents = g.walk({candidate}, reverse=True)
            node = g.nodes[candidate]
            run.note_unavailable(g, parents)
            for path in g.roots(parents).values():
                reasons.append(
                    (
                        -len(words(node.item.name) & terms),
                        f"{safe(normalize_route(path))}  {safe(node.key)}  possible match",
                    )
                )
    leads = g.control_leads(terms, run.add_gap) + [s for _, s in sorted(reasons)]
    if not leads:
        return None, ["No match in indexed vocabulary. Check a name or route."]
    return None, ["Choose a Page or definition."] + list(dict.fromkeys(leads))[:5]


def _lookup(
    run: _Run, g: Graph, target: str, focus: str | None = None, *, phrase: bool = False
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
        if not roots and not focus:
            lines: list[str] = []
            for idx, name in g.conn.execute(
                "SELECT node_id,name FROM code_nodes WHERE kind='api' ORDER BY name,repo_id,rel_path,line"
            ):
                g.check()
                if not endpoint_matches(name, target):
                    continue
                if len(lines) >= 50:
                    run.add_gap("partial: additional endpoint matches omitted", tier=0)
                    break
                g.get([idx])
                endpoint = g.nodes[idx]
                if idx in g.unavailable:
                    run.note_unavailable(g, {idx})
                    continue
                lines.append(api_label(endpoint.item, safe(endpoint.site)))
                lines.extend(api_callers(g.conn, idx, endpoint.item))
            if lines:
                return [
                    "Saved HTTP actions and possible callers. Runtime routing unverified.",
                    *lines,
                ], False
        if len(roots) != 1:
            g.get(roots, headers=True)
            leads = [safe(g.nodes[i].key) for i in roots]
            return (
                ["Competing roots. Check the definition."]
                if roots
                else ["No source root. Check nested routes or refresh."]
            ) + sorted(leads)[:5] + notes, True
        root = next(iter(roots))
        run.stage = "page"
        g.get(roots)
        run.note_unavailable(g, roots)
        run.kept = [f"Saved {_title(g.nodes[root])} ({safe(g.nodes[root].site)})"]
        report.head.extend(notes)
        if focus:
            run.stage = "focus selection"
            probe = g.raw("forward", roots, 65)
            leads = _choices(g, g.raw("forward", roots, 6) if len(probe) > 6 else probe)
            run.kept.extend("Possible " + lead for lead in leads)
            options = _candidates_for(g, focus, probe)
            reachable = g.focus_paths(root, options, probe) if options else set()
            options.intersection_update(reachable)
            if len(options) != 1:
                run.note_unavailable(
                    g, reachable | roots | {n for src in reachable for n in g.alternatives[src]}
                )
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
        detail, _ = _describe(effect)
        report.head.append(
            f"Possible guard {safe(node.item.name)} {detail} "
            f"({safe(node.repo + ':' + node.path)}:{effect.line})"
        )
    run.kept = report.head.copy()


def _subject(run: _Run, g: Graph, key: str, *, criterion: bool) -> list[str]:
    report = _Explanation(run, g)
    check_label(key)
    if criterion:
        entries = [e for e, label in run.entries if label == "expected" and e.spec.id == key]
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
                _possible_guards(report, key)
            elif not starts:
                report.head.append(
                    "A display field or column may have no setting. Try a dotted name or component."
                )
    if "#" not in key:
        affected = {key}
        while True:
            more = {
                e.fact.subject
                for e, label in run.entries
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


def _proof_lines(run: _Run, g: Graph, reference: str, page: int) -> list[str]:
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


def _format_reply(
    lines: list[str],
    gaps: Iterable[_Gap],
    started: float,
    clock: Callable[[], float],
    short: bool,
    stop: str = "",
    scope: str = "",
    cursor: str | None = None,
    *,
    timed_out: bool = False,
) -> str:
    """Pure bounded reply renderer over typed gaps. Zero English prefix checks."""
    cap = 1200 if short else 3000
    body: list[str] = []
    gap_list = sorted(gaps, key=lambda g: g.text)
    grouped: dict[str, list[_Gap]] = defaultdict(list)
    for gap in gap_list:
        grouped[gap.text.partition(" at ")[0]].append(gap)
    ranked_notices: list[tuple[int, str]] = []
    for group in grouped.values():
        tier = min(item.tier for item in group)
        label = "Gap: " + group[0].text + (f" (+{len(group) - 1} more)" if len(group) > 1 else "")
        ranked_notices.append((tier, label))
    ranked_notices.sort(key=lambda pair: pair[0])
    notices = [label for _, label in ranked_notices]
    limit = 2 if short else 6
    present = {gap.flag for gap in gap_list if gap.flag is not None}
    flags = [flag for flag in STATUS_ORDER if flag in present]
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
    elapsed = max(0, int((clock() - started) * 1000))
    return f"{wrapped}\nmap saved freshness=unchecked bytes={len(wrapped.encode())} ms={elapsed}"


def _open_graph(conn: sqlite3.Connection, cfg: WorkspaceConfig, run: _Run) -> Graph:
    generation, roots = store.check_workspace(conn, cfg)
    if any(not p.is_dir() for p in roots.values()):
        run.add_gap("Historical only. Source offline.", tier=1, flag="offline")
    if store.has_knowledge_gaps(conn):
        run.add_gap("Missing or stale evidence input. Check declarations.", flag="stale")
    entry_gaps: set[str] = set()
    run.entries = evidence.read_entries(
        conn,
        roots,
        cfg.knowledge,
        entry_gaps,
        {repo.id: Path(repo.root).expanduser() for repo in cfg.repos},
    )
    for msg in entry_gaps:
        if msg.startswith("Reviewed"):
            run.add_gap(msg, tier=1, flag="withheld")
        else:
            run.add_gap(msg, flag="stale")
    return Graph(
        conn,
        generation,
        max_nodes=run.budget.max_nodes,
        max_links=run.budget.max_links,
        check=run.check,
    )


def _execute(
    conn: sqlite3.Connection,
    cfg: WorkspaceConfig,
    *,
    budget: Budget,
    cursor: str | None,
    scope_parts: tuple[object, ...] | None,
    compress: bool,
    action: Callable[[_Run, Graph], tuple[list[str], bool]],
) -> str:
    run = _Run(budget, continuing=bool(cursor))
    g: Graph | None = None
    stop = ""
    scope = ""
    try:
        g = _open_graph(conn, cfg, run)
        g.compress = compress
        if scope_parts is not None:
            scope = g.generation[:12] + fingerprint(g.generation, *scope_parts)
        run.check()
        lines, short = action(run, g)
        run.check()
        return _format_reply(
            lines, run.gaps.values(), run.started, run.clock, short, scope=scope, cursor=cursor
        )
    except Partial as exc:
        stop = str(exc)
    except sqlite3.OperationalError as exc:
        if exc.sqlite_errorcode == sqlite3.SQLITE_INTERRUPT:
            stop = "database time limit"
        else:
            raise
    if g:
        run.note_unavailable(g, set(g.nodes) - g.headers)
        if g.contested or any(g.alternatives.values()):
            run.add_gap("ambiguous bindings", flag="ambiguous")
    stage = run.stage if g else "workspace checks (state unknown)"
    return _format_reply(
        run.kept if g else [],
        run.gaps.values(),
        run.started,
        run.clock,
        not g or len(run.kept) <= 1,
        f"partial: {stage} stopped ({stop}). Remaining dependencies and conflict checks incomplete. "
        "Check a cited location or specify a definition.",
        scope,
        cursor,
        timed_out=stop.endswith(("ms deadline", "database time limit")),
    )


def explain(
    conn: sqlite3.Connection,
    cfg: WorkspaceConfig,
    target: str,
    *,
    kind: Literal["route", "phrase", "setting", "criterion"] = "route",
    focus: str | None = None,
    cursor: str | None = None,
    budget: Budget = DEFAULT_BUDGET,
) -> str:
    """Explain a saved route, phrase, setting, or reviewed criterion."""
    if focus is not None and (kind != "route" or not focus):
        raise ValueError("Use --focus with a route")

    def action(run: _Run, g: Graph) -> tuple[list[str], bool]:
        if kind in {"route", "phrase"}:
            return _lookup(run, g, target, focus, phrase=kind == "phrase")
        return _subject(run, g, target, criterion=kind == "criterion"), False

    return _execute(
        conn,
        cfg,
        budget=budget,
        cursor=cursor,
        scope_parts=(kind, target, focus),
        compress=kind in {"route", "phrase"},
        action=action,
    )


def proof(
    conn: sqlite3.Connection,
    cfg: WorkspaceConfig,
    citation: str,
    *,
    page: int = 1,
    budget: Budget = DEFAULT_BUDGET,
) -> str:
    """Expand one cited proof page without forwarding-call compression."""
    return _execute(
        conn,
        cfg,
        budget=budget,
        cursor=None,
        scope_parts=None,
        compress=False,
        action=lambda run, g: (_proof_lines(run, g, citation, page), False),
    )
