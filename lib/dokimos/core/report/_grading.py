"""Derive each verdict from the recorded evidence (ADR-0016)."""

from collections.abc import Callable
from functools import cache
from itertools import groupby

import msgspec

from dokimos.core.endpoints import page_route
from dokimos.core.report import _intermittent
from dokimos.core.report._correction import CaseEvidence, verifies_fix
from dokimos.core.report._deployment import UNRECORDED, case_rollout, permits, retained, revision_blocks
from dokimos.core.report._env import BACKGROUND, INCOMPLETE, READ_ONLY, ReportEnv
from dokimos.core.report._events import (
    Assessment,
    Batch,
    Case,
    Confirmation,
    Decision,
    Observation,
    Rollout,
    Start,
)
from dokimos.core.report._preparation import settings_current
from dokimos.core.report._state import SETUP, AssessedRecord, Attempt, RunState, case_blocked, needs_review


def revision_label(batch: Batch, start: Start) -> str:
    """The revision after the word Application."""
    if (start.unrecorded or batch.revision_unconfigured) and batch.revision_source == "unknown":
        return UNRECORDED.removeprefix("Application ")
    source = {"user": "user-confirmed", "declared": "declared, unverified", "config": "from config"}.get(
        batch.revision_source or "", batch.revision_source or "source unrecorded"
    )
    return f"{batch.revision} ({source})"


def complete(start: Start, case: Case, d: Decision, o: Observation, a: Assessment) -> bool:
    batch = o.began.binding
    if revision_blocks(start, case, d, batch):
        return False
    kinds = o.activity()
    if not o.has_counts() or o.duration_ms < 0 or INCOMPLETE & kinds:
        return False
    if not a.explanation.strip() and not all(map(needs_review, kinds)):
        return False
    if o.error == "check_failed" and a.conclusion == "contradiction":
        return o.completed == len(o.began.ops) - 1 and o.began.ops[-1] == "check"
    return not o.error and o.completed == len(o.began.ops)


def _shows_start(first: Observation, last: Observation) -> bool:
    ops = set(first.began.ops)
    return bool(first.screenshot and first.screenshot != last.screenshot and ops and ops <= {"check", "wait"})


def missing_image(o: Observation, size: Callable[[str], int]) -> bool:
    return bool((o.screenshot and not size(o.screenshot)) or (o.last_clean and not size(o.last_clean[1])))


def grade(start: Start, case: Case, record: AssessedRecord, rollout: Rollout | None) -> str:
    d, proof, a = record.decision, record.proof, record.assessment
    if (
        d.rule in SETUP
        or case_blocked(start, case)
        or (case.intent == "UNCONFIRMED" and not d.confirmed_intent)
        or (case.protected and not d.live)
        or not a.supports(case, d, proof)
        or (case.transition and not _shows_start(proof[0], proof[-1]))
    ):
        return "BLOCKED"
    last = proof[-1]
    if d.rule == "Suggestion" and a.confirmation != Confirmation(
        last.began.binding.revision, d.checkpoint, d.conditions, d.expected, last.began.binding.build
    ):
        return "BLOCKED"
    if (
        not last.screenshot
        or not all(complete(start, case, d, o, a) for o in proof)
        or not _intermittent.sufficient(d, proof, a)
    ):
        return "BLOCKED"
    for ops, repeats in groupby(proof, key=lambda o: o.began.ops):
        checks = list(repeats)
        if ops == ["check"] and len(checks) > 1 and not (checks[0].screenshot and checks[-1].screenshot):
            return "BLOCKED"
    if any(
        ((case.transition or a.require_same_record) and o.began.binding.record != last.began.binding.record)
        or o.began.binding.revision != last.began.binding.revision
        or o.began.binding.build != last.began.binding.build
        or (d.live and (not o.live_checked or not o.began.binding.bound(d.live)))
        or not permits(start, case, d, o.began.binding, o.began.at, rollout)
        for o in proof
    ):
        return "BLOCKED"
    if a.relevance == "unknown" or (a.relevance == "unrelated" and a.conclusion == "contradiction"):
        return "BLOCKED"
    return _verdict(case, proof, a)


def _verdict(case: Case, proof: list[Observation], a: Assessment) -> str:
    if a.conclusion == "contradiction":
        return "FAIL"
    pages = set(map(page_route, case.pages))
    blocked = False
    if case.api:
        selected = [o for o in proof if o.began.binding.verify_api]
        if (
            len(selected) != 1
            or not (api := selected[0].api)
            or api.gap
            or page_route(selected[0].route or "") not in pages
        ):
            blocked = True
        elif api.status != case.api.status:
            return "FAIL"
    if case.accessibility and case.accessibility.required:
        scans = [o for o in proof if o.began.binding.scan]
        if not scans:
            return "BLOCKED"
        for o in scans:
            if not o.scan or o.scan.gap or not o.screenshot or page_route(o.route or "") not in pages:
                blocked = True
                continue
            outcomes = {r.outcome for r in o.scan.rules if r.rule == case.accessibility.required}
            if "violation" in outcomes:
                return "FAIL"
            blocked = blocked or outcomes != {"passed"}
    return "BLOCKED" if blocked else "PASS"


def disposition(
    start: Start,
    case: Case,
    attempts: list[Attempt],
    rollouts: list[Rollout],
    verdict: str,
    versions: tuple[str, ...],
) -> tuple[str, str]:
    if not rollouts or not case_rollout(start, case, rollouts[-1]):
        return verdict, ""
    last = attempts[-1]
    if not rollouts[-1].revisions(case):
        return "BLOCKED", "blocked · missing or conflicting Deployment Evidence"
    if not last.assessment or verdict == "BLOCKED":
        return "BLOCKED", "blocked · fresh proof needed"
    if last.epoch < len(rollouts):
        reason = retained(case, last, rollouts[last.epoch :], versions)
        if reason:
            proof = [o for a in attempts for o in a.proof]
            refused = {o.began.binding.batch for o in proof if o.error == "preflight"}
            if any(set(o.began.ops) - READ_ONLY and o.began.binding.batch not in refused for o in proof):
                return "BLOCKED", "blocked · never repeat a write"
            return "BLOCKED", "recheck · " + reason
        return verdict, "retained · unchanged components and conditions"
    if any(a.assessment and a.epoch < last.epoch for a in attempts):
        return verdict, "repeated · fresh read-only evidence"
    return verdict, ""


class CaseOutcome(msgspec.Struct, frozen=True):
    verdict: str
    finding: str = ""
    history: tuple[str, ...] = ()
    rule: str = ""


class Grading:
    """Grade the cases of one reading of a run. Each case and image is examined once."""

    def __init__(self, state: RunState, env: ReportEnv) -> None:
        self.state = state
        self.env = env
        self.image_bytes = cache(env.image_bytes)
        self.outcome = cache(self._outcome)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Grading) and (self.state.events, self.env) == (other.state.events, other.env)

    def evidence(self, record: AssessedRecord) -> CaseEvidence:
        return self._assess(record)[0]

    def _assess(self, record: AssessedRecord) -> tuple[CaseEvidence, bool]:
        d, proof, claim = record.decision, record.proof, record.assessment
        start, case = self.state.start, self.state.cases[d.case]
        recorded = self.state.rollouts[record.epoch - 1] if record.epoch else None
        release = case_rollout(start, case, recorded)
        verdict = grade(start, case, record, release)
        contradiction = verdict == "FAIL"
        if verdict != "BLOCKED" and any(missing_image(o, self.image_bytes) for o in proof):
            verdict = "BLOCKED"
        return CaseEvidence(start, case, d, proof, claim, verdict, release), contradiction

    def _conditions_met(self, case: Case, attempt: AssessedRecord) -> bool:
        if self.state.start.scoped and any(
            not self.state.has_review(f"{kind} in {o.began.binding.batch}")
            for o in attempt.proof
            for kind in o.activity() - BACKGROUND
        ):
            return False
        last = attempt.proof[-1].began.binding
        return settings_current(self.state, case, last, attempt.decision.live)

    def _outcome(self, case_id: str) -> CaseOutcome:
        state, case = self.state, self.state.cases[case_id]
        rollouts, attempts = state.rollouts, state.attempts.get(case_id)
        if not attempts:
            return CaseOutcome("BLOCKED")
        release = case_rollout(state.start, case, rollouts[-1] if rollouts else None)
        revision = state.case_revisions.get(case_id, "") if state.start.unrecorded else state.revision
        current = release.revisions(case) if release else (revision,)
        history: list[str] = []
        failures: list[tuple[tuple[str, ...], CaseEvidence]] = []
        verdict, versions = "BLOCKED", tuple[str, ...]()
        for attempt in (each.record() for each in attempts):
            verdict = "BLOCKED"
            if not attempt:
                continue
            found, contradiction = self._assess(attempt)
            verdict, release = found.verdict, found.deployment
            versions = release.revisions(case) if release else (attempt.proof[-1].began.binding.revision,)
            if contradiction:
                failures.append((versions, found))
            if verdict == "PASS" and (
                not self._conditions_met(case, attempt)
                or not all(old.verdict == "FAIL" and verifies_fix(old, found) for _, old in failures)
            ):
                verdict = "BLOCKED"
            if state.start.started_ms and (failures or rollouts):
                history.append(_history_line(found, versions, verdict))
        verdict, reason = disposition(state.start, case, attempts, rollouts, verdict, versions)
        failure = next((old for key, old in failures if key == current and old.verdict == "FAIL"), None)
        if status := _intermittent.progress(case, attempts[-1], "FAIL" if failure else verdict):
            history.append(status)
        if failure:
            finding = failure.assessment.finding or f"for {case.id}"
            return CaseOutcome("FAIL", finding, tuple(history), failure.decision.rule)
        if reason:
            history.append(f"Deployment {case.id} · {reason}")
        result = verdict if versions == current else "BLOCKED"
        return CaseOutcome(result, history=tuple(history), rule=attempts[-1].decision.rule)


def _history_line(found: CaseEvidence, versions: tuple[str, ...], verdict: str) -> str:
    parts = (f"{name}={rev}" for name, rev in zip(found.case.dependencies, versions, strict=False))
    label = ",".join(parts) if found.deployment else versions[0]
    return (
        f"{found.case.id} Attempt {found.decision.attempt} · {label} · {verdict}"
        f" · {revision_label(found.proof[-1].began.binding, found.start)}"
    )
