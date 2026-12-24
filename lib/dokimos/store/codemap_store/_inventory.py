"""Read the whole Obligation Inventory behind one request from a validated snapshot."""

import sqlite3
from collections import defaultdict
from collections.abc import Iterator, Sequence
from itertools import chain

import msgspec

from dokimos.core.config import WorkspaceConfig
from dokimos.core.models import Effect
from dokimos.core.obligations import (
    ExistingTest,
    InventoryLimits,
    Kind,
    KnownFinding,
    Obligation,
    ObligationInventory,
    OmittedCounts,
    PageObligations,
    TicketTerms,
    arrange,
    derive_seeds,
    distinct,
    obligation,
    with_hidden,
)
from dokimos.core.sanitize import describe_effect, describe_rule, operation_kind, shown
from dokimos.store import db
from dokimos.store.codemap_store import _base, _batch
from dokimos.store.codemap_store._evidence import GENERATION, Entry, format_claim
from dokimos.store.codemap_store._impact import ImpactSearch
from dokimos.store.codemap_store._impact_match import CONDITIONS, Definition
from dokimos.store.codemap_store._impact_scope import Scope, setting_editors, unlinked_request
from dokimos.store.codemap_store._packet import (
    PacketPages,
    PageLead,
    find_pages,
    read_evidence,
    tentative_pages,
)
from dokimos.store.codemap_store._specs import AssertionSummary, read_assertions
from dokimos.store.findings import page_findings
from dokimos.store.navigation import linked_tests, page_hints

_CHANGES = frozenset({"transition", "throws", "sets"})
_SHOWS = frozenset({"binds", "displays"})
_UNREACHED = 1_000
type _Found = Iterator[tuple[int, Obligation]]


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


def _rules(scope: Scope) -> _Found:
    fields: dict[tuple[int, str], dict[str, str]] = defaultdict(dict)
    for node, _, _, field, rule, value in scope.fields:
        fields[node, field].setdefault(rule, value)
    for node, file, line, field, rule, value in scope.fields:
        found = obligation(
            "prerequisite" if rule == "authorize" else "rule",
            f"{file}#{scope.nodes[node].name}",
            f"{field} {rule} {value}",
            describe_rule(field, rule, value),
            source=shown(f"{file}:{line}"),
            subject=f"{field} {rule}",
        )
        seeds = derive_seeds(rule, value, fields[node, field])
        yield node, msgspec.structs.replace(found, seeds=seeds)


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

    def __init__(self, conn: sqlite3.Connection, limits: InventoryLimits) -> None:
        self._conn, self._limits = conn, limits
        self.gaps: list[str] = []
        self.lost_tests = self.lost_findings = 0

    def read(self, leads: tuple[PageLead, ...], scope: Scope, reach: _Reach) -> tuple[PageObligations, ...]:
        views: dict[str, dict[str, int]] = defaultdict(dict)
        for node, item, _ in scope.code():
            for route in reach.routes([node]) if item.kind == "component" else ():
                views[route][shown(item.name)] = node
        return tuple(self._page(lead, tuple(views[lead.page.route_pattern])) for lead in leads)

    def _page(self, lead: PageLead, views: tuple[str, ...]) -> PageObligations:
        route = lead.page.route_pattern
        samples, controls = list[str](), list[str]()
        if self._limits.details:
            samples, controls, _ = page_hints(self._conn, lead.page.page_id, route, "", limit=101)
            if len(samples) > 100 or len(controls) > 100:
                self.gaps.append("Gap: Additional route samples or controls omitted.")
        return PageObligations(
            route,
            lead.reason,
            lead.component,
            views,
            tests=tuple(self._tests(lead.page.page_id)),
            findings=tuple(self._findings(route)),
            samples=tuple(samples[:100]),
            controls=tuple(controls[:100]),
            frame=shown(lead.page.frame_chain) if self._limits.details and lead.page.frame_chain else "",
        )

    def _tests(self, page_id: int) -> Iterator[ExistingTest]:
        count, specs = linked_tests(self._conn, page_id)
        kept = specs[: self._limits.tests]
        self.lost_tests += count - len(kept)
        checks = read_assertions(self._conn, kept)
        for spec in kept:
            summary = checks.get(spec, AssertionSummary((), 0))
            file = f"{spec.repo}:{spec.file}" if spec.repo else spec.file
            yield ExistingTest(file, spec.title, spec.line, spec.revision, summary.checks, summary.more)

    def _findings(self, route: str) -> Iterator[KnownFinding]:
        active, fixed = page_findings(self._conn, route)
        kept = [*active[: self._limits.findings], *fixed[: self._limits.fixed_findings]]
        self.lost_findings += len(active) + len(fixed) - len(kept)
        for row in kept:
            yield KnownFinding(row.finding_id, row.status, row.severity, row.title)


def _placed(scope: Scope, reach: _Reach, found: list[tuple[int, Obligation]]) -> list[tuple[str, Obligation]]:
    """Give each Obligation its nearest Page and note the others.

    What a control shows or allows comes first, then whatever is closest to a Page.
    """
    repeats: dict[tuple[str, str], list[int]] = defaultdict(list)
    for node, item in found:
        repeats[item.id, item.digest].append(node)
    named = distinct((repeats[item.id, item.digest], item) for _, item in found)
    placed = []
    for nodes, item in sorted(
        named, key=lambda pair: (not scope.control_state(pair[0]), reach.rank(pair[0]))
    ):
        home, *also = reach.routes(nodes) or ("",)
        placed.append((home, msgspec.structs.replace(item, also=tuple(also))))
    return placed


def _only_direct(found: PacketPages, search: ImpactSearch) -> tuple[PacketPages, int | None, tuple[str, ...]]:
    direct = search.direct_routes
    leads = tuple(lead for lead in found.leads if lead.page.route_pattern in direct)
    routes = chain((page.route_pattern for page in search.pages), search.more)
    notes = tentative_pages(route for route in routes if route not in direct)
    count = len(leads) if len(leads) < len(found.leads) else None
    return (
        msgspec.structs.replace(found, leads=leads, notes=(*found.notes, *notes)),
        count,
        tuple(route for route in search.more if route in direct),
    )


def read_inventory(
    conn: sqlite3.Connection,
    cfg: WorkspaceConfig,
    targets: list[str],
    *,
    keywords: TicketTerms = TicketTerms(),  # noqa: B008 - frozen value
    synced: _batch.SyncResult | None = None,
    limits: InventoryLimits = InventoryLimits(),  # noqa: B008 - frozen value
) -> ObligationInventory:
    """Everything the saved map holds about these targets, cut only at the limits and counted there."""
    declared, notice = read_evidence(conn, cfg, synced)
    ticket = bool(keywords.query or keywords.explicit or keywords.words)
    found, search = find_pages(conn, targets, keywords, top=limits.pages, inventory=ticket)
    found, count, more = _only_direct(found, search) if ticket else (found, None, search.more)
    scope = Scope(conn, search, count, cfg.map.permission_helpers)
    claims, keys = scope.claims(declared)
    editors = setting_editors(conn, keys)
    reach = _Reach(scope)
    pages = _Pages(conn, limits)
    shown_pages = pages.read(found.leads, scope, reach)
    obligations = [
        *_declared(scope, claims),
        *_rules(scope),
        *_behavior(scope, limits.details),
        *(
            (-1, obligation("prerequisite", site.rpartition(":")[0], text, text, source=site))
            for text, site in editors
            if site
        ),
    ]
    gaps = (
        notice,
        found.notice,
        *found.notes,
        *search.gaps,
        *search.notes,
        *pages.gaps,
        *(text for text, site in editors if not site),
    )
    inventory = ObligationInventory(
        generation=db.meta(conn, GENERATION),
        pages=shown_pages,
        gaps=tuple(filter(None, gaps)),
        omitted=OmittedCounts(tests=pages.lost_tests, findings=pages.lost_findings),
        omitted_routes=more,
    )
    return arrange(inventory, _placed(scope, reach, obligations), limits)
