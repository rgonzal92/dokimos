"""Decide which Test Cases an earlier run already settled."""

from collections.abc import Iterable

import msgspec

from dokimos.core import SettingsError
from dokimos.core.plan._batch import start_case
from dokimos.core.plan._model import CoverageLedger, PlannedCase
from dokimos.core.report import Start

_LABELS = frozenset("id obligation_ids priority category source proof deferred after_runs edited".split())


class PriorRun(msgspec.Struct, frozen=True):
    """One run that was read. `plan` is the other plan that started it, when one links it."""

    run: str
    start: Start
    verdicts: dict[str, str]
    plan: CoverageLedger | None = None


def wording(case: PlannedCase, *ignored: str) -> tuple[str, ...]:
    """What the case does, without its labels. Letter case counts, because a check can depend on it."""
    names = (n for n in PlannedCase.__struct_fields__ if n not in _LABELS and n not in ignored)
    values = (getattr(case, name) for name in names)
    return tuple(v.rstrip(" .") if isinstance(v, str) else repr(v) for v in values)


def _meaning(ledger: CoverageLedger, case: PlannedCase) -> tuple[object, ...]:
    """What a result for the case proves: its wording and the text of everything it checks."""
    checks = {(r.id, r.origin, r.text) for r in ledger.obligations if r.id in case.obligation_ids}
    return wording(case, "status", "reason"), checks


def restamped(before: CoverageLedger, after: CoverageLedger) -> CoverageLedger:
    """Mark each case that no longer means what it did, so earlier runs stop counting for it."""
    old = {case.id: case for case in before.cases}

    def stamped(case: PlannedCase) -> PlannedCase:
        known = old.get(case.id)
        if known and _meaning(before, known) == _meaning(after, case):
            return msgspec.structs.replace(case, after_runs=known.after_runs, edited=known.edited)
        edited = known is not None and (known.edited or before.final)
        return msgspec.structs.replace(case, after_runs=len(before.run_ids), edited=edited)

    return msgspec.structs.replace(after, cases=tuple(map(stamped, after.cases)))


def _same(ledger: CoverageLedger, case: PlannedCase, run: PriorRun) -> bool:
    """Whether the run tested what the case now means.

    The journal keeps no steps. Without a plan behind it, only a case that was never edited can match.
    """
    plan = ledger if run.run in ledger.run_ids else run.plan
    if not plan:
        return not case.edited and start_case(ledger, case) in run.start.cases
    tested = next((c for c in plan.cases if c.id == case.id), None)
    recorded = next((c for c in run.start.cases if c.id == case.id), None)
    return bool(
        tested
        and recorded
        and tuple(recorded.pages) == case.pages
        and plan.run_ids.index(run.run) >= tested.after_runs
        and _meaning(plan, tested) == _meaning(ledger, case)
    )


def completed(ledger: CoverageLedger, runs: Iterable[PriorRun]) -> frozenset[str]:
    """The cases with a live PASS or FAIL that still holds for their present meaning."""
    done = set[str]()
    for run in runs:
        if run.start.ticket != ledger.ticket:
            if run.run in ledger.run_ids:
                continue
            raise SettingsError("A run named in --prior-runs tested another ticket.")
        done.update(
            case.id
            for case in ledger.cases
            if run.verdicts.get(case.id) in ("PASS", "FAIL") and _same(ledger, case, run)
        )
    return frozenset(done)
