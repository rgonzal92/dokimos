"""Decide which Test Cases an earlier run already settled."""

from collections.abc import Iterable

import msgspec

from dokimos.core import SettingsError
from dokimos.core.plan._batch import start_case
from dokimos.core.plan._model import CoverageLedger, PlannedCase, case_digest, case_pages
from dokimos.core.report import Start, case_blocked


class PriorRun(msgspec.Struct, frozen=True):
    """One run that was read. `plan` is the other plan that started it, when one links it."""

    run: str
    start: Start
    verdicts: dict[str, str]
    plan: CoverageLedger | None = None


def restamped(before: CoverageLedger, after: CoverageLedger) -> CoverageLedger:
    """Mark each case that no longer means what it did, so earlier runs stop counting for it.

    A case that is new to a final plan counts as edited, since an earlier one can have used its ID.
    """
    old = {case.id: case for case in before.cases}

    def stamped(case: PlannedCase) -> PlannedCase:
        known = old.get(case.id)
        if known and case_digest(before, known) == case_digest(after, case):
            return msgspec.structs.replace(case, after_runs=known.after_runs, edited=known.edited)
        edited = before.final or known is not None and known.edited
        return msgspec.structs.replace(case, after_runs=len(before.run_ids), edited=edited)

    return msgspec.structs.replace(after, inferred={}, cases=tuple(map(stamped, after.cases)))


def _same(ledger: CoverageLedger, case: PlannedCase, run: PriorRun) -> bool:
    """Whether the run tested what the case now means.

    If run IDs were cleared, a named run with a retained, unpaired link can still prove an
    unedited case by its original digest, just like a manual start.
    A linked start also needs its own position after the last edit, even when retrying a run ID.
    """
    recorded = next((c for c in run.start.cases if c.id == case.id), None)
    if not recorded or case_blocked(run.start, recorded) or case.blocker():
        return False
    plan = ledger if run.run in ledger.run_ids else run.plan
    if not plan:
        if run.start.plan_link and run.start.plan_link not in ledger.run_links[len(ledger.run_ids) :]:
            return False
        later = run.start.started_ms >= ledger.created_ms
        return later and not case.edited and start_case(ledger, case) == recorded
    tested = next((c for c in plan.cases if c.id == case.id), None)
    return bool(
        tested
        and case_pages(recorded.pages) == case_pages(tested.pages)
        and recorded.api == case.api
        and recorded.accessibility == case.accessibility
        and plan.owns(run.run, run.start.plan_link, tested.after_runs)
        and recorded.plan_digest == case_digest(plan, tested) == case_digest(ledger, case)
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
