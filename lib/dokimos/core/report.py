import fcntl
import os
import secrets
import stat
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import msgspec

from dokimos.core import SettingsError, _checks, _deployment, _intermittent, _resolutions
from dokimos.core._checks import fingerprint as fingerprint
from dokimos.core._plan import Plan as Plan
from dokimos.core._preparation import authorize as authorize
from dokimos.core._preparation import check_history, settings_current
from dokimos.core._render import LIMIT, RECOVERABLE, gaps
from dokimos.core._render import MAX_RUN as MAX_RUN
from dokimos.core._render import render as render
from dokimos.core._render import same_attempt as same_attempt
from dokimos.core._render import uncertain as uncertain
from dokimos.core._report_input import check_id, unique
from dokimos.core._report_input import decode_record as decode_record
from dokimos.core._report_input import field_names as field_names
from dokimos.core._resolutions import activity_batch as activity_batch
from dokimos.core.build import running_build
from dokimos.core.files import safe_file
from dokimos.core.grading import READ_ONLY as READ_ONLY
from dokimos.core.grading import (
    for_case,
    prevent_replay,
)
from dokimos.core.run_events import (
    Assessment,
    Batch,
    Began,
    Decision,
    Event,
    Fault,
    Input,
    Observation,
    Review,
    Rollout,
    Start,
)
from dokimos.core.sanitize import fence, mask

BATCH_PREFIX = "b."


def pending_recovery(events: list[Event], batch: Batch) -> Batch | None:
    for e in reversed(events):
        if isinstance(e, Observation) and (prior := e.began.binding).record == batch.record:
            if e.error in RECOVERABLE:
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
    if (prior := pending_recovery(events, event)) and same_attempt(prior, event):
        raise SettingsError("Start a new read-only Attempt with a fresh batch ID.")
    if any(isinstance(e, Assessment) and same_attempt(e, event) for e in events):
        raise SettingsError("batch.attempt is already assessed. Check the report. Never replay the action.")
    check_id(event.record, "batch.record")
    check_id(event.revision, "batch.revision")


def validate_start(events: list[Event], event: Start) -> None:
    if events:
        raise SettingsError("A run can have only one start. Read the existing report.")
    ids = unique([c.id for c in event.cases], "start.cases[].id")
    for case_id in ids:
        check_id(case_id, "start.cases[].id")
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


def repeated(events: list[Event], last: Fault) -> bool:
    cases = set()
    blocked = False
    for e in reversed(events):
        if isinstance(e, Fault) and not blocked:
            if (e.category, e.cause) != (last.category, last.cause):
                break
            cases.add(e.case)
            blocked = True
        if isinstance(e, Decision):
            if not blocked:
                break
            blocked = False
    return len(cases) >= 3


def check_stop(events: list[Event], event: Event) -> None:
    last = events[-1]
    if isinstance(event, Fault):
        active = next((e for e in reversed(events) if isinstance(e, Decision)), None)
        if not active or not same_attempt(active, event):
            raise SettingsError("Fault case and attempt must match the active decision.")
        check_id(event.cause, "fault.cause")
        if not event.basis.strip() or not event.basis.isprintable():
            raise SettingsError("Fault basis needs printable evidence.")
        if isinstance(last, Assessment):
            raise SettingsError("Record a fault before assessment. This attempt is assessed.")
        if isinstance(last, Fault) and last.category != "unknown":
            raise SettingsError("Fault already classified. Follow the stop rule.")
        return
    if isinstance(last, Fault) and (
        not isinstance(event, Decision)
        or last.category in ("unknown", "safety")
        or last.category != "independent"
        and repeated(events, last)
    ):
        raise SettingsError(
            "The last fault.category requires a stop. Follow the recovery guide. Do not replay."
        )
    if isinstance(event, Batch):
        validate_batch(events, event)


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
            event.check_save(events)
        if decision.rule in ("Suggestion", "Prerequisite") or pending_recovery(events, event.binding):
            raise ValueError


def validate_review(events: list[Event], event: Review | Rollout) -> None:
    if not events or not isinstance(events[0], Start) or isinstance(events[-1], Fault):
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
        check_stop(events, event)
        if isinstance(event, (Fault, Batch)):
            return
        if isinstance(event, Assessment):
            validate_assessment(events, event)
            return
        event.check_preparation()
        _intermittent.validate(events[0], events, event)
        attempts = (e.attempt for e in events if isinstance(e, Decision) and e.case == event.case)
        previous = max(attempts, default=0)
        if not event.note.strip() or not event.note.isprintable():
            raise SettingsError("Provide a nonblank, printable decision.note.")
        if event.attempt <= previous:
            raise SettingsError(
                "Use a positive decision.attempt greater than the previous one for this case."
            )


def check_deployment(events: list[Event], event: Batch | Began) -> None:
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
    if not settings_current(events, case, batch, active.live, dispatch=True):
        raise SettingsError("Recheck the shared setting and its version before dependent work.")
    if live := active.live:
        if not batch.bound(live) or active.revision and active.revision != batch.revision:
            raise SettingsError("Bind live Prerequisites to the current Snapshot and record.")
        check_history(events, batch, live)
        if live.prepare:
            batch.grants = authorize(batch, live)
    elif batch.row or batch.frame or batch.snapshot_id or case.protected and active.rule != "Prerequisite":
        raise SettingsError("This case needs live Prerequisites.")
    if batch.checks:
        _checks.validate(start, events, active, batch)
    _deployment.check(events, event, active, case, start)


def path(run: str, create: bool) -> Path:
    check_id(run, "run")
    work = Path(".dokimos")
    runs = work / "runs"
    for folder in (work, runs, runs / run):
        if create and folder != work:
            folder.mkdir(mode=0o700, exist_ok=folder == runs)
        info = folder.lstat()
        if info.st_uid != os.getuid() or info.st_mode != stat.S_IFDIR | 0o700:
            raise PermissionError
    return runs / run / "report.jsonl"


def encode(run: str, event: Event) -> bytes:
    data = msgspec.json.encode((run, event))
    text = data.decode()
    if len(data) > LIMIT:
        raise SettingsError(f"Shorten the report record to fit {LIMIT} bytes including the run ID.")
    if mask(text) != text:
        label = str(event.__struct_config__.tag)
        for field in msgspec.structs.fields(event):
            value = msgspec.json.encode(getattr(event, field.name)).decode()
            if mask(value) != value:
                label += "." + field.name
                break
        raise SettingsError(f"Remove sensitive text or control characters from {label}.")
    return data + b"\n"


def require_proof(fault: Fault) -> None:
    proof = fault.independent_evidence.strip()
    if fault.category in ("automation", "environment") and (
        not proof or not proof.isprintable() or proof.casefold() == fault.basis.strip().casefold()
    ):
        raise SettingsError("Provide separate fault.independent_evidence or use category unknown.")


def _open_journal(run: str, create: bool, write: bool) -> int:
    flags = os.O_RDWR | os.O_APPEND if write else os.O_RDONLY
    if create:
        flags |= os.O_CREAT | os.O_EXCL
    try:
        return os.open(path(run, create), flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    except FileExistsError:
        raise SettingsError(
            "This run ID is in use. Read its report. Use a fresh ID only for new work."
        ) from None
    except FileNotFoundError:
        raise SettingsError(
            "No journal found. Check the run ID and workspace before recording work."
        ) from None


@contextmanager
def journal(
    run: str, *, create: bool = False, write: bool = True, display_interruption: bool = True
) -> Iterator[tuple[list[Event], Callable[[Event], None]]]:
    """Saved text is masked when shown, so a mask that widens later does not lock an older journal."""
    fd = _open_journal(run, create, write)
    with os.fdopen(fd, "rb") as stream:
        fcntl.flock(fd, fcntl.LOCK_NB | (fcntl.LOCK_EX if write else fcntl.LOCK_SH))
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not safe_file(info, limit=MAX_RUN):
            raise PermissionError
        events: list[Event] = []
        while raw := stream.readline(LIMIT + 2):
            if not write and events and not raw.endswith(b"\n") and len(raw) <= LIMIT:
                if display_interruption:
                    print("# Interrupted record · BLOCKED · Never replay. Valid prefix only.")
                    print(render(events, interrupted=True))
                raise SettingsError("Interrupted report entry. Keep the original journal and never replay.")
            try:
                _, saved = msgspec.json.decode(raw, type=tuple[str, Event])
                if raw != msgspec.json.encode((run, saved)) + b"\n":
                    raise ValueError
                validate(events, saved)
            except ValueError:
                raise SettingsError(
                    f"Invalid saved entry #{len(events) + 1}. Keep the journal. Stop and never replay."
                ) from None
            events.append(saved)
        if not events and not create:
            raise SettingsError("Empty report journal. Verify the run ID. Never replay uncertain actions.")

        def append(event: Event) -> None:
            validate(events, event)
            if isinstance(event, Fault):
                require_proof(event)
            if isinstance(event, (Batch, Began)):
                check_deployment(events, event)
            if isinstance(event, Began):
                prevent_replay(events, event)
            if isinstance(event, Rollout):
                _deployment.stamp(events, event, time.time_ns() // 1_000_000)
            if isinstance(event, Review) and isinstance(events[0], Start):
                _resolutions.validate(run, events[0], events, event)
                if event.counts or event.reset_id:
                    _resolutions.validate_reset(event, events)
            if isinstance(event, Assessment):
                event.require_same_record = True
            data = encode(run, event)
            reserve = LIMIT + 1 if isinstance(event, Began) else 0
            if os.fstat(fd).st_size + len(data) + reserve > MAX_RUN:
                raise SettingsError("Run journal full. Stop and preserve existing evidence. Never replay.")
            if os.write(fd, data) != len(data):
                raise OSError
            os.fsync(fd)
            events.append(event)

        yield events, append


def batch_id(run: str) -> str:
    return f"{BATCH_PREFIX}{secrets.token_hex(6)}.{run}"


@contextmanager
def run_lock() -> Iterator[Path]:
    fd = os.open(".", os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield Path(".dokimos/runs")
    finally:
        os.close(fd)


def finish(run: str) -> int:
    with journal(run) as (events, _), run_lock() as folder:
        marker = folder / (".active-" + run)
        if not marker.is_file():
            raise SettingsError("No active run with that ID.")
        marker.unlink()
    print("Run finished. Journal and replay restrictions preserved.")
    return 0


def _save(run: str, event: Input, append: Callable[[Event], None]) -> None:
    if not isinstance(event, (Start, Decision, Batch)):
        append(event)
        return
    with run_lock() as folder:
        marker = folder / (".active-" + run)
        try:
            with marker.open("xb") as stream:
                os.fchmod(stream.fileno(), 0o600)
        except FileExistsError:
            if marker.is_symlink() or not marker.is_file():
                raise PermissionError from None
        append(event)


def report(
    run: str,
    record: str | None,
    review: Callable[[list[Event], Input], None],
    verify: Callable[[Plan], dict[str, bool]],
) -> int:
    event = decode_record(record) if record is not None else None
    if isinstance(event, Plan):
        check_id(run, "run")
        unique([c.id for c in event.cases], "plan.cases[].id")
        print(fence(event.select(time.time_ns() // 1_000_000, verify(event)), LIMIT, LIMIT))
        return 0
    if isinstance(event, Assessment) and event.confirmation:
        if event.confirmation.build:
            raise SettingsError("Omit assessment.confirmation.build. Dokimos records the running build.")
        event.confirmation.build = running_build()
    if isinstance(event, Batch):
        for field in ("batch", "build", "environment", "components", "grants"):
            if getattr(event, field):
                raise SettingsError(f"Omit batch.{field}. Dokimos supplies this field.")
        event.batch, event.build = batch_id(run), running_build()
    if isinstance(event, Start):
        event.scoped = True
        event.started_ms = time.time_ns() // 1_000_000
        validate([], event)
        encode(run, event)
    with journal(run, create=isinstance(event, Start), write=event is not None) as (events, append):
        if event is None:
            print(render(events))
        else:
            review(events, event)
            _save(run, event, append)
            if isinstance(event, Batch):
                print(event.batch)
    return 0
