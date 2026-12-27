"""Match Ticket + Code citations against current evidence in ledger order."""

import re
from collections.abc import Callable, Iterable

import msgspec

from dokimos.core.config import SourceLine
from dokimos.core.obligations import EdgeSeed, ObligationInventory, PageObligations, boundary_measure
from dokimos.core.plan._model import CoverageLedger, LedgerGap, LedgerObligation, PlannedCase, one_line
from dokimos.core.plan._seed import inventory_rows
from dokimos.core.report import CITED_FILE_CAP


def _matches(expected: str, mapped: str, seeds: tuple[EdgeSeed, ...]) -> bool:
    text = expected.lower().rstrip(".")
    exact = text == mapped.lower()
    limit = re.fullmatch(r"(.+) (max|min) (\d+)", mapped.lower())
    if not limit:
        return exact
    field, kind, number = limit.groups()
    if boundary_measure(seeds, kind) != "value":
        return False
    phrase = "at most" if kind == "max" else "at least"
    verb, _, request = text.partition(" ")
    return exact or (
        verb in ("choose", "select", "allow", "show") and request == f"{phrase} {number} {field}"
    )


def _related(expected: str, code: str) -> bool:
    claim = re.fullmatch(r"(?:display|show) (?:the )?([\w -]+)\.?", expected, re.I)
    if not claim or re.search(
        r"\b(no|not|never|hide|hidden|disabled|without|least|most|minimum|maximum)\b", expected, re.I
    ):
        return False
    label = re.fullmatch(
        r"(?:return )?(?:<main>)?<(h[1-6]|p|span|div|label)>([\w -]+)</\1>(?:</main>)?", code
    )
    return bool(label and label[2].casefold() == claim[1].casefold())


class Inference(msgspec.Struct, frozen=True):
    """The expected result and citation of each supported case, and what the limit left unchecked."""

    matches: dict[str, tuple[str, str]] = {}
    leads: tuple[LedgerGap, ...] = ()


class _Source:
    """Checks cited source lines up to the limit."""

    def __init__(
        self, pages: Iterable[PageObligations], current: Callable[[SourceLine, int], bool | None]
    ) -> None:
        self._places: dict[tuple[str, ...], str] = {
            (one_line(page.route),): page.component for page in reversed(tuple(pages))
        }
        self._current = current
        self._read = 0
        self.skipped = False

    def supports(self, case: PlannedCase, code: SourceLine) -> bool:
        file, _, declaration = self._places.get(case.pages, "").rpartition(":")
        if file != code.file or not declaration.isdecimal():
            return False
        if self._read == CITED_FILE_CAP:
            self.skipped = True
            return False
        checked = self._current(code, int(declaration))
        self._read += checked is not None
        return bool(checked)


def _mapped(
    case: PlannedCase,
    rows: list[LedgerObligation],
    current: dict[str, LedgerObligation],
    seeds: dict[str, tuple[EdgeSeed, ...]],
) -> str:
    """Cite the mapped rule behind the case when today's Source Map still states it."""
    row = next((r for r in rows if r.origin == "map"), None)
    now = current.get(row.id) if row else None
    if (
        row
        and len(rows) == 2
        and now
        and now.kind in ("rule", "condition", "display", "prerequisite")
        and now.source
        and now.digest
        and now.digest == row.digest
        and now.text == row.text
        and case.pages == (now.page,)
        and _matches(case.expected, now.text, seeds.get(now.id, ()))
    ):
        return f"{now.source} · {now.text} ({now.digest})"
    return ""


def match_evidence(
    ledger: CoverageLedger,
    fresh: ObligationInventory,
    lines: dict[str, str],
    current: Callable[[SourceLine, int], bool | None],
) -> Inference:
    """Pair ticket `lines` with code. `current` checks one source line under its component's declaration.

    `current` returns None for a line it may not read, which does not count towards the limit.
    """
    today = {row.id: row for row in inventory_rows(fresh)}
    seeds = {item.id: item.seeds for page in fresh.pages for item in page.obligations}
    source = _Source(fresh.pages, current)
    found = {}
    for case in ledger.cases:
        if not case.can_infer() or case.protected or case.expected not in lines:
            continue
        rows = [r for r in ledger.obligations if r.id in case.obligation_ids]
        if [r.text for r in rows if r.origin == "jira"] != [case.expected]:
            continue
        if not (code := case.code):
            citation = _mapped(case, rows, today, seeds)
        elif len(rows) == 1 and _related(case.expected, code.text) and source.supports(case, code):
            citation = f"{code.file}:{code.line} · {code.text}"
        else:
            continue
        if citation:
            found[case.id] = (case.expected, f"Ticket + Code · {lines[case.expected]} · {citation}")
    gap = f"Gap: checked {CITED_FILE_CAP} source lines. Further source checks need confirmation."
    return Inference(found, (LedgerGap(gap, "lead"),) if source.skipped else ())
