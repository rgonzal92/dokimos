import stat
from itertools import groupby
from pathlib import Path

from dokimos.core import _intermittent
from dokimos.core._deployment import Attempt, permits, retained
from dokimos.core._deployment import timeline as timeline
from dokimos.core._preparation import settings_current
from dokimos.core.files import safe_file
from dokimos.core.run_events import (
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

READ_ONLY = {"goto", "wait", "check", "scroll", "field_state"}
BACKGROUND = {"unassigned_graphql", "unassigned_http", "unassigned_console", "unassigned_page"}
INCOMPLETE = {"graphql_incomplete", "frame_load_incomplete"}


def revision_label(batch: Batch) -> str:
    source = {"user": "user-confirmed", "declared": "declared, unverified"}.get(
        batch.revision_source or "", batch.revision_source or "source unrecorded"
    )
    return f"{batch.revision} ({source})"


def for_case(events: list[Event], case: str) -> list[Event]:
    return [
        e
        for e in events
        if not isinstance(e, (Start, Began, Review, Rollout))
        and (e.began.binding.case if isinstance(e, Observation) else e.case) == case
    ]


def prevent_replay(events: list[Event], event: Began) -> None:
    if not set(event.ops) - READ_ONLY:
        return
    batch, changed = event.binding, False
    assessed = {e.batch for e in events if isinstance(e, Assessment)}
    for e in reversed(events):
        if isinstance(e, Rollout):
            changed = True
        if isinstance(e, Began) and (changed or e.binding.revision != batch.revision):
            if e.binding.case == batch.case and e.binding.batch in assessed:
                raise ValueError
            if (e.binding.case == batch.case or e.binding.record == batch.record) and set(e.ops) - READ_ONLY:
                raise ValueError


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


def image_bytes(filename: str) -> int:
    try:
        image = Path(filename).lstat()
    except OSError:
        return 0
    return image.st_size if safe_file(image) and stat.S_ISREG(image.st_mode) else 0


def grade(
    start: Start,
    case: Case,
    d: Decision,
    proof: list[Observation],
    a: Assessment,
    rollout: Rollout | None = None,
) -> str:
    if d.rule in ("Prerequisite", "Preparation") or (case.intent == "UNCONFIRMED" and not d.confirmed_intent):
        return "BLOCKED"
    if not proof or not a.supports(case, d, proof) or (case.protected and not d.live):
        return "BLOCKED"
    first, last = proof[0], proof[-1]
    if case.transition and (
        not first.screenshot
        or first.screenshot == last.screenshot
        or not first.began.ops
        or set(first.began.ops) - {"check", "wait"}
    ):
        return "BLOCKED"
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
            if any(set(o.began.ops) - READ_ONLY for a in attempts for o in a.proof):
                return "BLOCKED", "blocked · never repeat a write"
            return "BLOCKED", "recheck · " + reason
        return verdict, "retained · unchanged components and conditions"
    if any(a.assessment and a.epoch < last.epoch for a in attempts):
        return verdict, "repeated · fresh read-only evidence"
    return verdict, ""


def corrected_reviews(events: list[Event]) -> set[int]:
    return {e.after for e in events if isinstance(e, Review) and not e.item and e.source == "correction"}


def resolved_activity(events: list[Event]) -> set[str]:
    corrected = corrected_reviews(events)
    return {
        item
        for i, e in enumerate(events, 1)
        if isinstance(e, Review) and not e.item and e.source in ("rule", "observation") and i not in corrected
        for item in e.resolved
    }


def unexplained(proof: list[Observation], events: list[Event]) -> bool:
    pending = {f"{k} in {o.began.binding.batch}" for o in proof for k in o.activity() if k not in BACKGROUND}
    return bool(pending - resolved_activity(events))


def outcome(
    start: Start,
    case: Case,
    events: list[Event],
    findings: dict[str, list[str]],
    revision: str,
    history: list[str],
) -> str:
    rollouts, attempts = timeline(start, events, case)
    if not attempts:
        return "BLOCKED"
    current = rollouts[-1].revisions(case) if rollouts else (revision,)
    failures: list[tuple[tuple[str, ...], Attempt]] = []
    verdict, versions = "BLOCKED", tuple[str, ...]()
    for attempt in attempts:
        verdict = "BLOCKED"
        if not attempt.assessment or not attempt.proof:
            continue
        release = rollouts[attempt.epoch - 1] if attempt.epoch else None
        versions = release.revisions(case) if release else (attempt.proof[-1].began.binding.revision,)
        verdict = grade(start, case, attempt.decision, attempt.proof, attempt.assessment, release)
        if verdict == "FAIL":
            failures.append((versions, attempt))
        if verdict == "PASS" and (
            start.scoped
            and unexplained(attempt.proof, events)
            or not settings_current(events, case, attempt.proof[-1].began.binding, attempt.decision.live)
            or not all(attempt.corrected(start, case, old, release) for _, old in failures)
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
        findings.setdefault(failure.finding or f"for {case.id}", []).append(case.id)
        return "FAIL"
    if reason:
        history.append(f"Deployment {case.id} · {reason}")
    return verdict if versions == current else "BLOCKED"
