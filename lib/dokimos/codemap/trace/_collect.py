"""Read the saved effects, rules and gaps of the definitions that one explanation covers."""

from collections.abc import Iterable

import msgspec

from dokimos.codemap.trace import _format as fmt
from dokimos.codemap.trace._contexts import Context, Contexts, bind
from dokimos.codemap.trace._format import Fact
from dokimos.codemap.trace._run import Run
from dokimos.core.models import Effect
from dokimos.core.sanitize import describe_effect
from dokimos.core.sanitize import shown as safe
from dokimos.store.codemap_store import Node, SourceGraph

_CANDIDATES = frozenset(
    "operation fragment handler consumer worker resolver validator input api store".split()
)
_BOUND = {"sets", "writes", "returns", "throws", "requests", "displays", "reads"}


class Collected(msgspec.Struct):
    facts: list[Fact] = []
    proof: list[str] = []
    caller_events: dict[str, bool] = {}
    highlights: dict[str, str] = {}
    has_events: bool = False
    omitted: int = 0


class _Cited(msgspec.Struct):
    """A definition with its display name and citations."""

    node: Node
    name: str
    site: str
    file: str


class TraceSelection(msgspec.Struct, frozen=True):
    """The definitions in one explanation and the part each one plays."""

    nodes: frozenset[int]
    wrappers: frozenset[int]
    callers: frozenset[int]
    setters: frozenset[tuple[int, str]]
    focus: int | None
    field_owner: int | None

    def core(self) -> frozenset[int]:
        """The focus, its display, its callers and the handlers that change what it shows."""
        found = self.callers | {n for n, _ in self.setters}
        return found.union(n for n in (self.focus, self.field_owner) if n is not None)


class FactCollector(msgspec.Struct, frozen=True):
    """Collect facts for one selection without changing it. Gaps go straight to the run."""

    run: Run
    g: SourceGraph
    selection: TraceSelection

    def collect(self, ordered: list[int], contexts: Contexts, *, limit: int | None = None) -> Collected:
        """Read each definition's saved facts. Past the limit, stop at the first one outside the core."""
        core = self.selection.core()
        found = Collected()
        for i, node_id in enumerate(ordered):
            if limit is not None and len(found.facts) >= limit and node_id not in core:
                found.omitted = len(ordered) - i
                break
            self.g.check()
            node = self.g.nodes[node_id]
            at = _Cited(node, fmt.title(node.item), safe(node.site), safe(node.repo + ":" + node.path))
            found.proof.append(f"{node.item.kind} {at.name} ({at.site})")
            found.proof.extend(node.readers.values())
            if node_id not in self.g.unavailable:
                self._links(at, found)
                self._definition(at, contexts.get(node_id, ()), found)
        return found

    def _links(self, at: _Cited, found: Collected) -> None:
        run, g, node = self.run, self.g, at.node
        if node.item.kind == "api" and len([e for e in node.item.effects if e.action == "handles"]) != 1:
            run.add_gap(f"Endpoint {at.name} method or action ambiguous. Check owner.", flag="ambiguous")
        run.note_unavailable(g, g.alternatives[node.id])
        for candidate in g.alternatives[node.id]:
            run.add_gap("Possible definition " + safe(g.nodes[candidate].key))
        for label, location in g.wrapped[node.id]:
            run.add_gap(label + " at " + safe(location), tier=1)
        for issue in g.unmatched[node.id]:
            run.add_issue(issue, at.site)
        for kind, idx in g.out[node.id]:
            if idx in self.selection.nodes:
                other = g.nodes[idx]
                found.proof.append(f"  {safe(kind)} → {fmt.title(other.item)} ({safe(other.site)})")

    def _definition(self, at: _Cited, callers: Iterable[Context], found: Collected) -> None:
        run, item = self.run, at.node.item
        helpers = run.cfg.map.permission_helpers
        conditional = any(kind == "guard" for kind, _ in item.refs)
        guards = self.g.queries.guard_lines(at.node.id) if conditional else {}
        found.facts.extend(fmt.guard_facts(item, guards, at.file, at.site, at.name, helpers))
        if item.ambiguous:
            run.add_gap("Rules withheld for merged definitions at " + at.site, tier=1, flag="withheld")
            return
        wrapper = at.node.id in self.selection.wrappers
        if not wrapper:
            found.facts.extend(Fact(f"{at.name} calls {safe(c)} ({at.file}:{n})") for n, c in item.clients)
        for effect in item.effects:
            if not (wrapper and self._outside(at.node.id, effect)):
                self._effect(at, effect, callers, found)
        actions = {e.action for e in item.effects}
        by_key = any(e.action == "sets" and "===" in e.when and ".key" in e.when for e in item.effects)
        if not wrapper and "requests" in actions and not by_key:
            run.add_gap("Response ordering unverified at " + at.site)
        if item.kind == "component" and not any(e.action == "renders" and e.when for e in item.effects):
            found.facts.append(Fact(f"Component {at.name} ({at.site})", tier=3))
        rules = fmt.format_rules(item)
        found.proof.extend("  " + rule for rule in rules)
        found.facts.extend(Fact(f"{at.name} {rule} ({at.site})") for rule in rules)
        if item.kind in _CANDIDATES and not rules:
            found.facts.append(Fact(f"Candidate {item.kind} {at.name} ({at.site})", tier=3))

    def _outside(self, node_id: int, effect: Effect) -> bool:
        """A wrapper contributes its events and the renders that lead to the selection."""
        if effect.action == "renders":
            linked = {n for _, n in self.g.out[node_id]} & self.selection.nodes
            return all(self.g.nodes[n].item.name != effect.subject for n in linked)
        return effect.action in {"requests", "calls", "displays", "writes"}

    def _effect(self, at: _Cited, effect: Effect, callers: Iterable[Context], found: Collected) -> None:
        detail, withheld = describe_effect(effect)
        line = f"{at.name} {detail} ({at.file}:{effect.line})"
        found.proof.append(line)
        if effect.action == "event":
            found.has_events = True
            if at.node.id in self.selection.callers:
                found.caller_events[line] = effect.subject.endswith(".onClick")
        unknown = effect.has_unknown and not withheld
        if effect.action not in {"calls", "renders"} or effect.when:
            variants = [Fact(line, tier=fmt.effect_tier(effect, withheld))]
            if effect.action in _BOUND and callers:
                variants, unclear = self._variants(at, effect, variants[0], callers)
                unknown = unknown or unclear
                found.proof.extend(v.text for v in variants if v.text != line)
            found.facts.extend(variants)
            if self._highlighted(at.node.id, effect):
                found.highlights.setdefault(effect.action, variants[0].text)
        if unknown:
            self.run.add_gap("Unsupported expression at " + at.site)

    @staticmethod
    def _variants(
        at: _Cited, effect: Effect, plain: Fact, callers: Iterable[Context]
    ) -> tuple[list[Fact], bool]:
        """Restate an effect for each caller, and say whether any restatement has an unknown part."""
        variants, unknown = [], False
        for context in sorted(callers):
            bound = bind(effect, at.node.item.parameters, context)
            if (bound.when, bound.value, bound.subject) == (effect.when, effect.value, effect.subject):
                variants.append(plain)
                continue
            detail, withheld = describe_effect(bound)
            text = f"Via caller {at.name} {detail} ({at.file}:{effect.line})"
            variants.append(Fact(text, tier=fmt.effect_tier(bound, withheld)))
            unknown |= bound.has_unknown and not withheld
        return variants, unknown

    def _highlighted(self, node_id: int, effect: Effect) -> bool:
        chosen = self.selection
        match effect.action:
            case "displays":
                return node_id == chosen.field_owner
            case "returns" | "throws":
                return node_id == chosen.focus and bool(effect.when)
            case "renders" if chosen.focus is not None:
                return node_id in chosen.callers and effect.subject == self.g.nodes[chosen.focus].item.name
            case "sets":
                return (node_id, effect.subject) in chosen.setters
        return False
