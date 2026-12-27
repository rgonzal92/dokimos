"""Start a Coverage Ledger from an Obligation Inventory without losing an entry."""

import re
from collections.abc import Iterator
from hashlib import sha256
from itertools import chain

import msgspec

from dokimos.core.obligations import (
    DYNAMIC_CONTROL,
    KEYWORD_GAP,
    PARENT_INPUT_GAP,
    EdgeSeed,
    Obligation,
    ObligationInventory,
)
from dokimos.core.plan._model import TEXT_LIMIT, CoverageLedger, LedgerGap, LedgerObligation, one_line
from dokimos.core.report import Intent
from dokimos.core.sanitize import evidence_text

_ROUTES = 40
_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_SYNC_WARNINGS = re.compile(r"unresolved=\d+ alias=\d+ warnings=\d+(?: withheld_tests=\d+)?")


def _mapping_advisory(line: str) -> bool:
    return (
        line.startswith(
            (
                "configured alias unresolved — ",
                "limit: guard with no effect found",
                "Gap: Possible guard, no effect found at ",
            )
        )
        or (
            line.startswith("Gap: ")
            and " has more than " in line
            and line.endswith(" callers. Remaining unknown.")
        )
        or line in {DYNAMIC_CONTROL, KEYWORD_GAP, PARENT_INPUT_GAP}
        or bool(re.match(r"Gap: shared dependency with at least \d+ consumers\b", line))
        or bool(re.match(r"(?:Gap: )?partial: paths deeper than \d+ links not checked\b", line))
        or bool(_SYNC_WARNINGS.fullmatch(line))
    )


def _short(text: str, *, preserve_spaces: bool = False) -> str:
    text = evidence_text(text) if preserve_spaces and text.isprintable() else one_line(text)
    return text if len(text) <= TEXT_LIMIT else text[: TEXT_LIMIT - 1] + "…"


def _seed_id(parent: str, case: str) -> str:
    safe = len(case) <= 80 and one_line(case) == case
    return f"{parent}:{case if safe else sha256(case.encode()).hexdigest()[:12]}"


def _seed_digest(rule: Obligation, seed: EdgeSeed) -> str:
    """Follow an exact value and how its rule compares it. Any other suggestion means what its rule means.

    A listed value stays valid whatever else the list gains.
    """
    if seed.measure:
        compared = sha256(_NUMBER.sub("~", rule.text).encode()).hexdigest()[:12]
        return f"{seed.value} {seed.measure} {compared}"
    return seed.value if seed.case == f"valid:{seed.value}" else f"{rule.digest} {seed.value}"


def _seed_row(row: LedgerObligation, rule: Obligation, seed: EdgeSeed) -> LedgerObligation:
    suggested = " ".join(filter(None, (seed.case, seed.value, f"({seed.measure})" if seed.measure else "")))
    return msgspec.structs.replace(
        row,
        id=_seed_id(rule.id, seed.case),
        text=_short(f"{rule.text} → try {suggested}", preserve_spaces=True),
        disposition="needs_confirmation",
        digest=_short(_seed_digest(rule, seed), preserve_spaces=True),
        parent=rule.id,
    )


def inventory_rows(inventory: ObligationInventory) -> Iterator[LedgerObligation]:
    """One row for each Obligation, followed by one for each value it suggests."""
    placed = ((page.route, item) for page in inventory.pages for item in page.obligations)
    for route, item in chain(placed, (("", item) for item in inventory.general)):
        row = LedgerObligation(
            item.id,
            _short(item.text, preserve_spaces=bool(item.seeds)),
            "map",
            kind=item.kind,
            digest=item.digest,
            page=_short(route),
            also=tuple(map(_short, item.also)),
            source=_short(item.source),
        )
        yield row
        yield from (_seed_row(row, item, seed) for seed in item.seeds)


def _omitted(inventory: ObligationInventory) -> Iterator[LedgerGap]:
    lost = inventory.omitted
    if lost.obligations:
        kinds = ", ".join(f"{count} {kind}" for kind, count in sorted(lost.obligations.items()))
        total = sum(lost.obligations.values())
        text = f"The inventory limit left out {total} Obligations: {kinds}. None is in this plan."
        yield LedgerGap(text, "mapping" if lost.obligations.keys() == {"display"} else "")
    if lost.pages:
        names = ", ".join(inventory.omitted_routes[:_ROUTES])
        more = lost.pages - min(len(inventory.omitted_routes), _ROUTES)
        yield LedgerGap(
            _short(
                f"The inventory limit left out {lost.pages} Pages: {names}" + (f" +{more}" if more else "")
            )
        )
    if lost.tests:
        yield LedgerGap(f"The inventory limit left out {lost.tests} Existing Tests.", "automation")
    if lost.findings:
        yield LedgerGap(f"The inventory limit left out {lost.findings} Findings.")


class PlanOrigin(msgspec.Struct, frozen=True):
    """What a plan was made for, when, and the goal chosen for its cases."""

    plan_id: str
    ticket: str
    target: str
    dokimos_build: str
    created_ms: int = 0
    base: str = ""
    pasted: bool = False
    default_goal: tuple[Intent, str] | None = None
    explicit_goal: bool = False


def seed_ledger(inventory: ObligationInventory, origin: PlanOrigin) -> CoverageLedger:
    """List every Obligation as `unknown` and every suggested value as `needs_confirmation`."""
    lines = dict.fromkeys(filter(None, map(_short, inventory.gaps)))
    notes = tuple(line for line in lines if line.startswith(("Note:", "Notice:")))
    gaps = (
        *(
            LedgerGap(line, "mapping" if _mapping_advisory(line) else "")
            for line in lines
            if line not in notes
        ),
        *_omitted(inventory),
    )
    return CoverageLedger(
        origin.plan_id,
        _short(origin.ticket),
        _short(origin.target),
        _short(origin.dokimos_build),
        generation=inventory.generation,
        created_ms=origin.created_ms,
        base=origin.base,
        pasted=origin.pasted,
        default_goal=origin.default_goal,
        explicit_goal=origin.explicit_goal,
        pages=tuple(
            msgspec.structs.replace(
                page,
                route=_short(page.route),
                reason=_short(page.reason),
                views=tuple(map(_short, page.views)),
                obligations=(),
                tests=(),
                findings=(),
            )
            for page in inventory.pages
        ),
        obligations=tuple(inventory_rows(inventory)),
        gaps=gaps,
        notes=notes,
    )
