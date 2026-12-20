"""Display information shared by Impact and the Context Packet."""

import sqlite3
from collections.abc import Callable, Iterable, Sequence
from typing import ClassVar

import msgspec

from dokimos.core.endpoints import matches
from dokimos.core.models import Effect, Symbol
from dokimos.core.sanitize import describe_effect, describe_rule, evidence_text, readable, shown
from dokimos.store import codemap_store as store
from dokimos.store.codemap_store._evidence import CODE_LEAD, OBSERVED, Entry, format_claim


class ImpactedPage(msgspec.Struct, frozen=True):
    page_id: int
    route_pattern: str
    churn_30d: int
    frame_chain: str
    reason: str
    component: str = ""

    def heading(self) -> str:
        component = f" · component {self.component}" if self.component else ""
        reason = "" if self.reason == self.route_pattern else f" {self.reason}"
        return f"{self.route_pattern}{reason}{component}"


class Impact(msgspec.Struct, frozen=True):
    PAGE_BUDGET: ClassVar[int] = 1000
    pages: tuple[ImpactedPage, ...] = ()
    chain: tuple[str, ...] = ()
    rules: tuple[str, ...] = ()
    # Matched declarations, Page prerequisites and effects.
    prerequisites: tuple[str, ...] = ()
    # Routes of affected Pages ranked below the top.
    more: tuple[str, ...] = ()
    # The shown Page each rule sits under, or "" for none: its Candidate Rules.
    rule_pages: tuple[str, ...] = ()
    visited: int = 0
    rule_sources: tuple[tuple[str, str, str], ...] = ()

    def page_lines(self) -> list[str]:
        lines = [p.heading() for p in self.pages]
        if self.more:
            rest = ", ".join(self.more)
            raw = rest.encode()
            listed = (
                rest
                if len(raw) <= 300
                else raw[:300].decode(errors="ignore").rpartition(", ")[0] + " and others"
            )
            lines.append(f"Gaps: affected Pages not shown ({len(self.more)}): {listed}")
        return lines


type Rule = tuple[str, str, tuple[str, str, str]]


class ImpactNode(msgspec.Struct, frozen=True):
    kind: str
    name: str
    source: str
    line: int

    def anchor(self, line: int | None = None) -> str:
        return shown(f"{self.source}:{self.line if line is None else line}")

    def reads(self, symbol: Symbol) -> list[str]:
        return [
            f"{self.name} {describe_effect(e)[0]} ({self.anchor(e.line)})"
            for e in symbol.effects
            if e.action == "reads"
        ]


def finish_impact(
    visible: Impact,
    chain: tuple[str, ...],
    rules: tuple[Rule, ...],
    prerequisites: tuple[str, ...],
    visited: int,
) -> Impact:
    return msgspec.structs.replace(
        visible,
        chain=chain,
        rules=tuple(line for _, line, _ in rules),
        prerequisites=prerequisites,
        rule_pages=tuple(route for route, _, _ in rules),
        visited=visited,
        rule_sources=tuple(source for _, _, source in rules),
    )


def _components(conn: sqlite3.Connection, chosen: list[sqlite3.Row]) -> dict[int, str]:
    return dict(
        conn.execute(
            """SELECT pn.page_id, min(n.repo_id || ':' || n.rel_path || ':' || n.line) FROM page_nodes pn
               JOIN code_edges e ON e.src=pn.node_id AND e.kind='render' JOIN code_nodes n ON n.node_id=e.dst
               WHERE pn.page_id IN (SELECT value FROM json_each(?)) GROUP BY pn.page_id""",
            (store._ids(p["page_id"] for p in chosen),),
        )
    )


def select_pages(
    conn: sqlite3.Connection,
    chosen: list[sqlite3.Row],
    reasons: dict[int, str],
    more: list[str],
    details: bool,
    packet: dict[str, str] | None,
) -> Impact:
    anchors = _components(conn, chosen) if details else {}
    pages = tuple(
        ImpactedPage(
            p["page_id"],
            p["route_pattern"],
            p["churn_30d"],
            p["frame_chain"] or "",
            (packet or {}).get(p["route_pattern"], "") + reasons[p["page_id"]],
            shown(anchors[p["page_id"]]) if p["page_id"] in anchors else "",
        )
        for p in chosen
    )
    impact = Impact(pages, more=tuple(dict.fromkeys(more)))
    while (
        packet is not None
        and impact.pages
        and len(evidence_text("\n".join(impact.page_lines())).encode()) > Impact.PAGE_BUDGET
    ):
        impact = Impact(impact.pages[:-1], more=(impact.pages[-1].route_pattern, *impact.more))
    return impact


def constraints_for(
    conn: sqlite3.Connection,
    included: Iterable[int],
    page: Callable[[int], str],
    gates: dict[int, list[str]] | None,
) -> list[Rule]:
    constraints = []
    for node, repo, path, line, field, rule, value in conn.execute(
        """SELECT node_id,repo_id,rel_path,line,field,rule,value
        FROM schema_constraints JOIN code_nodes USING(node_id)
        WHERE node_id IN (SELECT value FROM json_each(?)) ORDER BY repo_id,rel_path,line,field,rule""",
        (store._ids(included),),
    ):
        anchor = shown(f"{repo}:{path}:{line}")
        detail = f"{describe_rule(field, rule, value)} ({anchor})"
        route = page(node)
        if gates is not None and rule == "authorize" and route:
            gates[node].append(detail)
        else:
            constraints.append((route, detail, ("field", field, path)))
    return constraints


def matched_claims(keys: set[str], pages: set[str], declared: Sequence[tuple[Entry, str]]) -> list[str]:
    # As in Trace, only approved or declared prerequisites can expand the search.
    chosen: dict[int, tuple[Entry, str]] = {}
    while found := [(i, e) for i, e in enumerate(declared) if i not in chosen and e[0].matches(keys, pages)]:
        for i, (entry, label) in found:
            chosen[i] = entry, label
            if label in {CODE_LEAD, OBSERVED}:
                continue
            if entry.fact.when:
                keys.update(entry.fact.when.keys())
            if entry.fact.links_target():
                keys.add(entry.fact.target)
    ranked = sorted(chosen.values(), key=lambda pair: pair[0].spec.purpose != "requirement")
    return [format_claim(entry, label) for entry, label in ranked]


def setting_writers(conn: sqlite3.Connection, keys: set[str]) -> list[str]:
    graph = store.SourceGraph(conn, "", max_nodes=8000, max_links=32000, check=lambda: None)
    writers = {node for key in keys if "#" not in key for node, op in graph.setting(key) if op == "writes"}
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
    except store.Partial:
        lines.append("Additional setting writers unverified. Run trace.")
    return lines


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
    path = "?" if effect.subject == "?" else shown(effect.subject)
    condition = f" if {readable(effect.when) or 'condition withheld'}" if effect.when else ""
    return f"Unlinked request {effect.value} {path}{condition}"
