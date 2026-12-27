"""Tell the runner what it needs from a started plan, so it never has to read the saved file."""

import msgspec

from dokimos.core.plan._batch import BatchSelection
from dokimos.core.plan._model import PlannedCase
from dokimos.core.report import RecordResult

_ROWS = 100


class _OutsideCheck(msgspec.Struct, frozen=True, rename={"tool": "with"}):
    check: str
    tool: str
    reason: str


class _Handoff(
    msgspec.Struct,
    frozen=True,
    kw_only=True,
    omit_defaults=True,
    rename={"dokimos_build": "plan_build", "omitted": "outside_browser_omitted"},
):
    """Fields print in this order. Only those with a default are left out when empty."""

    run: str
    started_ms: int = 0
    plan: str
    dokimos_build: str
    cases: tuple[PlannedCase, ...]
    deferred: dict[str, str]
    gaps: list[str]
    advisories: dict[str, str] = {}
    questions: list[str]
    inferred: dict[str, str] = {}
    configured_revision: str = ""
    notes: tuple[str, ...]
    outside_browser: tuple[_OutsideCheck, ...]
    omitted: int = 0


def runner_handoff(run: str, picked: BatchSelection, recorded: RecordResult) -> _Handoff:
    ledger, start = picked.ledger, picked.start
    cases = {case.id: case for case in ledger.cases}
    outside = [row for row in ledger.obligations if row.disposition == "outside_browser"]
    return _Handoff(
        run=run,
        started_ms=recorded.started_ms,
        plan=f".dokimos/plans/{ledger.plan_id}.md",
        dokimos_build=ledger.dokimos_build,
        cases=tuple(cases[key].for_run() for key in picked.selected),
        deferred=picked.deferred,
        gaps=start.gaps,
        advisories=dict(start.advisories),
        questions=start.questions,
        inferred=ledger.inferred,
        configured_revision=recorded.configured_revision,
        notes=ledger.notes,
        outside_browser=tuple(_OutsideCheck(r.text, r.outside, r.reason) for r in outside[:_ROWS]),
        omitted=max(0, len(outside) - _ROWS),
    )
