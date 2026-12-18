"""Display information shared by Impact and the Context Packet."""

import sqlite3
from collections.abc import Callable, Iterable
from typing import ClassVar

import msgspec

from dokimos.core.sanitize import describe_rule, evidence_text, shown
from dokimos.store import codemap_store as store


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
    # Declared requires and depends, each Page's flag and setting reads, then conditioned actions.
    prerequisites: tuple[str, ...] = ()
    # Routes of affected Pages ranked below the top.
    more: tuple[str, ...] = ()
    # The shown Page each rule sits under, or "" for none: its Candidate Rules.
    rule_pages: tuple[str, ...] = ()

    def page_lines(self) -> list[str]:
        lines = [p.heading() for p in self.pages]
        if self.more:
            rest = ", ".join(self.more)
            listed = rest if len(rest) <= 300 else rest[:300].rpartition(", ")[0] + " and others"
            lines.append(f"Gaps: affected Pages not shown ({len(self.more)}): {listed}")
        return lines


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
    packet: bool,
) -> Impact:
    anchors = _components(conn, chosen) if details else {}
    pages = tuple(
        ImpactedPage(
            p["page_id"],
            p["route_pattern"],
            p["churn_30d"],
            p["frame_chain"] or "",
            reasons[p["page_id"]],
            shown(anchors[p["page_id"]]) if p["page_id"] in anchors else "",
        )
        for p in chosen
    )
    impact = Impact(pages, more=tuple(dict.fromkeys(more)))
    while packet and impact.pages and len(evidence_text("\n".join(impact.page_lines()))) > Impact.PAGE_BUDGET:
        impact = Impact(impact.pages[:-1], more=(impact.pages[-1].route_pattern, *impact.more))
    return impact


def constraints_for(
    conn: sqlite3.Connection,
    included: Iterable[int],
    page: Callable[[int], str],
    gates: dict[int, list[str]] | None,
) -> list[tuple[str, str]]:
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
            constraints.append((route, detail))
    return constraints
