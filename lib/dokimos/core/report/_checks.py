"""Bind independent read-only expectations to one request without saving steps."""

from hashlib import sha256

import msgspec

from dokimos.core import SettingsError
from dokimos.core.models import BoundCheck, CheckResult, MacroStep
from dokimos.core.report._env import ReportEnv
from dokimos.core.report._events import (
    UNKNOWN_REVISIONS,
    Batch,
    Decision,
    Fault,
    Observation,
    Review,
    Rollout,
)
from dokimos.core.report._state import RunState


class Choice(msgspec.Struct, forbid_unknown_fields=True):
    case: str
    attempt: int
    expected: str
    target: str
    value: str
    authorized: bool
    independent: bool


def fingerprint(step: MacroStep) -> str:
    return sha256(msgspec.json.encode(step)).hexdigest()


class Checks(msgspec.Struct, tag="checks", tag_field="kind", forbid_unknown_fields=True):
    batch: Batch
    items: tuple[Choice, ...]

    def bind(self) -> Batch:
        if self.batch.checks or self.batch.visit or not 2 <= len(self.items) <= 3:
            raise SettingsError("Use 2–3 checks.items and omit checks.batch.visit and checks.batch.checks.")
        if self.batch.case != self.items[0].case:
            raise SettingsError("Match checks.batch.case to the first item.")
        bindings = []
        for item in self.items:
            if not item.authorized or not item.independent or not item.target or not item.value:
                raise SettingsError("Only group authorized independent checks.items with target and value.")
            step = MacroStep("check", item.target, item.value, self.batch.row)
            bindings.append(BoundCheck(item.case, item.attempt, item.expected, fingerprint(step)))
        return msgspec.structs.replace(self.batch, checks=tuple(bindings))


def eligible(d: Decision, batch: Batch) -> bool:
    live = d.live
    return bool(
        d.rule == "Current"
        and d.authorized
        and d.verified
        and d.source == "User this run"
        and not (d.general or d.confirmed_intent or d.intermittent or d.deployment or d.deployment_fix)
        and live
        and live.identity
        and live.release
        and live.release[1] == batch.revision
        and batch.revision.lower() not in UNKNOWN_REVISIONS
        and not live.prepare
        and d.checkpoint in ("", d.expected)
        and batch.bound(live)
        and batch.row
        and not batch.visit
    )


def verify(state: RunState, d: Decision, batch: Batch) -> None:
    first, start = batch.checks[0], state.start
    if (
        not d.live
        or start.questions
        or start.gaps
        or len(batch.checks) not in (2, 3)
        or (first.case, first.attempt, first.expected) != (d.case, d.attempt, d.expected)
        or len({b.case for b in batch.checks}) != len(batch.checks)
        or len({b.digest for b in batch.checks}) != len(batch.checks)
        or any(isinstance(e, (Fault, Review, Rollout)) for e in state.events)
    ):
        raise SettingsError("Use distinct checks.items matching the decision in a clean run.")
    cases = {c.id: c for c in start.cases if c.id in start.selected}
    for b in batch.checks:
        c = cases.get(b.case)
        prior = [e for e in state.decisions.values() if e.case == b.case and e != d]
        if (
            not c
            or c.intent != "CHECK BEHAVIOR"
            or not c.protected
            or c.transition
            or c.dependencies
            or c.shared
            or c.criteria != [b.expected]
            or c.pages != [d.live.route]
            or not c.prerequisites
            or c.prerequisites != cases[d.case].prerequisites
            or b.attempt != 1 + max((e.attempt for e in prior), default=0)
            or any(e.rule != "Prerequisite" for e in prior)
        ):
            raise SettingsError("Match checks.items to selected cases with common prerequisites.")
    if any(o.error or o.activity() or o.errors_observed for o in state.observations):
        raise SettingsError("Stop grouped checks after unexpected activity. Inspect the report.")


def validate(state: RunState, d: Decision, batch: Batch) -> None:
    if not eligible(d, batch):
        raise SettingsError(
            "This checks.batch is ineligible. Verify the decision, release and row or check cases separately."
        )
    if batch.case == batch.checks[0].case:
        verify(state, d, batch)
    if not any((b.case, b.attempt, b.expected) == (d.case, d.attempt, d.expected) for b in batch.checks):
        raise SettingsError("Match checks.items case, attempt and expected to the active decision.")


def check_result(obs: Observation, env: ReportEnv) -> CheckResult:
    batch, error = obs.began.binding, obs.error
    if error in (None, "check_failed"):
        if (
            not obs.live_checked
            or not obs.has_counts()
            or not obs.screenshot
            or not env.image_bytes(obs.screenshot)
        ):
            error = "missing evidence"
        elif obs.errors_observed or obs.activity():
            error = "passive activity"
    return CheckResult(
        batch.case,
        batch.attempt,
        batch.batch,
        obs.completed,
        obs.screenshot,
        obs.counts,
        error,
        obs.duration_ms,
        obs.errors_observed,
    )
