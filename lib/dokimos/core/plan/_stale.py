"""Compare a saved plan with today's Source Map."""

from collections import defaultdict
from collections.abc import Iterable

import msgspec

from dokimos.core.endpoints import page_route
from dokimos.core.obligations import ObligationInventory, numbered
from dokimos.core.plan._model import CoverageLedger, LedgerObligation, links
from dokimos.core.plan._seed import inventory_rows


class Change(msgspec.Struct, frozen=True):
    """One saved row whose rule changed, or is gone when `now` is empty."""

    row: LedgerObligation
    now: str = ""


class StaleReport(msgspec.Struct, frozen=True):
    """`stale` maps each Stale Case to the Obligations behind it.

    `unchecked` rows may sit behind a lookup limit, so they are neither current nor stale.
    """

    generation: str
    same_generation: bool
    changed: tuple[Change, ...] = ()
    added: tuple[LedgerObligation, ...] = ()
    unchecked: tuple[LedgerObligation, ...] = ()
    stale: dict[str, tuple[str, ...]] = {}
    review: tuple[str, ...] = ()
    claims: int = 0


def _families(ids: Iterable[str]) -> dict[str, str]:
    """Which ID each numbered ID was made from. Rules that differ only by a number share one."""
    known = set(ids)
    base = {key: key for key in known}
    for key in known:
        for position in range(1, len(known)):
            if (other := numbered(key, position)) in known:
                base[other] = key
    return base


class _Rules:
    """The saved rules beside today's, matched inside a family by meaning and then by ID."""

    def __init__(self, saved: list[LedgerObligation], fresh: list[LedgerObligation]) -> None:
        self.now: dict[str, LedgerObligation] = {}
        self.moved: dict[str, str] = {}
        base = _families(row.id for row in (*saved, *fresh))
        today: dict[str, dict[str, LedgerObligation]] = defaultdict(dict)
        for row in fresh:
            today[base[row.id]][row.digest] = row
        waiting = []
        for row in saved:
            if found := today[base[row.id]].pop(row.digest, None):
                self._pair(row, found)
            else:
                waiting.append(row)
        left = {row.id: row for family in today.values() for row in family.values()}
        for row in waiting:
            if found := left.pop(row.id, None):
                self._pair(row, found)
        self.added = tuple(left.values())

    def _pair(self, row: LedgerObligation, found: LedgerObligation) -> None:
        self.now[row.id] = found
        self.moved[found.id] = row.id


def _values(
    rules: _Rules, saved: list[LedgerObligation], fresh: list[LedgerObligation]
) -> tuple[dict[str, LedgerObligation], tuple[LedgerObligation, ...]]:
    """Match each suggested value to the same one under the rule its own rule became."""
    today = {(rules.moved.get(row.parent, row.parent), row.id.partition(":")[2]): row for row in fresh}
    now = {
        row.id: found for row in saved if (found := today.pop((row.parent, row.id.partition(":")[2]), None))
    }
    return now, tuple(today.values())


def _hidden(row: LedgerObligation, inventory: ObligationInventory, omitted: set[str]) -> bool:
    """Whether a limit or a missing map can explain why the row was not found."""
    return bool(
        not inventory.generation
        or row.kind
        and inventory.omitted.obligations.get(row.kind)
        or omitted
        and not row.page
    )


def check_stale(ledger: CoverageLedger, fresh_inventory: ObligationInventory) -> StaleReport:
    """Find saved cases whose rule changed. A moved line or a renumbered ID alone changes nothing."""
    saved = [row for row in ledger.obligations if row.origin == "map"]
    fresh = list(inventory_rows(fresh_inventory))
    rules = _Rules([r for r in saved if not r.parent], [r for r in fresh if not r.parent])
    values, new_values = _values(rules, [r for r in saved if r.parent], [r for r in fresh if r.parent])
    now = rules.now | values
    changed, unchecked = [], []
    linked = links(ledger.cases)
    stale: dict[str, list[str]] = defaultdict(list)
    review: dict[str, None] = {}
    omitted = set(map(page_route, fresh_inventory.omitted_routes))
    for row in saved:
        cases = linked.get(row.id, ())
        if not (found := now.get(row.id)) and _hidden(row, fresh_inventory, omitted):
            unchecked.append(row)
            review.update(dict.fromkeys(c.id for c in cases))
            continue
        if (found and found.digest == row.digest) or (not found and row.routes() & omitted):
            lost = row.routes() - found.routes() if found else row.routes()
            if hidden := lost & omitted:
                unchecked.append(row)
                review.update(dict.fromkeys(c.id for c in cases if hidden & c.routes()))
            lost -= hidden
            if not lost:
                continue
            changed.append(Change(row, "no longer on " + ", ".join(sorted(lost))))
            cases = [c for c in cases if lost & c.routes()]
        else:
            changed.append(Change(row, found.text if found else ""))
        for case in cases:
            stale[case.id].append(row.id)
    return StaleReport(
        fresh_inventory.generation,
        fresh_inventory.generation == ledger.generation,
        tuple(changed),
        (*rules.added, *new_values),
        tuple(unchecked),
        {key: tuple(rows) for key, rows in stale.items()},
        tuple(key for key in review if key not in stale),
        len(ledger.obligations) - len(saved),
    )
