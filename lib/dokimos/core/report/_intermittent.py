import msgspec

from dokimos.core import SettingsError
from dokimos.core.report._deployment import Attempt
from dokimos.core.report._events import (
    ID,
    UNKNOWN_REVISIONS,
    Assessment,
    Case,
    Decision,
    Event,
    Observation,
    Start,
)


def validate(start: Start, events: list[Event], d: Decision) -> None:
    if d.rule in ("Preparation", "Prerequisite", "Gap", "Stale Case"):
        if d.intermittent or d.offset:
            raise SettingsError("Use decision.intermittent only for a current test rule.")
        return
    previous = next(
        (e for e in reversed(events) if isinstance(e, Decision) and e.case == d.case and e.intermittent),
        None,
    )
    if not (plan := d.intermittent):
        if previous or d.offset:
            raise SettingsError("Keep the original decision.intermittent plan across attempts.")
        return
    case = next(c for c in start.cases if c.id == d.case)
    intent = d.confirmed_intent if case.intent == "UNCONFIRMED" else case.intent
    if (
        not d.live
        or d.live.route not in case.pages
        or case.transition
        or d.general
        or intent not in ("VERIFY FIX", "REPRODUCE")
        or d.rule != "Current"
        or not d.conditions.strip()
        or not d.checkpoint.strip()
        or not ID.fullmatch(d.revision)
        or d.revision.lower() in UNKNOWN_REVISIONS
        or not 0 <= d.offset < plan.threshold
    ):
        raise SettingsError("Verify intermittent intent, live route, conditions, checkpoint and revision.")
    plan.bind(d.live, d.revision, d.offset)
    _continue(d, previous, events[-1])
    if not d.offset and any(
        isinstance(o, Observation)
        and o.began.binding.case == d.case
        and o.began.binding.revision == d.revision
        and o.generation >= plan.number(0)
        for o in events
    ):
        raise SettingsError("Use a fresh independently observed decision.intermittent.generation.")


def _continue(d: Decision, previous: Decision | None, last: Event) -> None:
    if d.offset and (
        not previous
        or d.offset != previous.offset + 1
        or d.attempt != previous.attempt + 1
        or not isinstance(last, Observation)
        or last.error
        or last.activity()
        or last.errors_observed
        or not last.live_checked
        or d != msgspec.structs.replace(previous, attempt=d.attempt, offset=d.offset)
    ):
        raise SettingsError("Invalid decision.offset. Stop and inspect the last independent observation.")
    if previous and (old := previous.intermittent) and (plan := d.intermittent):
        generation = old.generation[0], plan.generation[1]
        if plan != msgspec.structs.replace(old, generation=generation):
            raise SettingsError(
                "Keep decision.intermittent unchanged except for the new observed generation."
            )


def sufficient(d: Decision, proof: list[Observation], a: Assessment) -> bool:
    if not (plan := d.intermittent):
        return True
    if len(proof) != d.offset + 1 or len({o.began.binding.batch for o in proof}) != len(proof):
        return False
    for i, o in enumerate(proof):
        batch = o.began.binding
        if (
            not d.live
            or not o.live_checked
            or o.generation != plan.number(i)
            or o.route != d.live.route
            or o.began.ops != ["check"]
            or batch.attempt != d.attempt - d.offset + i
            or batch.record != proof[0].began.binding.record
            or batch.revision != d.revision
            or o.activity()
            or o.errors_observed
            or plan.visual
            and not o.screenshot
            or o.error
            and i != d.offset
        ):
            return False
    if a.conclusion == "contradiction":
        if d.offset and not proof[-2].screenshot:
            last = proof[-1].last_clean
            if not last or last[0] != proof[-2].began.binding.batch:
                return False
        return proof[-1].error == "check_failed"
    return len(proof) == plan.threshold and not proof[-1].error


def progress(case: Case, last: Attempt, verdict: str) -> str:
    d = last.decision
    if not (plan := d.intermittent):
        return ""
    checked = sum(o.live_checked and not o.activity() and not o.errors_observed for o in last.proof)
    line = f"{case.id} · {len(last.proof)} Attempts · {checked}/{plan.threshold} independent observations"
    if verdict == "FAIL":
        return line + " · Symptom reproduced"
    if any(o.error == "check_failed" for o in last.proof):
        return line + " · Review the mismatch"
    if "REPRODUCE" in (case.intent, d.confirmed_intent):
        return line + " · Symptom not reproduced"
    if verdict == "BLOCKED":
        return line + " · Symptom not reproduced — fix verification inconclusive"
    return line
