from collections.abc import Callable
from functools import cache
from itertools import groupby

import msgspec

from dokimos.core import SettingsError
from dokimos.core.report import _intermittent
from dokimos.core.report._correction import CaseEvidence, verifies_fix
from dokimos.core.report._deployment import Attempt, permits, retained, timelines
from dokimos.core.report._env import ReportEnv
from dokimos.core.report._events import (
    UNKNOWN_REVISIONS,
    Assessment,
    Batch,
    Began,
    Case,
    Confirmation,
    Decision,
    Event,
    Observation,
    Review,
    Rollout,
    Start,
)
from dokimos.core.report._preparation import changes, settings_current, shared_changes

READ_ONLY = {"goto", "wait", "check", "scroll", "field_state"}
BACKGROUND = {"unassigned_graphql", "unassigned_http", "unassigned_console", "unassigned_page"}
INCOMPLETE = {"graphql_incomplete", "frame_load_incomplete"}


def revision_label(batch: Batch) -> str:
    source = {"user": "user-confirmed", "declared": "declared, unverified"}.get(
        batch.revision_source or "", batch.revision_source or "source unrecorded"
    )
    return f"{batch.revision} ({source})"


def case_id(e: Event) -> str | None:
    if isinstance(e, (Start, Began, Review, Rollout)):
        return None
    return e.began.binding.case if isinstance(e, Observation) else e.case


def for_case(events: list[Event], case: str) -> list[Event]:
    return [e for e in events if case_id(e) == case]


def refused(events: list[Event]) -> set[str]:
    """Return the batches stopped before any step. Their writes never ran."""
    return {e.began.binding.batch for e in events if isinstance(e, Observation) and e.error == "preflight"}


def prevent_replay(events: list[Event], event: Began) -> None:
    if not set(event.ops) - READ_ONLY:
        return
    batch, changed = event.binding, False
    unsent = refused(events)
    assessed = {e.batch for e in events if isinstance(e, Assessment)}
    for e in reversed(events):
        if isinstance(e, Rollout):
            changed = True
        if isinstance(e, Began) and (changed or e.binding.revision != batch.revision):
            if e.binding.case == batch.case and e.binding.batch in assessed:
                raise SettingsError(
                    "This case was assessed under another batch.revision or deployment. "
                    "Never repeat its action. Use only read-only steps."
                )
            related = e.binding.case == batch.case or e.binding.record == batch.record
            if related and set(e.ops) - READ_ONLY and e.binding.batch not in unsent:
                raise SettingsError(
                    "An action already ran for this case or record before the recorded deployment. "
                    "Never repeat it. Use only read-only steps."
                    if changed
                    else "An action already ran for this case or record under another batch.revision. "
                    "Never repeat it. If the application did not change, copy the earlier batch.revision "
                    "exactly in a new Attempt for any other step. Otherwise use only read-only steps."
                )


def current_revision(start: Start, events: list[Event]) -> str:
    revision = ""
    setup = False
    for e in events:
        if isinstance(e, Decision):
            setup = start.started_ms > 0 and e.rule in ("Prerequisite", "Preparation")
        elif isinstance(e, Began) and not (setup and e.binding.revision.lower() in UNKNOWN_REVISIONS):
            revision = e.binding.revision
    return revision


def needs_review(kind: str) -> bool:
    return kind in ("console", "page") or kind.startswith("unassigned_")


def complete(o: Observation, a: Assessment) -> bool:
    if o.began.binding.revision.lower() in UNKNOWN_REVISIONS or o.began.binding.revision_source == "unknown":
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


def grade(
    start: Start, case: Case, attempt: Attempt, rollout: Rollout | None, image_bytes: Callable[[str], int]
) -> str:
    d, proof, a = attempt.decision, attempt.proof, attempt.assessment
    if (
        d.rule in ("Prerequisite", "Preparation")
        or (case.intent == "UNCONFIRMED" and not d.confirmed_intent)
        or (case.protected and not d.live)
        or not proof
        or not a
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
        or not all(complete(o, a) for o in proof)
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
        or (o.screenshot and not image_bytes(o.screenshot))
        or (o.last_clean and not image_bytes(o.last_clean[1]))
        for o in proof
    ):
        return "BLOCKED"
    if a.relevance == "unknown" or (a.relevance == "unrelated" and a.conclusion == "contradiction"):
        return "BLOCKED"
    return "FAIL" if a.conclusion == "contradiction" else "PASS"


def case_evidence(
    start: Start,
    case: Case,
    attempt: Attempt,
    claim: Assessment,
    rollouts: list[Rollout],
    image_bytes: Callable[[str], int],
) -> CaseEvidence:
    release = rollouts[attempt.epoch - 1] if attempt.epoch else None
    verdict = grade(start, case, attempt, release, image_bytes)
    return CaseEvidence(start, case, attempt.decision, attempt.proof, claim, verdict, release)


def disposition(
    case: Case, attempts: list[Attempt], rollouts: list[Rollout], verdict: str, versions: tuple[str, ...]
) -> tuple[str, str]:
    if not rollouts:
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
            unsent = refused([*proof])
            if any(set(o.began.ops) - READ_ONLY and o.began.binding.batch not in unsent for o in proof):
                return "BLOCKED", "blocked · never repeat a write"
            return "BLOCKED", "recheck · " + reason
        return verdict, "retained · unchanged components and conditions"
    if any(a.assessment and a.epoch < last.epoch for a in attempts):
        return verdict, "repeated · fresh read-only evidence"
    return verdict, ""


def corrected_reviews(events: list[Event]) -> set[int]:
    return {e.after for e in events if isinstance(e, Review) and not e.item and e.source == "correction"}


def clears_activity(review: Review) -> bool:
    accepted = review.source == "user" and bool(review.reference)
    return not review.item and (review.source in ("rule", "observation") or accepted)


def resolved_activity(events: list[Event]) -> set[str]:
    corrected = corrected_reviews(events)
    return {
        item
        for i, e in enumerate(events, 1)
        if isinstance(e, Review) and clears_activity(e) and i not in corrected
        for item in e.resolved
    }


def unexplained(proof: list[Observation], resolved: set[str]) -> bool:
    pending = {f"{k} in {o.began.binding.batch}" for o in proof for k in o.activity() if k not in BACKGROUND}
    return bool(pending - resolved)


class CaseOutcome(msgspec.Struct, frozen=True):
    verdict: str
    finding: str = ""
    history: tuple[str, ...] = ()


class Grading:
    """Evidence shared by cases in a single reading of the journal."""

    def __init__(self, start: Start, events: list[Event], env: ReportEnv) -> None:
        self.start = start
        self.rollouts, self.attempts = timelines(start, events)
        self.revision = current_revision(start, events)
        self.resolved = resolved_activity(events)
        self.changes = list(changes(events))
        self.shared = shared_changes(self.changes)
        self.image_bytes = cache(env.image_bytes)

    def conditions_met(self, case: Case, attempt: Attempt) -> bool:
        if self.start.scoped and unexplained(attempt.proof, self.resolved):
            return False
        last = attempt.proof[-1].began.binding
        return settings_current(self.start, self.shared, case, last, attempt.decision.live)


def outcome(case: Case, reading: Grading) -> CaseOutcome:
    start, rollouts, attempts = reading.start, reading.rollouts, reading.attempts.get(case.id)
    if not attempts:
        return CaseOutcome("BLOCKED")
    current = rollouts[-1].revisions(case) if rollouts else (reading.revision,)
    history: list[str] = []
    failures: list[tuple[tuple[str, ...], CaseEvidence]] = []
    verdict, versions = "BLOCKED", tuple[str, ...]()
    for attempt in attempts:
        verdict = "BLOCKED"
        if not attempt.assessment or not attempt.proof:
            continue
        found = case_evidence(start, case, attempt, attempt.assessment, rollouts, reading.image_bytes)
        verdict, release = found.verdict, found.deployment
        versions = release.revisions(case) if release else (attempt.proof[-1].began.binding.revision,)
        if verdict == "FAIL":
            failures.append((versions, found))
        if verdict == "PASS" and (
            not reading.conditions_met(case, attempt)
            or not all(verifies_fix(old, found) for _, old in failures)
        ):
            verdict = "BLOCKED"
        if start.started_ms and (failures or rollouts):
            parts = (f"{name}={rev}" for name, rev in zip(case.dependencies, versions, strict=False))
            label = ",".join(parts) if release else versions[0]
            history.append(
                f"{case.id} Attempt {attempt.decision.attempt} · {label} · {verdict}"
                f" · {revision_label(attempt.proof[-1].began.binding)}"
            )
    verdict, reason = disposition(case, attempts, rollouts, verdict, versions)
    failure = next((old.assessment for key, old in failures if key == current), None)
    if status := _intermittent.progress(case, attempts[-1], "FAIL" if failure else verdict):
        history.append(status)
    if failure:
        return CaseOutcome("FAIL", failure.finding or f"for {case.id}", tuple(history))
    if reason:
        history.append(f"Deployment {case.id} · {reason}")
    return CaseOutcome(verdict if versions == current else "BLOCKED", history=tuple(history))
