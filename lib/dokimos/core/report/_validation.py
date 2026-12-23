"""Check each new or saved record against the entries before it."""

from dokimos.core import SettingsError
from dokimos.core.report import _checks, _deployment, _intermittent, _resolutions
from dokimos.core.report._env import ReportEnv, printable
from dokimos.core.report._events import (
    ID,
    Assessment,
    Batch,
    Began,
    Decision,
    Event,
    Fault,
    Observation,
    Review,
    Rollout,
    Start,
)
from dokimos.core.report._grading import READ_ONLY, case_id, for_case, refused
from dokimos.core.report._preparation import (
    authorize,
    changes,
    check_history,
    settings_current,
    shared_changes,
)
from dokimos.core.report._render import READ_RECOVERY, RECOVERABLE, gaps, same_attempt, uncertain


def unique(items: list[str], field: str) -> set[str]:
    if len(set(items)) != len(items) or not all(map(printable, items)):
        raise SettingsError(f"Use distinct, nonblank, printable entries in {field}.")
    return set(items)


def check_id(value: str, field: str) -> None:
    if not ID.fullmatch(value):
        raise SettingsError(
            f"Invalid {field}. Start with a letter or digit. "
            "Use 1–64 ASCII letters, digits, dots, underscores or hyphens."
        )


class ReadOnlyAttempt(ValueError):
    """A refused write in an Attempt that may only read. Nothing is recorded, so its batch stays usable."""

    def __init__(self) -> None:
        super().__init__(
            "Write refused in a read-only Attempt (recovery, Suggestion or Prerequisite). Nothing ran. "
            "Use this batch only for goto, wait, check, scroll or field_state."
        )


def pending_recovery(events: list[Event], batch: Batch, *, errors: set[str] = READ_RECOVERY) -> Batch | None:
    for e in reversed(events):
        if isinstance(e, Observation) and (prior := e.began.binding).record == batch.record:
            if e.error in errors:
                return prior
            if not e.error and not same_attempt(prior, batch):
                break
    return None


def check_decision(events: list[Event], event: Batch) -> None:
    active = next((e for e in reversed(events) if isinstance(e, (Decision, Rollout))), None)
    if not isinstance(active, Decision) or active.case != event.case:
        raise SettingsError("Match the batch case to the active decision after any deployment.")
    if active.attempt != event.attempt:
        raise SettingsError("Copy batch.attempt from the active decision for this case.")
    if active.intermittent and events[-1] != active:
        raise SettingsError("Intermittent batch.attempt must immediately follow its decision. Do not replay.")
    if active.rule in ("Gap", "Stale Case"):
        raise SettingsError("decision.rule blocks this batch. Resolve the gap or stale case first.")
    if not active.verified and active.rule != "Prerequisite":
        raise SettingsError("decision.verified needs prerequisite proof before this batch.")
    if not active.authorized:
        raise SettingsError("Missing decision.authorized. Stop until you have authority for this action.")
    for field in ("source", "expected"):
        if not getattr(active, field).strip():
            raise SettingsError(f"Missing decision.{field}. Record the approved rule before acting.")
    if active.rule == "Suggestion" and not (
        active.revision == event.revision and active.conditions.strip() and active.checkpoint.strip()
    ):
        raise SettingsError("Suggestion needs a matching revision, conditions and checkpoint.")


def validate_batch(events: list[Event], event: Batch) -> None:
    check_decision(events, event)
    if any(e.binding.record == event.record for e in uncertain(events)):
        raise SettingsError("Record locked by an uncertain action. Never replay.")
    if (prior := pending_recovery(events, event, errors=RECOVERABLE)) and same_attempt(prior, event):
        need = "read-only Attempt" if pending_recovery(events, event) else "Attempt"
        raise SettingsError(f"Start a new {need} with a fresh batch ID.")
    if any(isinstance(e, Assessment) and same_attempt(e, event) for e in events):
        raise SettingsError("batch.attempt is already assessed. Check the report. Never replay the action.")
    check_id(event.record, "batch.record")
    check_id(event.revision, "batch.revision")


def validate_start(events: list[Event], event: Start) -> None:
    if events:
        raise SettingsError("A run can have only one start. Read the existing report.")
    ids = unique([c.id for c in event.cases], "start.cases[].id")
    for declared in ids:
        check_id(declared, "start.cases[].id")
    selected = unique(event.selected, "start.selected")
    if not selected or not selected <= ids:
        raise SettingsError("start.selected must contain one or more declared case IDs.")
    if (
        event.ticket
        and not event.ticket.isprintable()
        or event.command == "test"
        and not event.ticket.strip()
    ):
        raise SettingsError("Use a printable start.ticket. Ticket verification requires a ticket.")
    if event.command == "test" and selected != ids:
        raise SettingsError("Include every case ID in start.selected for ticket verification.")
    _resolutions.check_scope(event)
    criteria = unique(event.criteria, "start.criteria")
    pages = unique(event.pages, "start.pages")
    for i, c in enumerate(event.cases):
        label = f"start.cases[{i}]"
        unique(c.prerequisites, label + ".prerequisites")
        if not unique(c.criteria, label + ".criteria") <= criteria:
            raise SettingsError(f"Copy {label}.criteria exactly from start.criteria.")
        if not unique(c.pages, label + ".pages") <= pages:
            raise SettingsError(f"Copy {label}.pages exactly from start.pages.")


def _attempt_outcomes(events: list[Event]) -> list[tuple[str, tuple[str, str] | None]]:
    outcomes: list[tuple[str, tuple[str, str] | None]] = []
    positions: dict[tuple[str, int], int] = {}
    for e in events:
        if isinstance(e, Fault):
            key = (e.case, e.attempt)
            if key in positions:
                outcomes[positions[key]] = (e.case, (e.category, e.cause))
            else:
                positions[key] = len(outcomes)
                outcomes.append((e.case, (e.category, e.cause)))
        elif isinstance(e, Assessment) and e.decisive and e.conclusion in ("match", "contradiction"):
            outcomes.append((e.case, None))
    return outcomes


def _streak(current: tuple[str, set[str]], match: bool, cause: str, case: str) -> tuple[str, set[str]]:
    if not match:
        return "", set()
    prev_cause, prev_cases = current
    return (cause, prev_cases | {case}) if prev_cause == cause else (cause, {case})


def _fault_limits(start: Start, events: list[Event]) -> tuple[bool, set[str], set[str]]:
    pages_of = {c.id: tuple(c.pages) for c in start.cases}
    blocked_cases: set[str] = set()
    blocked_pages: set[str] = set()
    auto: dict[str, tuple[str, set[str]]] = {}
    env_streak: tuple[str, set[str]] = ("", set())
    unk_pages, unk_empty = set[str](), set[str]()
    for case, fault in _attempt_outcomes(events):
        pages = pages_of.get(case) or ("",)
        if not fault:
            env_streak, unk_pages, unk_empty = ("", set()), set(), set()
            for p in pages:
                auto.pop(p, None)
            continue
        category, cause = fault
        if category == "safety":
            return True, blocked_cases, blocked_pages
        env_streak = _streak(env_streak, category == "environment", cause, case)
        if category == "unknown":
            blocked_cases.add(case)
            (unk_pages if pages_of.get(case) else unk_empty).update(pages_of.get(case) or (case,))
        else:
            unk_pages, unk_empty = set(), set()
        for p in pages:
            auto[p] = _streak(auto.get(p, ("", set())), category == "automation", cause, case)
            if len(auto[p][1]) >= 3:
                blocked_pages.add(p)
        if len(env_streak[1]) >= 3 or len(unk_pages) >= 3 or len(unk_empty) >= 3:
            return True, blocked_cases, blocked_pages
    return False, blocked_cases, blocked_pages


def _fault_stop(start: Start, events: list[Event], next_event: Event) -> str:
    """Say what a recorded fault blocks. Empty means that the event may follow."""
    whole, blocked_cases, blocked_pages = _fault_limits(start, events)
    if whole:
        return "The recorded fault.category requires a stop of the whole run."
    if isinstance(next_event, (Review, Rollout)):
        return ""
    blocked = ""
    case = next((c for c in start.cases if c.id == case_id(next_event)), None)
    if case and case.id in blocked_cases:
        blocked = (
            "An unknown fault blocks this case for the rest of the run. Other cases may continue. "
            "Only its active Attempt can still be reclassified, with evidence."
        )
    elif case and not blocked_pages.isdisjoint(tuple(case.pages) or ("",)):
        blocked = "Repeated automation faults block this case's Page. Cases on other Pages may continue."
    if isinstance(next_event, Decision):
        return blocked
    if isinstance(events[-1], Fault):
        return blocked or "The last entry is a fault. Record a new decision with a higher attempt first."
    return ""


def check_stop(start: Start, events: list[Event], event: Event) -> None:
    last = events[-1]
    if isinstance(event, Fault):
        active = next((e for e in reversed(events) if isinstance(e, Decision)), None)
        if not active or not same_attempt(active, event):
            raise SettingsError("Fault case and attempt must match the active decision.")
        check_id(event.cause, "fault.cause")
        if not printable(event.basis):
            raise SettingsError("Fault basis needs printable evidence.")
        if isinstance(last, Assessment):
            raise SettingsError("Record a fault before assessment. This attempt is assessed.")
        if isinstance(last, Fault) and last.category != "unknown":
            raise SettingsError("Fault already classified. Follow the stop rule.")
        return
    if stop := _fault_stop(start, events, event):
        raise SettingsError(f"{stop} Follow the recovery guide. Do not replay.")
    if isinstance(event, Batch):
        validate_batch(events, event)


def _check_save(events: list[Event], event: Began) -> None:
    unsent = refused(events)
    if event.ops != ["click"] or any(
        isinstance(e, Began)
        and e.binding.case == event.binding.case
        and "click" in e.ops
        and e.binding.batch not in unsent
        for e in events
    ):
        raise SettingsError("This change allows one Save click per case. Read the report before acting.")


def validate_browser(events: list[Event], event: Began | Observation) -> None:
    if not events or events[-1] != (event.binding if isinstance(event, Began) else event.began):
        raise ValueError
    if isinstance(event, Began):
        decision = next(e for e in reversed(events) if isinstance(e, Decision))
        if decision.rule == "Preparation" and event.ops != ["click"]:
            raise ValueError
        if decision.live and (
            not event.ops or set(event.ops[:-1]) - {"check"} or event.ops[-1] not in ("check", "click")
        ):
            raise ValueError
        if not set(event.ops) - READ_ONLY:
            return
        if decision.general and decision.expected == "Persist":
            _check_save(events, event)
        if decision.rule in ("Suggestion", "Prerequisite") or pending_recovery(events, event.binding):
            raise ReadOnlyAttempt


def validate_review(events: list[Event], event: Review | Rollout) -> None:
    if not events or not isinstance(events[0], Start) or _fault_stop(events[0], events, event):
        raise SettingsError("Review requires a started run without a pending fault stop.")
    if isinstance(event, Rollout):
        if not set(event.checked) <= set(events[0].selected):
            raise SettingsError("Use only selected case IDs in deployment.checked.")
    elif event.acknowledged:
        observations = gaps(events[0], events)
        if event.resolved or event.item or event.counts or event.reset_id or not event.evidence.strip():
            raise SettingsError("Acknowledge observations separately with a reason in evidence.")
        if not unique(event.acknowledged, "review.acknowledged") <= set(observations) - set(
            _resolutions.items(events[0]).values()
        ):
            raise SettingsError("Copy only open activity into review.acknowledged. It stays visible.")
    elif event.resolved:
        known = set(_resolutions.items(events[0]).values()).union(gaps(events[0], events))
        if not event.evidence.strip():
            raise SettingsError("Review evidence is required.")
        if len(set(event.resolved)) != len(event.resolved) or not set(event.resolved) <= known:
            raise SettingsError(
                "Invalid resolved list. Copy each open gap exactly once. "
                "Uncertain actions cannot be cleared by review. See skills/run/recovery.md."
            )


def validate_assessment(events: list[Event], event: Assessment) -> None:
    prior = for_case(events, event.case)
    if prior and isinstance(prior[-1], Assessment):
        raise SettingsError("This case is already assessed. Read the report and do not replay the action.")
    if not prior or not isinstance(prior[-1], Observation):
        raise SettingsError(
            "assessment.batch needs a recorded browser observation for this case. "
            "Check the report and leave missing evidence blocked. Never replay an uncertain action."
        )
    binding = prior[-1].began.binding
    if binding.grants:
        raise SettingsError("assessment.batch cannot grade preparation. Use separate verification evidence.")
    if not same_attempt(binding, event):
        raise SettingsError("assessment.attempt must match the latest observation for this case.")
    if binding.batch != event.batch:
        raise SettingsError(
            "Invalid assessment.batch. Copy the full batch ID from this attempt's last observation. "
            "Correct only the assessment. Do not repeat the browser action."
        )


def validate(events: list[Event], event: Event) -> None:
    if isinstance(event, (Began, Observation)):
        validate_browser(events, event)
    elif isinstance(event, (Review, Rollout)):
        validate_review(events, event)
    elif isinstance(event, Start):
        validate_start(events, event)
    else:
        if not events or not isinstance(events[0], Start) or event.case not in events[0].selected:
            raise SettingsError(f"Use a selected case ID in the {event.__struct_config__.tag} record.")
        check_stop(events[0], events, event)
        if isinstance(event, (Fault, Batch)):
            return
        if isinstance(event, Assessment):
            validate_assessment(events, event)
            return
        event.check_preparation()
        _intermittent.validate(events[0], events, event)
        attempts = (e.attempt for e in events if isinstance(e, Decision) and e.case == event.case)
        previous = max(attempts, default=0)
        if not printable(event.note):
            raise SettingsError("Provide a nonblank, printable decision.note.")
        if event.attempt <= previous:
            raise SettingsError(
                f"Use decision.attempt {previous + 1} for this case. Held decisions use a number too."
            )


def check_deployment(events: list[Event], event: Batch | Began, env: ReportEnv) -> None:
    start = events[0]
    if not isinstance(start, Start):
        raise ValueError
    batch = event.binding if isinstance(event, Began) else event
    _resolutions.reassess(start, events, batch)
    active = next(e for e in reversed(events) if isinstance(e, Decision))
    case = next(c for c in start.cases if c.id == batch.case)
    if (
        start.scoped
        and isinstance(event, Batch)
        and any(
            isinstance(old, Batch) and same_attempt(old, batch) and old.record != batch.record
            for old in events
        )
    ):
        raise SettingsError(
            "Record alias changed within the attempt. Keep one record or separate prerequisite work."
        )
    if not settings_current(start, shared_changes(changes(events)), case, batch, active.live, dispatch=env):
        raise SettingsError("Recheck the shared setting and its version before dependent work.")
    if live := active.live:
        if not batch.bound(live) or active.revision and active.revision != batch.revision:
            raise SettingsError("Bind live Prerequisites to the current Snapshot and record.")
        check_history(events, batch, live, env)
        if live.prepare:
            batch.grants = authorize(batch, live, env, events)
    elif batch.row or batch.frame or batch.snapshot_id or case.protected and active.rule != "Prerequisite":
        raise SettingsError("This case needs live Prerequisites.")
    if batch.checks:
        _checks.validate(start, events, active, batch)
    _deployment.check(events, event, active, case, start, env)


def require_proof(fault: Fault) -> None:
    proof = fault.independent_evidence.strip()
    if fault.category in ("automation", "environment") and (
        not printable(proof) or proof.casefold() == fault.basis.strip().casefold()
    ):
        raise SettingsError("Provide separate fault.independent_evidence or use category unknown.")
