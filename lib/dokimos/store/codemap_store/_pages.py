"""Structured Impact results and the window that continues them."""

import re
import sqlite3
from collections.abc import Iterable

import msgspec

from dokimos.core import SettingsError
from dokimos.core.sanitize import shown
from dokimos.store import db
from dokimos.store.codemap_store import _base

type Rank = tuple[int, float, tuple[int, bool], int, str, int, tuple[int, ...], int]
_INVALID = "Invalid Impact continuation or changed order. Restart this lookup without --after."


class Window:
    def __init__(self, top: int, query: str = "", generation: str = "", after: str | None = None) -> None:
        self.top, self.query, self.generation = top, query, generation
        self.start = 0
        self.restarted = False
        self.order = ""
        if after is None:
            return
        match = re.fullmatch(r"([a-f0-9]{24})\.([a-f0-9]{24})\.[a-f0-9]{24}\.([1-9][0-9]{0,8})", after)
        if not match or after != self._cursor(match[1], match[2], int(match[3])):
            raise SettingsError(_INVALID)
        if match[1] != generation:
            self.restarted = True
        else:
            self.order, self.start = match[2], int(match[3])

    def _cursor(self, generation: str, order: str, position: int) -> str:
        digest = db.fingerprint(self.query, generation, order, position)[:24]
        return f"{generation}.{order}.{digest}.{position}"

    def after(self, count: int) -> str:
        """The value that continues this lookup once `count` of its Pages were shown."""
        return self._cursor(self.generation, self.order, self.start + count)

    def remaining(self, ranked: list[Rank], pages: list[sqlite3.Row], capped: set[int]) -> list[Rank]:
        if not self.query:
            return ranked
        ordered: dict[int, Rank] = {}
        for match in ranked:
            ordered.setdefault(pages[match[5]]["page_id"], match)
        order = db.fingerprint([(m[4], m[3]) for m in ordered.values()])[:24]
        if self.start and (order != self.order or self.start >= len(ordered)):
            raise SettingsError(_INVALID)
        self.order = order
        capped.difference_update(ordered)
        return list(ordered.values())[self.start :]


class ImpactedPage(msgspec.Struct, frozen=True):
    page_id: int
    route_pattern: str
    churn_30d: int
    frame_chain: str
    reason: str


class Rule(msgspec.Struct, frozen=True):
    # The shown Page this Candidate Rule sits under, or "" for none.
    page: str
    text: str
    kind: str
    subject: str
    path: str
    # Also listed among its Page's prerequisites.
    gate: bool = False


class Target(msgspec.Struct, frozen=True):
    label: str
    condition: str = ""
    gate: bool = False


class Step(msgspec.Struct, frozen=True):
    """One definition in the chain, with the definitions it leads to."""

    label: str
    site: str
    operation: str = ""
    targets: tuple[Target, ...] = ()
    callers: tuple[str, ...] = ()
    reads: tuple[str, ...] = ()
    # Distance from the matched route, when it renders this definition.
    hops: int | None = None
    # Shares its name with the target.
    named: bool = False


class Impact(msgspec.Struct, frozen=True):
    pages: tuple[ImpactedPage, ...] = ()
    # Routes of affected Pages ranked below the top.
    more: tuple[str, ...] = ()
    gaps: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    steps: tuple[Step, ...] = ()
    rules: tuple[Rule, ...] = ()
    visited: int = 0
    restarted: bool = False
    # One per Page, to continue the lookup after it.
    cursors: tuple[str, ...] = ()


def page_components(conn: sqlite3.Connection, pages: Iterable[int]) -> dict[int, str]:
    """Where each Page's rendered component is defined."""
    rows = conn.execute(
        """SELECT pn.page_id, min(n.repo_id || ':' || n.rel_path || ':' || n.line) FROM page_nodes pn
           JOIN code_edges e ON e.src=pn.node_id AND e.kind='render' JOIN code_nodes n ON n.node_id=e.dst
           WHERE pn.page_id IN (SELECT value FROM json_each(?)) GROUP BY pn.page_id""",
        (_base.ids(pages),),
    )
    return {page: shown(site) for page, site in rows}
