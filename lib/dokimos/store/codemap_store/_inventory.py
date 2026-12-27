"""Project the whole Obligation Inventory behind one request from what a Dossier read."""

from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from itertools import chain

import msgspec

from dokimos.core.models import Effect
from dokimos.core.obligations import (
    EdgeSeed,
    ExistingTest,
    InventoryLimits,
    Kind,
    KnownFinding,
    Obligation,
    ObligationInventory,
    OmittedCounts,
    PageObligations,
    arrange,
    boundary_measure,
    derive_seeds,
    distinct,
    in_form,
    obligation,
    with_hidden,
)
from dokimos.core.sanitize import describe_effect, describe_rule, operation_kind, shown
from dokimos.store.codemap_store import _base
from dokimos.store.codemap_store._details import PageDetails
from dokimos.store.codemap_store._evidence import Entry, format_claim
from dokimos.store.codemap_store._impact import ImpactSearch
from dokimos.store.codemap_store._impact_code import ImpactCode
from dokimos.store.codemap_store._impact_match import CONDITIONS, Definition
from dokimos.store.codemap_store._impact_scope import Scope, unlinked_request
from dokimos.store.codemap_store._ranking import PageLead, Ranked, tentative_pages
from dokimos.store.codemap_store._setting_editors import EditorReader
from dokimos.store.codemap_store._specs import AssertionSummary

_CHANGES = frozenset({"transition", "throws", "sets"})
_SHOWS = frozenset({"binds", "displays"})
_UNREACHED = 1_000
type _Found = Iterator[tuple[int, Obligation]]
type _Siblings = dict[tuple[int, str, str, str], list[tuple[str, dict[str, str]]]]


class _Reach:
    """Which shown Pages lead to each definition, nearest first."""

    def __init__(self, scope: Scope) -> None:
        near: dict[int, dict[str, tuple[int, int]]] = defaultdict(dict)
        for order, (root, route) in enumerate(scope.pages.items()):
            for node, path in _base.paths_from(scope.graph, {root}).items():
                near[node][route] = min(near[node].get(route, (len(path), order)), (len(path), order))
        near |= {node: {route: (0, -1)} for node, route in scope.placed.items()}
        self._near = {node: sorted((rank, r) for r, rank in found.items()) for node, found in near.items()}

    def routes(self, nodes: Sequence[int]) -> tuple[str, ...]:
        near = sorted(chain.from_iterable(self._near.get(node, ()) for node in nodes))
        return tuple(dict.fromkeys(route for _, route in near))

    def rank(self, nodes: Sequence[int]) -> tuple[int, int]:
        """How far the nearest Page is, then how well that Page matched the request."""
        return min((self._near[node][0][0] for node in nodes if node in self._near), default=(_UNREACHED, 0))


def _declared(scope: Scope, claims: Sequence[tuple[Entry, str]]) -> _Found:
    """Claims sit with the code or Page they name. A moved line in the cited document changes nothing."""
    places = {f"{item.source}#{item.name}": node for node, item, _ in scope.code()}
    places |= {route: node for node, route in scope.pages.items()}
    for entry, label in claims:
        fact = msgspec.json.encode(msgspec.structs.replace(entry.fact, line=0)).decode()
        text = format_claim(entry, label)
        found = obligation("declaration", entry.spec.id, f"{label} {fact}", text, subject=entry.spec.purpose)
        yield places.get(entry.fact.subject, -1), found


def _siblings(scope: Scope) -> _Siblings:
    """Each control's slice of the saved rules, including repeated limits the index stores only once."""
    found: _Siblings = defaultdict(list)
    for node, symbol in scope.symbols.items():
        positions = range(len(symbol.rules))
        owners = {
            i: control for control in symbol.control_rules for i in positions[control.start : control.end]
        }
        fields: dict[tuple[str, int | None], dict[str, str]] = defaultdict(dict)
        for i, (field, rule, value) in enumerate(symbol.rules):
            control = owners.get(i)
            group = fields[field, control.start if control else None]
            if control and control.field_type:
                group["type"] = control.field_type
            if control or rule not in {"type", "step", "pattern"}:
                group.setdefault(rule, value)
            if control and i - control.start in control.lengths:
                group = {"type": "text"}
            found[node, field, rule, value].append((control.form_id if control else "", group))
    return found


def _rules(scope: Scope) -> _Found:
    siblings = _siblings(scope)
    for node, file, line, field, rule, value in scope.fields:
        found = obligation(
            "prerequisite" if rule == "authorize" else "rule",
            f"{file}#{scope.nodes[node].name}",
            f"{field} {rule} {value}",
            describe_rule(field, rule, value),
            source=shown(f"{file}:{line}"),
            subject=f"{field} {rule}",
        )
        if (rule in {"pattern", "regex"} and any(char.isspace() for char in value)) or (
            rule == "enum" and value != " ".join(value.split())
        ):
            found = with_hidden(found, value)
        groups = siblings.get((node, field, rule, value), [("", {})])
        variants = ((form, derive_seeds(rule, value, group)) for form, group in groups)
        for form, seeds in dict.fromkeys(variants):
            item = with_hidden(in_form(found, form), boundary_measure(seeds, rule))
            yield node, msgspec.structs.replace(item, seeds=seeds)


def _behavior(scope: Scope, details: bool) -> _Found:
    known = {(item.source, item.name) for _, item, _ in scope.code() if item.kind in CONDITIONS}
    for node, item, effects in sorted(scope.code(), key=lambda found: (found[1].source, found[1].line)):
        if details and item.kind == "operation":
            text = shown(item.name) + operation_kind(scope.symbols.get(node))
            yield node, obligation("request", item.source, text, text, source=item.anchor())
        if item.kind in CONDITIONS:
            kind: Kind = "prerequisite" if scope.required(node) else "condition"
            meaning = f"{item.kind} {item.name}"
            yield node, obligation(kind, item.source, meaning, scope.label(item), source=item.anchor())
        moves = [e for e in effects if e.action == "transition"]
        told = {(e.line, e.value) for e in moves}
        told.update((e.line, e.when) for e in moves if not scope.gated(e.when))
        for effect in effects:
            said = effect.when if effect.action == "event" else f"{effect.subject}({effect.value})"
            repeats = (effect.line, said) in told
            read = effect.action == "reads" and (item.source, effect.subject) in known
            if not repeats and not read and (found := _effect(scope, node, item, effect)):
                yield node, found


def _effect(scope: Scope, node: int, item: Definition, effect: Effect) -> Obligation | None:
    """What one saved effect asks a tester to check. Plain calls, renders and clicks ask nothing."""
    text = describe_effect(effect)[0]
    kind: Kind
    if effect.action == "requests":
        kind = "request"
        text = unlinked_request(effect, scope.graph.get(node, ()), scope.symbols) or text
    elif effect.action in _CHANGES:
        kind = "effect"
    elif effect.action in _SHOWS:
        kind = "display"
    elif scope.required(node, effect):
        kind = "prerequisite"
    elif effect.when and effect.action in {"event", "renders"}:
        kind = "condition"
    else:
        return None
    owner = shown(item.name)
    text = text if owner == "[withheld]" else f"{owner} {text}"
    meaning = " ".join((effect.action, effect.subject, effect.value, effect.when))
    found = obligation(kind, f"{item.source}#{item.name}", meaning, text, source=item.anchor(effect.line))
    return with_hidden(found, effect.hidden)


class _Pages:
    """Everything one inventory shows about its Pages apart from their Obligations."""

    def __init__(self, details: Mapping[int, PageDetails], limits: InventoryLimits) -> None:
        self._details, self._limits = details, limits
        self.gaps: list[str] = []
        self.lost_tests = self.lost_findings = 0

    def show(self, leads: tuple[PageLead, ...], scope: Scope, reach: _Reach) -> tuple[PageObligations, ...]:
        views: dict[str, dict[str, int]] = defaultdict(dict)
        for node, item, _ in scope.code():
            for route in reach.routes([node]) if item.kind == "component" else ():
                views[route][shown(item.name)] = node
        return tuple(self._page(lead, tuple(views[lead.page.route_pattern])) for lead in leads)

    def _page(self, lead: PageLead, views: tuple[str, ...]) -> PageObligations:
        found = self._details[lead.page.page_id]
        samples, controls = (found.samples, found.controls) if self._limits.details else ([], [])
        if len(samples) > 100 or len(controls) > 100:
            self.gaps.append("Gap: Additional route samples or controls omitted.")
        return PageObligations(
            lead.page.route_pattern,
            lead.reason,
            lead.component,
            views,
            tests=tuple(self._tests(found)),
            findings=tuple(self._findings(found)),
            samples=tuple(samples[:100]),
            controls=tuple(controls[:100]),
            frame=shown(lead.page.frame_chain) if self._limits.details and lead.page.frame_chain else "",
        )

    def _tests(self, found: PageDetails) -> Iterator[ExistingTest]:
        kept = found.linked[: self._limits.tests]
        self.lost_tests += found.tests - len(kept)
        for spec in kept:
            summary = found.checks.get(spec, AssertionSummary((), 0))
            file = f"{spec.repo}:{spec.file}" if spec.repo else spec.file
            yield ExistingTest(file, spec.title, spec.line, spec.revision, summary.checks, summary.more)

    def _findings(self, found: PageDetails) -> Iterator[KnownFinding]:
        kept = [*found.active[: self._limits.findings], *found.fixed[: self._limits.fixed_findings]]
        self.lost_findings += len(found.active) + len(found.fixed) - len(kept)
        for row in kept:
            yield KnownFinding(row.finding_id, row.status, row.severity, row.title)


def _placed(scope: Scope, reach: _Reach, found: list[tuple[int, Obligation]]) -> list[tuple[str, Obligation]]:
    """Give each Obligation its nearest Page and note the others.

    What a control shows or allows comes first, then whatever is closest to a Page.
    """
    repeats: dict[tuple[str, str, tuple[EdgeSeed, ...]], list[int]] = defaultdict(list)
    for node, item in found:
        repeats[item.id, item.digest, item.seeds].append(node)
    named = distinct((repeats[item.id, item.digest, item.seeds], item) for _, item in found)
    placed = []
    for nodes, item in sorted(
        named, key=lambda pair: (not scope.control_state(pair[0]), reach.rank(pair[0]))
    ):
        home, *also = reach.routes(nodes) or ("",)
        placed.append((home, msgspec.structs.replace(item, also=tuple(also))))
    return placed


class InventoryPages(msgspec.Struct, frozen=True):
    """The Pages an inventory covers, the routes its limit left out and what to say about the rest.

    `whole` keeps the code that none of these Pages reaches.
    """

    leads: tuple[PageLead, ...]
    more: tuple[str, ...]
    notes: tuple[str, ...]
    search: ImpactSearch
    whole: bool


def inventory_pages(ranked: Ranked, notes: tuple[str, ...], *, only_direct: bool) -> InventoryPages:
    """`only_direct` leaves a ticket's tentative Pages out and names them in a note."""
    every, more, direct = ranked.pages.leads, ranked.pages.more, ranked.search.direct_routes
    if not only_direct:
        return InventoryPages(every, more, notes, ranked.search, True)
    leads = tuple(lead for lead in every if lead.direct)
    tentative = (lead.page.route_pattern for lead in every if not lead.direct)
    notes += tentative_pages(chain(tentative, (route for route in more if route not in direct)))
    more = tuple(route for route in more if route in direct)
    return InventoryPages(leads, more, notes, ranked.search, len(leads) == len(every))


def project(
    found: InventoryPages,
    code: ImpactCode,
    declared: Sequence[tuple[Entry, str]],
    editors: EditorReader,
    details: Mapping[int, PageDetails],
    limits: InventoryLimits,
) -> ObligationInventory:
    """Everything the saved map holds about these Pages, cut only at the limits and counted there."""
    scope = Scope(code, [(lead.page, lead.node) for lead in found.leads], whole=found.whole)
    claims, keys = scope.claims(declared)
    editors.read(keys)
    writers = editors.saved.of(keys)
    reach = _Reach(scope)
    pages = _Pages(details, limits)
    shown_pages = pages.show(found.leads, scope, reach)
    obligations = [
        *_declared(scope, claims),
        *_rules(scope),
        *_behavior(scope, limits.details),
        *(
            (-1, obligation("prerequisite", site.rpartition(":")[0], text, text, source=site))
            for text, site in writers
            if site
        ),
    ]
    gaps = (
        *found.notes,
        *found.search.gaps,
        *found.search.notes,
        *pages.gaps,
        *(text for text, site in writers if not site),
    )
    inventory = ObligationInventory(
        pages=shown_pages,
        gaps=tuple(filter(None, gaps)),
        omitted=OmittedCounts(tests=pages.lost_tests, findings=pages.lost_findings),
        omitted_routes=found.more,
    )
    return arrange(inventory, _placed(scope, reach, obligations), limits)
