"""Read the chain, Candidate Rules and prerequisites behind ranked Pages."""

import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Iterator, Sequence
from functools import cached_property
from typing import TYPE_CHECKING

import msgspec

from dokimos.core.endpoints import matches
from dokimos.core.models import Effect, Symbol
from dokimos.core.sanitize import (
    access_check,
    describe_effect,
    describe_rule,
    operation_kind,
    readable,
    shown,
)
from dokimos.store.codemap_store import _base, _graph
from dokimos.store.codemap_store import _impact_edges as edges
from dokimos.store.codemap_store._claims import matched_claims, setting_writers
from dokimos.store.codemap_store._evidence import Entry, format_claim
from dokimos.store.codemap_store._impact_match import label
from dokimos.store.codemap_store._pages import Impact, Rule, Step, Target

if TYPE_CHECKING:
    from dokimos.store.codemap_store._impact import RankedPages

_CONDITIONS = frozenset({"guard", "flag", "query_param", "storage_key"})
_SUMMARIES = msgspec.json.encode(["api", "route", "function", "operation", *sorted(_CONDITIONS)]).decode()


class _Node(msgspec.Struct, frozen=True):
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
        self.nodes: dict[int, _Node] = {}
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
            self.nodes[node] = _Node(kind, name, f"{repo}:{path}", line)
            if attrs:
                self.symbols[node] = _base.SYM_DECODER.decode(attrs)


def _editors(conn: sqlite3.Connection, keys: set[str]) -> list[str]:
    graph = _graph.SourceGraph(conn, "", max_nodes=8000, max_links=32000, check=lambda: None)
    writers = {node for key in keys if "#" not in key for node in setting_writers(graph, key)[0]}
    lines = []
    try:
        for node in sorted(writers):
            routes = graph.roots(graph.walk({node}, reverse=True))
            editor = ", ".join(sorted({shown(path) for path in routes.values()})) or "unmapped"
            owner = graph.nodes[node]
            for effect in owner.item.effects:
                if effect.action == "writes" and effect.setting_key in keys:
                    source = shown(f"{owner.repo}:{owner.path}:{effect.line}")
                    lines.append(f"Possible editor {editor} {describe_effect(effect)[0]} ({source})")
    except _graph.Partial:
        lines.append("Additional setting writers unverified. Run trace.")
    return lines


def _claims(keys: set[str], pages: set[str], declared: Sequence[tuple[Entry, str]]) -> list[str]:
    """Claims about this code, requirements first. Adds the settings they need to `keys`."""
    claims: dict[str, tuple[Entry, str]] = {}
    needed: set[str] = set()
    while list(matched_claims(declared, keys, pages, claims, needed)):
        keys.update(needed)
    ranked = sorted(claims.values(), key=lambda claim: claim[0].spec.purpose != "requirement")
    return [format_claim(entry, label) for entry, label in ranked]


def _unlinked_request(effect: Effect, destinations: Iterable[int], symbols: dict[int, Symbol]) -> str:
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
    path = "?" if effect.subject == "?" else shown(effect.subject)
    condition = f" if {readable(effect.when) or 'condition withheld'}" if effect.when else ""
    return f"Unlinked request {effect.value} {path}{condition}"


class Scope:
    def __init__(self, ranked: "RankedPages", count: int | None) -> None:
        self._ranked, self._count, self._conn = ranked, count, ranked.conn
        self._graph = ranked.graph
        self._pages = {p["node_id"]: p["route_pattern"] for p in ranked.chosen[:count] if p["node_id"]}
        self._near = _base.paths_from(self._graph, set(self._pages))
        reachable = ranked.reachable
        if count is not None:
            reachable = {n: path for n, path in reachable.items() if n in self._near}
        self._reachable = reachable
        ranked.summaries.load(reachable.keys() | self._pages.keys())
        self._nodes, self._symbols = ranked.summaries.nodes, ranked.summaries.symbols

    def impact(self) -> Impact:
        ranked, count = self._ranked, self._count
        steps = tuple(
            self._step(node, item)
            for node, item in self._nodes.items()
            if node in self._reachable and node not in ranked.found.hidden and item.kind not in _CONDITIONS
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
        self._ranked.summaries.load(self._reachable, every_kind=True)
        keys = {f"{item.source}#{item.name}" for _, item, _ in self._code()}
        keys.update(key for _, _, effects in self._code() for e in effects if (key := e.setting_key))
        claims = _claims(keys, set(self._pages.values()), declared)
        return (
            *claims,
            *self._page_lines(),
            *_editors(self._conn, keys),
            *self._unlinked(),
            *self._actions(),
        )

    def _code(self) -> Iterator[tuple[int, _Node, Sequence[Effect]]]:
        for node, item in self._nodes.items():
            if node in self._reachable:
                symbol = self._symbols.get(node)
                yield node, item, symbol.effects if symbol else ()

    def _page(self, node: int) -> str:
        return self._pages[self._near[node][0]] if node in self._near else ""

    def _distance(self, node: int) -> tuple[bool, int]:
        return node not in self._near, len(self._near.get(node) or self._reachable[node])

    def _gate(self, node: int) -> bool:
        """Whether the node is also listed among its Page's prerequisites."""
        item = self._nodes.get(node)
        return bool(
            item
            and node in self._near
            and (item.kind == "flag" or item.kind == "guard" and access_check(item.name))
        )

    @cached_property
    def _rules(self) -> list[tuple[int, Rule]]:
        return [*self._constraints(), *self._conditions()]

    def _constraints(self) -> list[tuple[int, Rule]]:
        found = []
        for node, repo, path, line, field, rule, value in self._conn.execute(
            """SELECT node_id,repo_id,rel_path,line,field,rule,value
            FROM schema_constraints JOIN code_nodes USING(node_id)
            WHERE node_id IN (SELECT value FROM json_each(?)) ORDER BY repo_id,rel_path,line,field,rule""",
            (_base.ids(self._reachable),),
        ):
            text = f"{describe_rule(field, rule, value)} ({shown(f'{repo}:{path}:{line}')})"
            page = self._page(node)
            found.append((node, Rule(page, text, "field", field, path, rule == "authorize" and bool(page))))
        return found

    def _conditions(self) -> list[tuple[int, Rule]]:
        """Conditions nearest a shown Page come first, so a full section keeps them."""
        rules = []
        for node, item in self._nodes.items():
            if item.kind in _CONDITIONS and node in self._reachable:
                symbol = self._symbols.get(node)
                category = symbol.category if symbol and symbol.category else item.kind
                name = item.name.partition(f" {category} if ")[0] if category != item.kind else ""
                text = f"{self._label(item)} ({item.anchor()})"
                rule = Rule(self._page(node), text, category, name, item.source, self._gate(node))
                rules.append((self._distance(node), node, rule))
        for node in sorted(self._pages.keys() & self._nodes.keys()):
            item = self._nodes[node]
            for effect in symbol.effects if (symbol := self._symbols.get(node)) else ():
                if effect.action == "renders" and effect.when:
                    text = f"{describe_effect(effect)[0]} ({item.anchor(effect.line)})"
                    gate = access_check(effect.when)
                    rule = Rule(self._pages[node], text, "renders", effect.subject, item.source, gate)
                    rules.append(((False, 0), node, rule))
        return [(node, rule) for _, node, rule in sorted(rules, key=lambda row: row[0])]

    @staticmethod
    def _label(item: _Node) -> str:
        return ("" if item.kind == "guard" else f"{item.kind} ") + label(item.kind, item.name)

    def _step(self, node: int, item: _Node) -> Step:
        found, markers = self._ranked.found, self._ranked.links.markers
        symbol, label_text = self._symbols.get(node), self._label(item)
        callers: list[str] = []
        reads: list[str] = []
        if item.kind == "api" and symbol:
            label_text = _base.api_name(symbol)
            if node in found.endpoints:
                callers = _base.api_callers(self._conn, node, symbol, self._symbols)
        if item.kind == "function" and symbol:
            reads = [
                f"{item.name} {describe_effect(e)[0]} ({item.anchor(e.line)})"
                for e in symbol.effects
                if e.action == "reads"
            ]
        primary = self._ranked.primary.get(node)
        marker = self._ranked.annotated.get(node, markers(primary or self._reachable[node]))
        conditions = self._route_conditions(node, symbol)
        links = [(n, found.labels[n]) for n in self._graph.get(node, ()) if n not in found.hidden]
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
            if rule.gate and self._nodes[node].kind != "flag":
                gates[node].append(rule.text)
        reads: dict[int, set[str]] = defaultdict(set)
        flags: set[str] = set()
        for node, item, effects in self._code():
            reads[node].update(e.subject for e in effects if e.setting_key and e.action == "reads")
            if item.kind == "flag":
                flags.add(item.name)
                reads[node].add(item.name)
        for page, route in self._pages.items():
            seen = _base.reachable(self._graph, {page})
            if names := sorted({x for n in seen for x in reads.get(n, ())}):
                listed = (("flag " if x in flags else "") + shown(x) for x in names)
                yield f"{route} reads " + ", ".join(listed)
            if gated := dict.fromkeys(x for n in seen for x in gates.get(n, ())):
                yield f"{route} gated by " + "; ".join(gated)

    def _unlinked(self) -> Iterator[str]:
        for node, item, effects in self._code():
            for effect in effects:
                if effect.action == "requests" and (
                    detail := _unlinked_request(effect, self._graph.get(node, ()), self._symbols)
                ):
                    yield f"{detail} ({item.anchor(effect.line)})"

    def _actions(self) -> list[str]:
        """Conditional actions, those nearest a Page and those on events first."""
        actions = set()
        for node, item, effects in self._code():
            far, hops = self._distance(node)
            for e in effects:
                if e.when and (e.action == "event" or e.action == "renders" and item.kind != "route"):
                    text = f"{shown(item.name)} {describe_effect(e)[0]} ({item.anchor(e.line)})"
                    actions.add(((far, e.action != "event", hops, e.line), text))
        return [text for _, text in sorted(actions)]
