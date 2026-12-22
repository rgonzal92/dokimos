"""State of one Trace lookup: its limits, gaps, evidence entries and opened Workspace."""

import sqlite3

from dokimos.codemap.trace._format import Budget, Gap, GapTier, StatusFlag
from dokimos.core.config import WorkspaceConfig
from dokimos.core.sanitize import shown as safe
from dokimos.store import codemap_store as store

_LEADS = {"unsupported project config", "ambiguous project", "resolver binding unverified"}
_LEAD_PREFIXES = ("configured alias unresolved", "wrapped component")


class Run:
    """Mutable per-query execution state, kept strictly out of SourceGraph."""

    def __init__(
        self, conn: sqlite3.Connection, cfg: WorkspaceConfig, budget: Budget, *, continuing: bool
    ) -> None:
        self.conn = conn
        self.cfg = cfg
        self.budget = budget
        self.clock = budget.clock
        self.started = self.clock() if budget.started is None else budget.started
        self.timeout_s = budget.timeout if budget.timeout is not None else (1.0 if continuing else 0.25)
        self.deadline = self.started + self.timeout_s
        self.stage = "lookup"
        self.saved: int | None = None
        self.kept: list[str] = []
        self.gaps: dict[str, Gap] = {}
        self.entries: list[tuple[store.Entry, str]] = []
        self._guards: dict[int, dict[str, int]] = {}

    def open(self, *, compress: bool) -> store.SourceGraph:
        """Check the saved Workspace, then load its evidence entries and known gaps."""
        generation, roots = store.check_workspace(self.conn, self.cfg)
        offline = store.source_gaps(self.conn, self.cfg)
        entries, gaps = store.read_entries(self.conn, self.cfg, roots, self.budget.env)
        self.saved = store.saved_ms(self.conn)
        self.entries = entries
        for message in offline.values():
            self.add_gap(message, tier=1, flag="offline")
        for gap in gaps:
            self.add_gap(gap.text, tier=1 if gap.flag == "withheld" else 2, flag=gap.flag)
        return store.SourceGraph(
            self.conn,
            generation,
            max_nodes=self.budget.max_nodes,
            max_links=self.budget.max_links,
            check=self.check,
            compress=compress,
        )

    def elapsed_ms(self) -> int:
        return max(0, int((self.clock() - self.started) * 1000))

    def check(self) -> None:
        if self.clock() > self.deadline:
            raise store.Partial(f"{int(round(self.timeout_s * 1000))} ms deadline")

    def add_gap(self, text: str, tier: GapTier = 2, flag: StatusFlag | None = None) -> None:
        prior = self.gaps.get(text)
        if prior is None:
            self.gaps[text] = Gap(text, tier, flag)
        elif tier < prior.tier or (flag is not None and prior.flag is None):
            self.gaps[text] = Gap(text, min(tier, prior.tier), prior.flag or flag)

    def add_issue(self, issue: str, site: str) -> None:
        """Report an issue at one definition. An ambiguous UI control leaves the traced links certain."""
        lead = issue in _LEADS or issue.startswith(_LEAD_PREFIXES)
        unclear = issue.startswith("ambiguous ") and issue != "ambiguous control"
        self.add_gap(
            f"{issue} at {site}",
            tier=1 if lead else 2,
            flag="ambiguous" if unclear or issue == "endpoint method ambiguous" else None,
        )

    def has_partial_gap(self) -> bool:
        return any(gap.tier == 0 for gap in self.gaps.values())

    def note_unavailable(self, g: store.SourceGraph, keys: set[int]) -> None:
        for idx in g.unavailable.keys() & keys:
            node = g.nodes[idx]
            self.add_gap(
                f"partial: {g.unavailable[idx]} for {safe(node.item.kind)} at {safe(node.site)}. "
                "Route and conditions unverified, conflict checks incomplete. Check source.",
                tier=0,
            )

    def guard_lines(self, node: store.Node) -> dict[str, int]:
        """Saved condition text and source line of each `if` inside one definition."""
        if not any(kind == "guard" for kind, _ in node.item.refs):
            return {}
        sql = """SELECT n.name, min(n.line) FROM code_edges e JOIN code_nodes n ON n.node_id=e.dst
            WHERE e.src=? AND e.kind='guard' GROUP BY n.name"""
        if node.id not in self._guards:
            self._guards[node.id] = dict(self.conn.execute(sql, (node.id,)))
        return self._guards[node.id]
