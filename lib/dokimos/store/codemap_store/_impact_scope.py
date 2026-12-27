"""Describe the chain, Candidate Rules and prerequisites behind ranked Pages, from code already read."""

from collections import defaultdict
from collections.abc import Iterable, Iterator, Sequence
from functools import cached_property

from dokimos.core.endpoints import matches
from dokimos.core.models import REDIRECTS, Effect, Symbol
from dokimos.core.sanitize import (
    access_check,
    describe_effect,
    describe_rule,
    operation_kind,
    readable,
    shown,
    shown_pattern,
)
from dokimos.store.codemap_store import _base
from dokimos.store.codemap_store._claims import matched_claims
from dokimos.store.codemap_store._evidence import Entry, format_claim
from dokimos.store.codemap_store._impact import StepHint
from dokimos.store.codemap_store._impact_code import ImpactCode
from dokimos.store.codemap_store._impact_match import CONDITIONS, Definition, label
from dokimos.store.codemap_store._pages import Impact, ImpactedPage, Rule, Step, Target
from dokimos.store.codemap_store._path_guard import guarded_routes
from dokimos.store.codemap_store._setting_editors import SettingEditors

_SETTINGS = frozenset({"flag", "storage_key"})


def _claims(
    keys: set[str], pages: set[str], declared: Sequence[tuple[Entry, str]]
) -> list[tuple[Entry, str]]:
    """Claims about this code, requirements first. Adds the settings they need to `keys`."""
    claims: dict[str, tuple[Entry, str]] = {}
    needed: set[str] = set()
    while list(matched_claims(declared, keys, pages, claims, needed)):
        keys.update(needed)
    return sorted(claims.values(), key=lambda claim: claim[0].spec.purpose != "requirement")


def unlinked_request(effect: Effect, destinations: Iterable[int], symbols: dict[int, Symbol]) -> str:
    if effect.value not in {"POST", "PUT", "PATCH", "DELETE"}:
        return ""
    if any(
        (api := symbols.get(dst))
        and api.kind == "api"
        and api.category == effect.value
        and matches(api.name, effect.subject)
        for dst in destinations
    ):
        return ""
    path = "?" if effect.subject == "?" else shown_pattern(effect.subject)
    condition = f" if {readable(effect.when) or 'condition withheld'}" if effect.when else ""
    return f"Unlinked request {effect.value} {path}{condition}"


class Scope:
    """The code behind these Pages, each with its declaration. `whole` keeps code none of them reaches."""

    def __init__(
        self, code: ImpactCode, pages: Sequence[tuple[ImpactedPage, int | None]], *, whole: bool = True
    ) -> None:
        self._code, self._search = code, code.search
        self._shown = tuple(page for page, _ in pages)
        self.graph = code.search.graph
        self.pages = {node: page.route_pattern for page, node in pages if node}
        self._near = _base.paths_from(self.graph, set(self.pages))
        found = code.search.reachable.items()
        self._reachable = {n: path for n, path in found if whole or n in self._near}
        known = code.search.root_nodes.keys() | self._reachable.keys() | self.pages.keys()
        self.nodes = {node: item for node, item in code.nodes.items() if node in known}
        self.symbols = {node: symbol for node, symbol in code.symbols.items() if node in known}

    def impact(self, more: tuple[str, ...] = ()) -> Impact:
        """What a lookup shows of these Pages, beside the routes of those left out."""
        search = self._search
        steps = tuple(self._step(node, item, hint) for node, item, hint in self._steps())
        rules = tuple(rule for _, rule in self._rules)
        return Impact(self._shown, more, search.gaps, search.notes, steps, rules, search.visited)

    def _steps(self) -> Iterator[tuple[int, Definition, StepHint]]:
        for node, item in self.nodes.items():
            if node in self._reachable and item.kind not in CONDITIONS:
                if hint := self._search.hints.get(node):
                    yield node, item, hint

    def prerequisites(
        self, declared: Sequence[tuple[Entry, str]], editors: SettingEditors
    ) -> tuple[str, ...]:
        """Claims, access checks, settings, requests and conditional actions behind the Pages."""
        claims, keys = self.claims(declared)
        return (
            *(format_claim(entry, label) for entry, label in claims),
            *self._page_lines(),
            *(f"{text} ({site})" if site else text for text, site in editors.of(keys)),
            *self._unlinked(),
            *self._actions(),
        )

    def claims(self, declared: Sequence[tuple[Entry, str]]) -> tuple[list[tuple[Entry, str]], set[str]]:
        """Claims about this code, and the settings the code and those claims depend on."""
        keys = {f"{item.source}#{item.name}" for _, item, _ in self.code()}
        keys.update(key for _, _, effects in self.code() for e in effects if (key := e.setting_key))
        return _claims(keys, set(self.pages.values()), declared), keys

    def code(self) -> Iterator[tuple[int, Definition, Sequence[Effect]]]:
        for node, item in self.nodes.items():
            if node in self._reachable:
                symbol = self.symbols.get(node)
                yield node, item, symbol.effects if symbol else ()

    def _page(self, node: int) -> str:
        near = self.pages[self._near[node][0]] if node in self._near else ""
        return self.placed.get(node, near)

    def _distance(self, node: int) -> tuple[bool, int]:
        if node in self.placed:
            return False, 0
        return node not in self._near, len(self._near.get(node) or self._reachable[node])

    def _gate(self, node: int) -> bool:
        """Whether the node's own line moves to its Page's prerequisites.

        A storage key keeps its line, which alone says where the code reads it.
        """
        near = node in self._near or node in self.placed
        return near and self.required(node) and self.nodes[node].kind != "storage_key"

    def required(self, node: int, effect: Effect | None = None) -> bool:
        """Whether a definition, or one effect of it, is a prerequisite.

        These are the settings and flags the code reads, the roles it checks, and the guards that
        refuse a request or redirect the user. A link can lead to a definition past the reported
        depth, which was never read.
        """
        if effect:
            if effect.action == "renders" and effect.when and effect.subject in REDIRECTS:
                return True
            conditional = effect.action in {"event", "renders"} and self.gated(effect.when)
            return conditional or effect.action == "reads" and bool(effect.setting_key)
        item, symbol = self.nodes.get(node), self.symbols.get(node)
        if not item or item.kind != "guard":
            return item is not None and item.kind in _SETTINGS
        return bool(symbol and symbol.reason) or self.gated(item.name)

    def gated(self, condition: str) -> bool:
        return access_check(condition, self._code.helpers)

    def control_state(self, nodes: Iterable[int]) -> bool:
        """Whether a definition says when a control is disabled, hidden, required or renamed."""
        return any(
            self.nodes[node].kind == "guard" and bool(self.symbols[node].category)
            for node in nodes
            if node in self.nodes and node in self.symbols
        )

    @cached_property
    def placed(self) -> dict[int, str]:
        """Each guard whose own path check names one mapped Page, when that Page is shown.

        The guard belongs to that Page alone, wherever its code is used.
        """
        shown_routes = set(self.pages.values())
        named = {n: guarded_routes(i.name, self._code.mapped) for n, i, _ in self.code() if i.kind == "guard"}
        return {n: route for n, r in named.items() if len(r) == 1 and (route := r.pop()) in shown_routes}

    @cached_property
    def fields(self) -> list[tuple[int, str, int, str, str, str]]:
        """Each saved field rule as its definition, file, line, field, rule and value."""
        return [row for row in self._code.fields if row[0] in self._reachable]

    @cached_property
    def _rules(self) -> list[tuple[int, Rule]]:
        return [*self._constraints(), *self._conditions()]

    def _constraints(self) -> list[tuple[int, Rule]]:
        found = []
        for node, file, line, field, rule, value in self.fields:
            text = f"{describe_rule(field, rule, value)} ({shown(f'{file}:{line}')})"
            page, path = self._page(node), file.partition(":")[2]
            found.append((node, Rule(page, text, "field", field, path, rule == "authorize" and bool(page))))
        return found

    def _conditions(self) -> list[tuple[int, Rule]]:
        """Conditions nearest a shown Page come first, so a full section keeps them."""
        rules = []
        for node, item in self.nodes.items():
            if item.kind in CONDITIONS and node in self._reachable:
                symbol = self.symbols.get(node)
                category = symbol.category if symbol and symbol.category else item.kind
                name = item.name.partition(f" {category} if ")[0] if category != item.kind else ""
                text = f"{self.label(item)} ({item.anchor()})"
                rule = Rule(self._page(node), text, category, name, item.source, self._gate(node))
                rules.append((self._distance(node), node, rule))
        for node in sorted(self.pages.keys() & self.nodes.keys()):
            item = self.nodes[node]
            for effect in symbol.effects if (symbol := self.symbols.get(node)) else ():
                if effect.action == "renders" and effect.when:
                    text = f"{describe_effect(effect)[0]} ({item.anchor(effect.line)})"
                    gate = self.required(node, effect)
                    rule = Rule(self.pages[node], text, "renders", effect.subject, item.source, gate)
                    rules.append(((False, 0), node, rule))
        return [(node, rule) for _, node, rule in sorted(rules, key=lambda row: row[0])]

    @staticmethod
    def label(item: Definition) -> str:
        return ("" if item.kind == "guard" else f"{item.kind} ") + label(item.kind, item.name)

    def _step(self, node: int, item: Definition, hint: StepHint) -> Step:
        symbol, label_text = self.symbols.get(node), self.label(item)
        callers: tuple[str, ...] = ()
        reads: list[str] = []
        if item.kind == "api" and symbol:
            label_text = _base.api_name(symbol)
            if found := self._code.callers.get(node):
                callers = found.lines
        if item.kind == "function" and symbol:
            reads = [
                f"{item.name} {describe_effect(e)[0]} ({item.anchor(e.line)})"
                for e in symbol.effects
                if e.action == "reads"
            ]
        conditions: dict[str, str] = {}
        if hint.declared and symbol and not symbol.ambiguous:
            conditions = {e.subject: e.when for e in symbol.effects if e.action == "renders" and e.when}
        return Step(
            hint.marker + label_text,
            item.anchor(),
            operation_kind(symbol),
            tuple(
                Target(marker + name, conditions.get(name, ""), self._gate(n))
                for n, marker, name in hint.targets
            ),
            callers,
            tuple(reads),
            hint.hops,
            hint.named,
        )

    def _page_lines(self) -> Iterator[str]:
        gates: dict[int, list[str]] = defaultdict(list)
        for node, rule in self._rules:
            if rule.gate and self.nodes[node].kind != "flag":
                gates[node].append(rule.text)
        reads: dict[int, set[str]] = defaultdict(set)
        flags: set[str] = set()
        for node, item, effects in self.code():
            reads[node].update(e.subject for e in effects if e.setting_key and e.action == "reads")
            if item.kind == "flag":
                flags.add(item.name)
                reads[node].add(item.name)
        for page, route in self.pages.items():
            seen = _base.reachable(self.graph, {page})
            if names := sorted({x for n in seen for x in reads.get(n, ())}):
                listed = (("flag " if x in flags else "") + shown(x) for x in names)
                yield f"{route} reads " + ", ".join(listed)
            here = (n for n in dict.fromkeys([*seen, *self.placed]) if self.placed.get(n, route) == route)
            if gated := dict.fromkeys(text for n in here for text in gates.get(n, ())):
                yield f"{route} gated by " + "; ".join(gated)

    def _unlinked(self) -> Iterator[str]:
        known = dict(self.symbols)
        for node, _, _ in self._steps():
            if callers := self._code.callers.get(node):
                known |= callers.symbols
        for node, item, effects in self.code():
            for effect in effects:
                if effect.action == "requests" and (
                    detail := unlinked_request(effect, self.graph.get(node, ()), known)
                ):
                    yield f"{detail} ({item.anchor(effect.line)})"

    def _actions(self) -> list[str]:
        """Conditional actions, those nearest a Page and those on events first."""
        actions = set()
        for node, item, effects in self.code():
            far, hops = self._distance(node)
            for e in effects:
                if e.when and (e.action == "event" or e.action == "renders" and item.kind != "route"):
                    text = f"{shown(item.name)} {describe_effect(e)[0]} ({item.anchor(e.line)})"
                    actions.add(((far, e.action != "event", hops, e.line), text))
        return [text for _, text in sorted(actions)]
