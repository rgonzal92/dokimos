"""Resolve one opening item at a time. Only new appends need current authority."""

from msgspec.structs import replace

from dokimos.core import SettingsError
from dokimos.core.report._env import HEX16, INCOMPLETE, ReportEnv
from dokimos.core.report._events import Batch, Decision, Review
from dokimos.core.report._grading import Grading
from dokimos.core.report._state import RunState, attempt_of


def check_observation(state: RunState, event: Review, env: ReportEnv) -> None:
    case = state.cases.get(state.start.observations.get(event.item, ""))
    if not case or Grading(state, env).outcome(case.id).verdict != "PASS":
        raise SettingsError("review.item needs a bound, passing observation. Leave unproven facts open.")
    claims = (e for e in reversed(state.claims.values()) if e.case == case.id)
    claim = next(claims, None)
    if not claim or not claim.decisive:
        raise SettingsError("Keep review.item open without a decisive assessment.")
    if claim.batch != event.reference:
        raise SettingsError("Copy review.reference from the bound passing assessment's batch ID.")
    if claim.actual != event.evidence:
        raise SettingsError("Copy review.evidence from the bound assessment's exact actual result.")


def activity_batch(state: RunState, review: Review) -> Batch:
    if len(review.resolved) != 1 or review.counts or review.reset_id or review.after or review.acknowledged:
        raise SettingsError("Use review.resolved for one activity with independent evidence.")
    kind, _, batch = review.resolved[0].partition(" in ")
    seen = (o for o in state.observations if o.began.binding.batch == batch and kind in o.activity())
    obs = next(seen, None)
    if (
        not obs
        or obs.error
        or kind in INCOMPLETE
        or obs.began.binding.graphql_required
        or kind.startswith("incomplete_")
    ):
        raise SettingsError("Leave incomplete or required activity open. Check review.resolved.")
    return obs.began.binding


def explain_activity(state: RunState, review: Review, env: ReportEnv) -> None:
    target = activity_batch(state, review)
    read = next((o for o in state.observations if o.began.binding.batch == review.reference), None)
    if not read or review.reference == target.batch:
        raise SettingsError("Cite a separate recorded check in review.reference.")
    b = read.began.binding
    shared = ("case", "attempt", "record", "revision", "build", "environment", "components")
    if any(getattr(b, name) != getattr(target, name) for name in shared):
        raise SettingsError("Use review.reference from the same attempt, record and deployment.")
    claim = next((a for a in state.claims.values() if a.batch == b.batch), None)
    if not (
        claim
        and claim.decisive
        and claim.conclusion == "match"
        and claim.independent_evidence == review.evidence
        and review.resolved[0] in review.evidence
        and read.began.ops == ["check"]
        and read.completed == 1
        and not read.error
        and read.has_counts()
        and not read.activity()
        and read.screenshot
        and env.image_bytes(read.screenshot)
    ):
        raise SettingsError("Cite matching assessment.independent_evidence and a decisive read-only check.")


def accept_console(state: RunState, review: Review) -> None:
    openings = {
        f"console in {e.began.binding.batch}"
        for e in state.observations
        if e.error in (None, "wait_timeout")
        and e.began.ops[:1] == ["goto"]
        and not e.began.binding.visit
        and state.decisions[attempt_of(e.began.binding)].rule == "Prerequisite"
    }
    alone = len(review.resolved) == 1 and not (review.counts or review.reset_id or review.after)
    if not alone or review.resolved[0] not in openings:
        raise SettingsError(
            "A user can accept only one console entry per review, from opening the page in a "
            "Prerequisite. Leave other activity open."
        )


def activity_review(run: str, state: RunState, event: Review, env: ReportEnv) -> Review:
    if event.source == "correction":
        standing = {entry for entries in state.reviews.values() for entry in entries} - state.corrected
        old = next((entry for entry in standing if event.reference == f"{run}:{entry}"), 0)
        if (
            not old
            or event.resolved
            or event.acknowledged
            or event.after
            or event.counts
            or event.reset_id
            or not event.evidence.strip()
        ):
            raise SettingsError(
                "Cite a current activity review as RUN:ENTRY in review.reference and give evidence."
            )
        return replace(event, after=old)
    if event.source == "observation":
        explain_activity(state, event, env)
    elif event.source == "rule":
        return event
    elif event.source == "user" and event.resolved and event.reference.strip():
        accept_console(state, event)
    elif event.after or event.reference:
        raise SettingsError("Omit review.reference and review.after for an acknowledgement.")
    elif event.resolved:
        if event.counts or event.reset_id:
            raise SettingsError("Keep review.resolved separate from reset counts.")
        return replace(event, acknowledged=event.resolved, resolved=[])
    return event


def admit(run: str, state: RunState, event: Review, env: ReportEnv) -> Review:
    """Return the review to save, once its source supports what it resolves."""
    opening = state.opening
    if not event.item:
        if set(event.resolved).intersection(opening.values()):
            raise SettingsError("Resolve one opening item with its source and reference.")
        event = activity_review(run, state, event, env)
        if event.counts or event.reset_id:
            validate_reset(event, state)
        elif not (event.resolved or event.acknowledged or event.source == "correction"):
            raise SettingsError("Identify a review.item, activity, reset or correction.")
        return event
    if event.item not in opening:
        raise SettingsError("Copy review.item from a blocking gap or question ID in this report.")
    if event.counts or event.reset_id:
        raise SettingsError("Record review.counts and reset_id separately from review.item.")
    for field in ("evidence", "reference"):
        if not getattr(event, field).strip():
            raise SettingsError(f"Supply review.{field} from the matching source for this item.")
    if event.source == "correction":
        correct(run, state, event)
    else:
        validate_source(state, event, env)
    return event


def validate_source(state: RunState, event: Review, env: ReportEnv) -> None:
    start, position = state.start, state.answered[event.item]
    if position > 0:
        raise SettingsError("Already resolved review.item. Use a correction for a mistaken resolution.")
    if event.after != -position:
        raise SettingsError("Use the reopening entry number for review.after, or omit it for a new item.")
    if event.resolved != [state.opening[event.item]]:
        raise SettingsError("Copy just the original text of review.item into review.resolved.")
    if event.source == "observation" and event.item in start.observations:
        check_observation(state, event, env)
        return
    if event.source == "rule" and event.item in start.requirements:
        return
    if event.source != "user":
        raise SettingsError(
            "Use an approved review.source for this item. Sign-in cannot prove a requirement."
        )


def correct(run: str, state: RunState, event: Review) -> None:
    position, texts = state.answered[event.item], list(state.opening.values())
    if position <= 0:
        raise SettingsError("Only correct a currently resolved review.item.")
    if event.reference != f"{run}:{position}":
        raise SettingsError("Copy review.reference as RUN:ENTRY from the resolution being corrected.")
    if event.resolved or event.after:
        raise SettingsError("Omit review.resolved and review.after when recording a correction.")
    original = state.events[position - 1]
    repeated = texts.count(state.opening[event.item]) != 1
    if isinstance(original, Review) and not original.item and repeated:
        raise SettingsError("Ambiguous historical answer. Keep the original and follow up explicitly.")


def reassess(state: RunState, batch: Batch) -> None:
    start, events = state.start, state.events
    if not any(isinstance(e, Review) and e.source == "correction" for e in events):
        return
    for key, position in state.answered.items():
        if key in start.observations or start.requirements.get(key, batch.case) != batch.case:
            continue
        if position < 0:
            raise SettingsError("A required condition was reopened. Resolve it before dependent work.")
        if position and isinstance(answer := events[position - 1], Review) and answer.after:
            if not any(isinstance(e, Decision) and e.case == batch.case for e in events[position:]):
                raise SettingsError("Reassess the corrected requirement in a new decision.")


def validate_reset(event: Review, state: RunState) -> None:
    if not event.counts or any(not k.startswith("unassigned_") or n <= 0 for k, n in event.counts.items()):
        raise SettingsError("Copy only the unassigned counts from browser_reset.")
    if not HEX16.fullmatch(event.reset_id):
        raise SettingsError("Use the reset_id from browser_reset. Never copy saved batch counts.")
    if any(isinstance(e, Review) and e.reset_id == event.reset_id for e in state.events):
        raise SettingsError("Reset already recorded. Review the report without repeating the reset.")
