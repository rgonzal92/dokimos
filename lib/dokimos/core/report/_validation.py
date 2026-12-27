"""Check each new or saved record against the entries before it."""

from collections import Counter
from unicodedata import category

import msgspec

from dokimos.core import SettingsError
from dokimos.core.report import _intermittent
from dokimos.core.report._env import READ_ONLY, ReadOnlyAttempt, unique
from dokimos.core.report._events import (
    ID,
    Assessment,
    Batch,
    Began,
    Decision,
    Event,
    Fault,
    Observation,
    RefreshJira,
    Review,
    Rollout,
    Start,
)
from dokimos.core.report._state import RunState, attempt_of, case_id, opening_items
from dokimos.core.revisions import safe_revision
from dokimos.core.sanitize import printable


def check_id(value: str, field: str) -> None:
    if not ID.fullmatch(value):
        raise SettingsError(
            f"Invalid {field}. Start with a letter or digit. "
            "Use 1–64 ASCII letters, digits, dots, underscores or hyphens."
        )


def _confirmed(active: Decision, event: Batch, label: str) -> bool:
    return (
        active.rule == "Current"
        and active.source in ("User", "User this run")
        and label in active.expected.splitlines()
        and not active.general
        and (not active.revision or active.revision == event.revision)
    )


def _single_snapshot(active: Decision, event: Batch) -> bool:
    """A passive check needs one plain action on a Snapshot."""
    grouped = event.checks or event.visit or event.navigation or active.intermittent
    return event.valid_snapshot() and not grouped


def _check_api(state: RunState, active: Decision, event: Batch) -> None:
    api = state.cases[event.case].api
    if api and api.requires != "status":
        raise SettingsError(f"API Gap · {api.gap()}")
    if event.verify_api and not (
        api and _confirmed(active, event, api.label()) and _single_snapshot(active, event)
    ):
        raise SettingsError("Verify the current API expectation with the user and bind a single Snapshot.")


def _check_accessibility(state: RunState, active: Decision, event: Batch) -> None:
    check = state.cases[event.case].accessibility
    label = check.confirmation() if event.scan and check else ""
    if label and not _confirmed(active, event, label):
        raise SettingsError("Confirm the exact required accessibility rule and scope with the user.")


def check_decision(state: RunState, event: Batch) -> None:
    active = state.active
    if state.moved or not active or active.case != event.case:
        raise SettingsError("Match the batch case to the active decision after any deployment.")
    if active.attempt != event.attempt:
        raise SettingsError("Copy batch.attempt from the active decision for this case.")
    if active.intermittent and state.last != active:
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
    _check_api(state, active, event)
    _check_accessibility(state, active, event)
    if active.rule == "Suggestion" and not (
        active.revision == event.revision and active.conditions.strip() and active.checkpoint.strip()
    ):
        raise SettingsError("Suggestion needs a matching revision, conditions and checkpoint.")


def validate_batch(state: RunState, event: Batch) -> None:
    check_decision(state, event)
    if event.scan and (
        event.verify_api
        or state.cases[event.case].accessibility is None
        or not state.active
        or not _single_snapshot(state.active, event)
        or state.active.rule in ("Preparation", "Prerequisite")
    ):
        raise SettingsError("Use scan with one declared accessibility case and a current Snapshot ID.")
    if event.navigation and (
        not state.active
        or state.active.rule not in ("Ticket + Code", "Suggestion")
        or state.active.live
        or state.cases[event.case].protected
        or event.visit
        or event.checks
        or state.recovery(event)
    ):
        raise SettingsError("Use navigation only for a fresh unprotected Suggestion or Ticket + Code batch.")
    if state.locked(event.record):
        raise SettingsError("Record locked by an uncertain action. Never replay.")
    if state.recovery(event, refusals=True) == attempt_of(event):
        need = "read-only Attempt" if state.recovery(event) else "Attempt"
        raise SettingsError(f"Start a new {need} with a fresh batch ID.")
    if attempt_of(event) in state.claims:
        raise SettingsError("batch.attempt is already assessed. Check the report. Never replay the action.")
    check_id(event.record, "batch.record")
    check_id(event.revision, "batch.revision")


def _plan_line(text: str) -> bool:
    """Expected values may include tabs and Unicode spaces, but still occupy one line."""
    return bool(text.strip()) and all(c.isprintable() or c == "\t" or category(c) == "Zs" for c in text)


def check_scope(start: Start) -> None:
    if start.advisories:
        required = set(start.criteria + start.pages + start.questions)
        required.update(p for c in start.cases for p in c.prerequisites)

        def normalize(text: str) -> str:
            return " ".join(text.casefold().split())

        counts = Counter(map(normalize, start.gaps))
        counts.update(map(normalize, required))
        indexed = {f"g{i}": text for i, text in enumerate(start.gaps, 1)}
        for key, kind in start.advisories.items():
            text = indexed.get(key, "")
            valid = _plan_line if kind == "lead" else printable
            if not valid(text) or counts[normalize(text)] != 1:
                raise SettingsError("Use a distinct, non-required gap ID for each advisory.")
    opening = opening_items(start)
    if start.observations.keys() & start.requirements.keys():
        raise SettingsError("Use each item in only one of start.observations or start.requirements.")
    for name, links in (("observations", start.observations), ("requirements", start.requirements)):
        for key, case in links.items():
            if key not in opening or case not in start.selected:
                raise SettingsError(
                    f"Link start.{name} from a blocking gap or question ID to a selected case."
                )


def validate_start(state: RunState, event: Start) -> None:
    if state.events:
        raise SettingsError("A run can have only one start. Read the existing report.")
    if event.configured_revision and not safe_revision(event.configured_revision):
        raise SettingsError("Use a known non-sensitive start.configured_revision.")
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
    check_scope(event)
    criteria = unique(event.criteria, "start.criteria", valid=_plan_line)
    pages = unique(event.pages, "start.pages")
    for i, c in enumerate(event.cases):
        label = f"start.cases[{i}]"
        unique(c.prerequisites, label + ".prerequisites")
        if not unique(c.criteria, label + ".criteria", valid=_plan_line) <= criteria:
            raise SettingsError(f"Copy {label}.criteria exactly from start.criteria.")
        if not unique(c.pages, label + ".pages") <= pages:
            raise SettingsError(f"Copy {label}.pages exactly from start.pages.")


def _fault_stop(state: RunState, event: Event) -> str:
    """Say what a recorded fault blocks. Empty means that the event may follow."""
    faults = state.faults
    if faults.whole:
        return "The recorded fault.category requires a stop of the whole run."
    blocked = ""
    case = state.cases.get(case_id(event) or "")
    if case and case.id in faults.blocked_cases:
        blocked = (
            "An unknown fault blocks this case for the rest of the run. Other cases may continue. "
            "Only its active Attempt can still be reclassified, with evidence."
        )
    elif case and not faults.blocked_pages.isdisjoint(case.pages or [""]):
        blocked = "Repeated automation faults block this case's Page. Cases on other Pages may continue."
    if isinstance(event, Decision):
        return blocked
    if isinstance(state.last, Fault):
        return blocked or "The last entry is a fault. Record a new decision with a higher attempt first."
    return ""


def validate_fault(state: RunState, event: Fault) -> None:
    last = state.last
    if not state.active or attempt_of(state.active) != attempt_of(event):
        raise SettingsError("Fault case and attempt must match the active decision.")
    check_id(event.cause, "fault.cause")
    if not printable(event.basis):
        raise SettingsError("Fault basis needs printable evidence.")
    if isinstance(last, Assessment):
        raise SettingsError("Record a fault before assessment. This attempt is assessed.")
    if isinstance(last, Fault) and last.category != "unknown":
        raise SettingsError("Fault already classified. Follow the stop rule.")


def _validate_scan(state: RunState, event: Began | Observation) -> None:
    if isinstance(event, Observation) and event.scan:
        batch = event.began.binding
        check = state.cases[batch.case].accessibility
        if not batch.scan or not check or event.scan.scope != check.scope():
            raise ValueError
    if isinstance(event, Began) and event.binding.scan and event.ops != ["check"]:
        raise SettingsError("Use scan with a single UI Check.")


def validate_browser(state: RunState, event: Began | Observation) -> None:
    if not state.events or state.last != (event.binding if isinstance(event, Began) else event.began):
        raise ValueError
    _validate_scan(state, event)
    if isinstance(event, Observation) or not (decision := state.active):
        return
    if (decision.rule == "Preparation" or event.binding.verify_api) and event.ops != ["click"]:
        raise ValueError
    if decision.live and (
        not event.ops or set(event.ops[:-1]) - {"check"} or event.ops[-1] not in ("check", "click")
    ):
        raise ValueError
    if nav := event.binding.navigation:
        if event.ops != [nav.op]:
            raise ReadOnlyAttempt
        return
    if not set(event.ops) - READ_ONLY:
        return
    saves = decision.general and decision.expected == "Persist"
    if saves and (event.ops != ["click"] or state.clicks.get(event.binding.case, set()) - state.refused):
        raise SettingsError("This change allows one Save click per case. Read the report before acting.")
    if decision.rule in ("Suggestion", "Ticket + Code", "Prerequisite") or state.recovery(event.binding):
        raise ReadOnlyAttempt


def validate_review(state: RunState, event: Review | Rollout) -> None:
    if not state.events or state.faults.whole:
        raise SettingsError("Review requires a started run without a pending fault stop.")
    if isinstance(event, Rollout):
        if not set(event.checked) <= set(state.start.selected):
            raise SettingsError("Use only selected case IDs in deployment.checked.")
    elif event.acknowledged:
        if event.resolved or event.item or event.counts or event.reset_id or not event.evidence.strip():
            raise SettingsError("Acknowledge observations separately with a reason in evidence.")
        open_activity = set(filter(state.is_open, unique(event.acknowledged, "review.acknowledged")))
        if not set(event.acknowledged) <= open_activity.difference(state.opening.values()):
            raise SettingsError("Copy only open activity into review.acknowledged. It stays visible.")
    elif event.resolved:
        if not event.evidence.strip():
            raise SettingsError("Review evidence is required.")
        known = {x for x in event.resolved if state.is_open(x)}.union(state.opening.values())
        if len(set(event.resolved)) != len(event.resolved) or not known.issuperset(event.resolved):
            raise SettingsError(
                "Invalid resolved list. Copy each open gap exactly once. "
                "Uncertain actions cannot be cleared by review. See skills/run/recovery.md."
            )


def validate_assessment(state: RunState, event: Assessment) -> None:
    prior = state.last_for.get(event.case)
    if isinstance(prior, Assessment):
        raise SettingsError("This case is already assessed. Read the report and do not replay the action.")
    if not isinstance(prior, Observation):
        raise SettingsError(
            "assessment.batch needs a recorded browser observation for this case. "
            "Check the report and leave missing evidence blocked. Never replay an uncertain action."
        )
    binding = prior.began.binding
    if binding.grants:
        raise SettingsError("assessment.batch cannot grade preparation. Use separate verification evidence.")
    if attempt_of(binding) != attempt_of(event):
        raise SettingsError("assessment.attempt must match the latest observation for this case.")
    if binding.batch != event.batch:
        raise SettingsError(
            "Invalid assessment.batch. Copy the full batch ID from this attempt's last observation. "
            "Correct only the assessment. Do not repeat the browser action."
        )


def validate_decision(state: RunState, event: Decision) -> None:
    event.check_preparation()
    _intermittent.validate(state, event)
    latest = state.latest.get(event.case)
    previous = latest.attempt if latest else 0
    if not printable(event.note):
        raise SettingsError("Provide a nonblank, printable decision.note.")
    if event.attempt <= previous:
        raise SettingsError(
            f"Use decision.attempt {previous + 1} for this case. Held decisions use a number too."
        )


def validate_case(state: RunState, event: Decision | Batch | Assessment | Fault) -> None:
    if not state.events or event.case not in state.start.selected:
        raise SettingsError(f"Use a selected case ID in the {event.__struct_config__.tag} record.")
    if isinstance(event, Fault):
        validate_fault(state, event)
        return
    if stop := _fault_stop(state, event):
        raise SettingsError(f"{stop} Follow the recovery guide. Do not replay.")
    if isinstance(event, Batch):
        validate_batch(state, event)
    elif isinstance(event, Assessment):
        validate_assessment(state, event)
    else:
        validate_decision(state, event)


class Transition(msgspec.Struct, frozen=True):
    """An accepted entry that is not part of the run until it is committed."""

    event: Event
    entry: int


class RunReducer:
    def __init__(self) -> None:
        self.state = RunState()

    def prepare(self, event: Event) -> Transition:
        """Refuse an entry that may not follow the current ones. Nothing changes yet."""
        if isinstance(event, (Began, Observation)):
            validate_browser(self.state, event)
        elif isinstance(event, (Review, Rollout)):
            validate_review(self.state, event)
        elif isinstance(event, RefreshJira):
            if not self.state.events or not self.state.start.ticket or event.jira is None:
                raise SettingsError("Refresh Jira only for a started ticket run.")
        elif isinstance(event, Start):
            validate_start(self.state, event)
        else:
            validate_case(self.state, event)
        return Transition(event, len(self.state.events) + 1)

    def fork(self) -> "RunReducer":
        """The same run apart, so entries that belong together can be checked before any is saved."""
        twin = RunReducer()
        for event in self.state.events:
            twin.state.apply(event)
        return twin

    def commit(self, transition: Transition) -> None:
        if transition.entry != len(self.state.events) + 1:
            raise ValueError
        self.state.apply(transition.event)

    def step(self, event: Event) -> None:
        self.commit(self.prepare(event))
