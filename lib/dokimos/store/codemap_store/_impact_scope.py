"""Read the chain, Candidate Rules and prerequisites behind ranked Pages."""

import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Iterator, Sequence
from functools import cached_property
from typing import TYPE_CHECKING

import msgspec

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
from dokimos.store.codemap_store import _base, _graph
from dokimos.store.codemap_store import _impact_edges as edges
from dokimos.store.codemap_store._claims import matched_claims, setting_writers
from dokimos.store.codemap_store._evidence import Entry, format_claim
from dokimos.store.codemap_store._impact_match import label
from dokimos.store.codemap_store._pages import Impact, Rule, Step, Target
from dokimos.store.codemap_store._path_guard import guarded_routes

if TYPE_CHECKING:
    from dokimos.store.codemap_store._impact import RankedPages

CONDITIONS = frozenset({"guard", "flag", "query_param", "storage_key"})
_SETTINGS = frozenset({"flag", "storage_key"})
_SUMMARIES = msgspec.json.encode(["api", "route", "function", "operation", *sorted(CONDITIONS)]).decode()


class Definition(msgspec.Struct, frozen=True):
    kind: str
    name: str
    source: str
    line: int

    def anchor(self, line: int | None = None) -> str:
        return shown(f"{self.source}:{self.line if line is None else line}")


class Summaries:
    """Definitions read so far, and the summaries needed from them."""

    def __init__(self, cur: sqlite3.Cursor) -> None:
        self._cur = cur
        self.nodes: dict[int, Definition] = {}
        self.symbols: dict[int, Symbol] = {}

    def load(self, nodes: Iterable[int], *, every_kind: bool = False) -> None:
        known = self.symbols if every_kind else self.nodes
        if not (missing := set(nodes) - known.keys()):
            return
        for node, kind, name, repo, path, line, attrs in self._cur.execute(
            """SELECT node_id,kind,name,repo_id,rel_path,line,
                      CASE WHEN (? OR kind IN (SELECT value FROM json_each(?)))
                           AND length(attrs) BETWEEN 1 AND ? THEN attrs END FROM code_nodes
            WHERE node_id IN (SELECT value FROM json_each(?)) ORDER BY node_id""",
            (every_kind, _SUMMARIES, _base.MAX_SUMMARY, _base.ids(missing)),
        ):
            self.nodes[node] = Definition(kind, name, f"{repo}:{path}", line)
            if attrs:
                self.symbols[node] = _base.SYM_DECODER.decode(attrs)


def setting_editors(conn: sqlite3.Connection, keys: set[str]) -> list[tuple[str, str]]:
    """Code that can write these settings, as a description and where it is."""
    graph = _graph.SourceGraph(conn, "", max_nodes=8000, max_links=32000, check=lambda: None)
    writers = {node for key in keys if "#" not in key for node in setting_writers(graph, key)[0]}
    found = []
    try:
        for node in sorted(writers):
            routes = graph.roots(graph.walk({node}, reverse=True))
            editor = ", ".join(sorted({shown(path) for path in routes.values()})) or "unmapped"
            owner = graph.nodes[node]
            for effect in owner.item.effects:
                if effect.action == "writes" and effect.setting_key in keys:
                    source = shown(f"{owner.repo}:{owner.path}:{effect.line}")
                    found.append((f"Possible editor {editor} {describe_effect(effect)[0]}", source))
    except _graph.Partial:
        found.append(("Additional setting writers unverified. Run trace.", ""))
    return found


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
    def __init__(self, ranked: "RankedPages", count: int | None, helpers: tuple[str, ...]) -> None:
        self._ranked, self._count, self._conn = ranked, count, ranked.conn
        self._helpers = helpers
        self.graph = ranked.graph
        self.pages = {p["node_id"]: p["route_pattern"] for p in ranked.chosen[:count] if p["node_id"]}
        self._near = _base.paths_from(self.graph, set(self.pages))
        reachable = ranked.reachable
        if count is not None:
            reachable = {n: path for n, path in reachable.items() if n in self._near}
        self._reachable = reachable
        ranked.summaries.load(reachable.keys() | self.pages.keys())
        self.nodes, self.symbols = ranked.summaries.nodes, ranked.summaries.symbols

    def impact(self) -> Impact:
        ranked, count = self._ranked, self._count
        steps = tuple(
            self._step(node, item)
            for node, item in self.nodes.items()
            if node in self._reachable and node not in ranked.found.hidden and item.kind not in CONDITIONS
        )
        pages = ranked.pages[:count]
        omitted = tuple(p.route_pattern for p in ranked.pages[len(pages) :])
        return Impact(
            pages,
            omitted + ranked.more,
            (edges.SHARED_GAP,) if ranked.capped else (),
            tuple(sorted(ranked.found.notes)),
            steps,
            tuple(rule for _, rule in self._rules),
            len(ranked.found.labels),
        )

    def prerequisites(self, declared: Sequence[tuple[Entry, str]]) -> tuple[str, ...]:
        """Claims, access checks, settings, requests and conditional actions behind the Pages."""
        claims, keys = self.claims(declared)
        return (
            *(format_claim(entry, label) for entry, label in claims),
            *self._page_lines(),
            *(f"{text} ({site})" if site else text for text, site in setting_editors(self._conn, keys)),
            *self._unlinked(),
            *self._actions(),
        )

    def claims(self, declared: Sequence[tuple[Entry, str]]) -> tuple[list[tuple[Entry, str]], set[str]]:
        """Claims about this code, and the settings the code and those claims depend on."""
        self._ranked.summaries.load(self._reachable, every_kind=True)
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
        return access_check(condition, self._helpers)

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
        named = {n: guarded_routes(i.name, self._mapped) for n, i, _ in self.code() if i.kind == "guard"}
        return {n: route for n, r in named.items() if len(r) == 1 and (route := r.pop()) in self._shown}

    @cached_property
    def _shown(self) -> set[str]:
        return set(self.pages.values())

    @cached_property
    def _mapped(self) -> list[str]:
        rows = self._conn.execute("SELECT DISTINCT route_pattern FROM pages JOIN page_nodes USING(page_id)")
        return [route for (route,) in rows]

    @property
    def gaps(self) -> tuple[str, ...]:
        """What the search for these Pages could not settle."""
        capped = (edges.SHARED_GAP,) if self._ranked.capped else ()
        return (*capped, *sorted(self._ranked.found.notes))

    @cached_property
    def fields(self) -> list[tuple[int, str, int, str, str, str]]:
        """Each saved field rule as its definition, file, line, field, rule and value."""
        return self._conn.execute(
            """SELECT node_id,repo_id||':'||rel_path,line,field,rule,value
            FROM schema_constraints JOIN code_nodes USING(node_id)
            WHERE node_id IN (SELECT value FROM json_each(?))
            ORDER BY repo_id,rel_path,line,field,rule,id""",
            (_base.ids(self._reachable),),
        ).fetchall()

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

    def _step(self, node: int, item: Definition) -> Step:
        found, markers = self._ranked.found, self._ranked.links.markers
        symbol, label_text = self.symbols.get(node), self.label(item)
        callers: list[str] = []
        reads: list[str] = []
        if item.kind == "api" and symbol:
            label_text = _base.api_name(symbol)
            if node in found.endpoints:
                callers = _base.api_callers(self._conn, node, symbol, self.symbols)
        if item.kind == "function" and symbol:
            reads = [
                f"{item.name} {describe_effect(e)[0]} ({item.anchor(e.line)})"
                for e in symbol.effects
                if e.action == "reads"
            ]
        primary = self._ranked.primary.get(node)
        marker = self._ranked.annotated.get(node, markers(primary or self._reachable[node]))
        conditions = self._route_conditions(node, symbol)
        links = [(n, found.labels[n]) for n in self.graph.get(node, ()) if n not in found.hidden]
        return Step(
            marker + label_text,
            item.anchor(),
            operation_kind(symbol),
            tuple(
                Target(markers((node, n)) + name, conditions.get(name, ""), self._gate(n))
                for n, name in links
            ),
            tuple(callers),
            tuple(reads),
            len(primary) if primary else None,
            node in found.anchors,
        )

    def _route_conditions(self, node: int, symbol: Symbol | None) -> dict[str, str]:
        ranked = self._ranked
        if (
            node not in ranked.roots
            or not symbol
            or ranked.declarations[ranked.roots[node]] != 1
            or symbol.ambiguous
        ):
            return {}
        return {e.subject: e.when for e in symbol.effects if e.action == "renders" and e.when}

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
        for node, item, effects in self.code():
            for effect in effects:
                if effect.action == "requests" and (
                    detail := unlinked_request(effect, self.graph.get(node, ()), self.symbols)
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
