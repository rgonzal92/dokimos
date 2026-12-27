"""Compare a saved plan with today's Source Map."""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from types import MappingProxyType

import msgspec

from dokimos.core.endpoints import page_route
from dokimos.core.obligations import ObligationInventory, numbered
from dokimos.core.plan._model import CoverageLedger, LedgerObligation, links, misplaced
from dokimos.core.plan._seed import inventory_rows

type Results = Mapping[str, bool | None]


class Change(msgspec.Struct, frozen=True):
    """One saved row whose rule changed, or is gone when `now` is empty."""

    row: LedgerObligation
    now: str = ""


class StaleReport(msgspec.Struct, frozen=True):
    """`stale` maps each Stale Case to the Obligations behind it.

    `unchecked` rows may sit behind a lookup limit, so they are neither current nor stale.
    `stale_tests` and `unchecked_tests` name the rows whose cited test changed or was never opened.
    """

    generation: str
    same_generation: bool
    changed: tuple[Change, ...] = ()
    added: tuple[LedgerObligation, ...] = ()
    unchecked: tuple[LedgerObligation, ...] = ()
    stale: dict[str, tuple[str, ...]] = {}
    review: tuple[str, ...] = ()
    claims: int = 0
    stale_tests: tuple[str, ...] = ()
    unchecked_tests: tuple[str, ...] = ()
    misplaced: tuple[tuple[str, LedgerObligation], ...] = ()


def _families(ids: Iterable[str]) -> dict[str, str]:
    """Which ID each numbered ID was made from. Rules that differ only by a number share one."""
    known = set(ids)
    base = {key: key for key in known}
    for key in known:
        for position in range(1, len(known)):
            if (other := numbered(key, position)) in known:
                base[other] = key
    return base


def _suggestions(rows: list[LedgerObligation]) -> dict[str, tuple[str, ...]]:
    """Distinguish equal limits by the values attached to each, even when only one remains."""
    grouped: dict[str, list[str]] = defaultdict(list)
    for row in rows:
        if row.parent:
            grouped[row.parent].append(row.digest)
    return {key: tuple(values) for key, values in grouped.items()}


def _rules(
    saved: list[LedgerObligation], fresh: list[LedgerObligation]
) -> tuple[dict[str, LedgerObligation], tuple[LedgerObligation, ...]]:
    """Match rules inside a family by meaning and then by ID."""
    now: dict[str, LedgerObligation] = {}
    base = _families(row.id for row in (*saved, *fresh) if not row.parent)
    today: dict[tuple[str, str], dict[tuple[str, ...], LedgerObligation]] = defaultdict(dict)
    before, after = _suggestions(saved), _suggestions(fresh)
    for row in fresh:
        if not row.parent:
            today[base[row.id], row.digest][after.get(row.id, ())] = row
    waiting = []
    for row in saved:
        if row.parent:
            continue
        if found := today[base[row.id], row.digest].pop(before.get(row.id, ()), None):
            now[row.id] = found
        else:
            waiting.append(row)
    for row in waiting:
        variants = today[base[row.id], row.digest]
        if len(variants) == 1:
            now[row.id] = variants.popitem()[1]
    left = {row.id: row for family in today.values() for row in family.values()}
    for row in waiting:
        if row.id not in now and (found := left.pop(row.id, None)):
            now[row.id] = found
    return now, tuple(left.values())


def _today(
    saved: list[LedgerObligation], fresh: list[LedgerObligation]
) -> tuple[dict[str, LedgerObligation], tuple[LedgerObligation, ...]]:
    """Look up saved suggestions under their matched rule's current ID."""
    now, added = _rules(saved, fresh)
    values = {row.id: row for row in fresh if row.parent}
    for row in saved:
        if parent := now.get(row.parent):
            if found := values.pop(parent.id + row.id.removeprefix(row.parent), None):
                now[row.id] = found
    return now, (*added, *values.values())


def _hidden(row: LedgerObligation, inventory: ObligationInventory, omitted: set[str]) -> bool:
    """Whether a limit or a missing map can explain why the row was not found."""
    return bool(
        not inventory.generation
        or row.kind
        and inventory.omitted.obligations.get(row.kind)
        or omitted
        and not row.page
    )


def _tests(ledger: CoverageLedger, citations: Results) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The cited rows whose test no longer matches, and those whose test was never opened."""
    cited = [row.id for row in ledger.obligations if row.citation]
    unopened = tuple(key for key in cited if key in citations and citations[key] is None)
    return tuple(key for key in cited if key not in unopened and not citations.get(key)), unopened


def check_stale(
    ledger: CoverageLedger, fresh_inventory: ObligationInventory, citations: Results = MappingProxyType({})
) -> StaleReport:
    """Find saved cases whose rule changed. A moved line or a renumbered ID alone changes nothing.

    `citations` says whether each cited test still matches, or None when a limit kept it closed.
    """
    saved = [row for row in ledger.obligations if row.origin == "map"]
    fresh = list(inventory_rows(fresh_inventory))
    now, added = _today(saved, fresh)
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
        added,
        tuple(unchecked),
        {key: tuple(rows) for key, rows in stale.items()},
        tuple(key for key in review if key not in stale),
        len(ledger.obligations) - len(saved),
        *_tests(ledger, citations),
        tuple(misplaced(ledger.obligations, linked)),
    )
