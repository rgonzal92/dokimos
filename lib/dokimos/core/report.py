import fcntl
import json
import os
import secrets
import stat
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import msgspec

from dokimos.core import SettingsError, _deployment, _intermittent, _resolutions
from dokimos.core._plan import Plan as Plan
from dokimos.core._preparation import authorize as authorize
from dokimos.core._preparation import check_history, cleanup, settings_current
from dokimos.core.build import running_build
from dokimos.core.files import safe_file
from dokimos.core.grading import (
    INCOMPLETE,
    current_revision,
    for_case,
    image_bytes,
    needs_review,
    outcome,
    prevent_replay,
)
from dokimos.core.grading import READ_ONLY as READ_ONLY
from dokimos.core.run_events import (
    ID,
    Assessment,
    Batch,
    Began,
    Case,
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

LIMIT = 65536
MAX_RUN = 4 * 1024 * 1024
BATCH_PREFIX = "b."
RECOVERABLE = {"preflight", "wait_timeout", "cropped", "partial_check_failed"}


def unique(items: list[str]) -> set[str]:
    if len(set(items)) != len(items) or any(not s.strip() or not s.isprintable() for s in items):
        raise ValueError
    return set(items)


def uncertain(events: list[Event]) -> list[Began]:
    safe = {None, *RECOVERABLE}
    completed = {
        e.began.binding.batch
        for e in events
        if isinstance(e, Observation)
        and (
            e.error in safe
            or e.error == "check_failed"
            and e.completed + 1 == len(e.began.ops)
            or e.error in ("prerequisite", "safety")
            and not set(e.began.ops[: e.completed]) - {"check"}
        )
    }
    return [e for e in events if isinstance(e, Began) and e.binding.batch not in completed]


def same_attempt(a: Batch | Decision | Assessment, b: Batch | Fault | Assessment) -> bool:
    return a.case == b.case and a.attempt == b.attempt


def pending_recovery(events: list[Event], batch: Batch) -> Batch | None:
    for e in reversed(events):
        if isinstance(e, Observation) and (prior := e.began.binding).record == batch.record:
            if e.error in RECOVERABLE:
                return prior
            if not e.error and not same_attempt(prior, batch):
                break
    return None


def validate_batch(events: list[Event], event: Batch) -> None:
    active = next((e for e in reversed(events) if isinstance(e, (Decision, Rollout))), None)
    if not isinstance(active, Decision) or not same_attempt(active, event):
        raise ValueError
    if active.intermittent and events[-1] != active:
        raise ValueError
    if active.rule in ("Gap", "Stale Case") or not active.verified and active.rule != "Prerequisite":
        raise ValueError
    if not (active.authorized and active.source.strip() and active.expected.strip()):
        raise ValueError
    if active.rule == "Suggestion" and not (
        active.revision == event.revision and active.conditions.strip() and active.checkpoint.strip()
    ):
        raise SettingsError("Suggestion needs a matching revision, conditions and checkpoint.")
    if any(e.binding.record == event.record for e in uncertain(events)):
        raise SettingsError("Record locked by an uncertain action. Never replay.")
    if (prior := pending_recovery(events, event)) and same_attempt(prior, event):
        raise SettingsError("Start a new read-only Attempt with a fresh batch ID.")
    if any(isinstance(e, Assessment) and same_attempt(e, event) for e in events):
        raise ValueError
    if not ID.fullmatch(event.record) or not ID.fullmatch(event.revision):
        raise ValueError


def validate_start(events: list[Event], event: Start) -> None:
    ids = unique([c.id for c in event.cases])
    selected = unique(event.selected)
    if events or not selected or not selected <= ids or any(not ID.fullmatch(i) for i in ids):
        raise ValueError
    if event.ticket and not event.ticket.isprintable():
        raise ValueError
    if event.command == "test" and (not event.ticket.strip() or selected != ids):
        raise ValueError
    _resolutions.check_scope(event)
    criteria, pages = unique(event.criteria), unique(event.pages)
    for c in event.cases:
        unique(c.prerequisites)
        if not unique(c.criteria) <= criteria or not unique(c.pages) <= pages:
            raise ValueError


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
            raise ValueError
        if not ID.fullmatch(event.cause) or not event.basis.strip() or not event.basis.isprintable():
            raise ValueError
        if isinstance(last, Assessment) or isinstance(last, Fault) and last.category != "unknown":
            raise ValueError
        return
    if isinstance(last, Fault) and (
        not isinstance(event, Decision)
        or last.category in ("unknown", "safety")
        or last.category != "independent"
        and repeated(events, last)
    ):
        raise ValueError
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
        raise ValueError
    if isinstance(event, Rollout):
        if not set(event.checked) <= set(events[0].selected):
            raise ValueError
    elif event.resolved:
        known = events[0].questions + events[0].gaps + gaps(events[0], events)
        if not event.evidence.strip() or not unique(event.resolved) <= set(known):
            raise ValueError


def validate(events: list[Event], event: Event) -> None:
    if isinstance(event, (Began, Observation)):
        validate_browser(events, event)
    elif isinstance(event, (Review, Rollout)):
        validate_review(events, event)
    elif isinstance(event, Start):
        validate_start(events, event)
    else:
        if not events or not isinstance(events[0], Start) or event.case not in events[0].selected:
            raise ValueError
        check_stop(events, event)
        if isinstance(event, (Fault, Batch)):
            return
        if isinstance(event, Assessment):
            prior = for_case(events, event.case)
            binding = prior[-1].began.binding if prior and isinstance(prior[-1], Observation) else None
            if (
                not binding
                or binding.grants
                or binding.batch != event.batch
                or not same_attempt(binding, event)
            ):
                raise ValueError
            return
        event.check_preparation()
        _intermittent.validate(events[0], events, event)
        attempts = (e.attempt for e in events if isinstance(e, Decision) and e.case == event.case)
        previous = max(attempts, default=0)
        if not event.note.strip() or not event.note.isprintable() or event.attempt <= previous:
            raise ValueError


def check_deployment(events: list[Event], event: Batch | Began) -> None:
    start = events[0]
    if not isinstance(start, Start):
        raise ValueError
    batch = event.binding if isinstance(event, Began) else event
    _resolutions.reassess(start, events, batch)
    active = next(e for e in reversed(events) if isinstance(e, Decision))
    case = next(c for c in start.cases if c.id == batch.case)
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
    if active.rule == "Prerequisite":
        return
    rollout = next((e for e in reversed(events) if isinstance(e, Rollout)), None)
    if rollout or active.deployment or active.conditions and active.checkpoint:
        _deployment.bind(event, case, rollout)
    if not _deployment.permits(start, case, active, batch, time.time_ns() // 1_000_000, rollout):
        raise SettingsError(
            "Check current Deployment Evidence and conditions. VERIFY FIX needs a linked correction."
        )


def path(run: str, create: bool) -> Path:
    if not ID.fullmatch(run):
        raise ValueError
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
    if len(data) > LIMIT or mask(text) != text:
        raise ValueError
    return data + b"\n"


@contextmanager
def journal(
    run: str, *, create: bool = False, write: bool = True, display_interruption: bool = True
) -> Iterator[tuple[list[Event], Callable[[Event], None]]]:
    flags = os.O_RDWR | os.O_APPEND if write else os.O_RDONLY
    if create:
        flags |= os.O_CREAT | os.O_EXCL
    fd = os.open(path(run, create), flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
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
                raise ValueError
            _, saved = msgspec.json.decode(raw, type=tuple[str, Event])
            if raw != encode(run, saved):
                raise ValueError
            validate(events, saved)
            events.append(saved)
        if not events and not create:
            raise ValueError

        def append(event: Event) -> None:
            validate(events, event)
            if isinstance(event, (Batch, Began)):
                check_deployment(events, event)
            if isinstance(event, Began):
                prevent_replay(events, event)
            if isinstance(event, Rollout):
                _deployment.stamp(events, event, time.time_ns() // 1_000_000)
            if isinstance(event, Review) and isinstance(events[0], Start):
                _resolutions.validate(run, events[0], events, event)
                if event.counts or event.reset_id:
                    event.validate_reset(events)
            if isinstance(event, Assessment):
                event.require_same_record = True
            data = encode(run, event)
            reserve = LIMIT + 1 if isinstance(event, Began) else 0
            if os.fstat(fd).st_size + len(data) + reserve > MAX_RUN:
                raise ValueError
            if os.write(fd, data) != len(data):
                raise OSError
            os.fsync(fd)
            events.append(event)

        yield events, append


def gaps(start: Start, events: list[Event]) -> list[str]:
    pending: dict[str, None] = {}
    explained = {(e.case, e.attempt) for e in events if isinstance(e, Assessment) and e.explanation.strip()}
    for entry, e in enumerate(events, 1):
        if isinstance(e, Review):
            for item in () if e.item else e.resolved:
                pending.pop(item, None)
            if any(e.counts.values()) and not e.evidence.strip():
                pending[f"Unexplained reset activity at entry {entry}"] = None
        elif isinstance(e, Observation):
            b = e.began.binding
            for kind in sorted(e.activity()):
                if needs_review(kind) or kind in INCOMPLETE or (b.case, b.attempt) not in explained:
                    pending[f"{kind} in {b.batch}"] = None
    opening = _resolutions.items(start)
    state = _resolutions.states(opening, events)
    return [text for key, text in opening.items() if state[key] <= 0] + list(pending)


def summary(start: Start, results: dict[str, str], uncovered: list[str], pending: list[str]) -> str:
    values = list(results.values())
    status = "FAIL" if "FAIL" in values else "BLOCKED" if "BLOCKED" in values else "PASS"
    if status == "PASS" and (pending or start.command == "test" and (uncovered or not start.criteria)):
        status = "BLOCKED"
    if start.command == "bug-hunt":
        return (
            "Hunt Result "
            + {
                "FAIL": "Confirmed defects found",
                "BLOCKED": "Exploration blocked",
                "PASS": "No confirmed defects found",
            }[status]
        )
    if start.command == "run":
        return f"Execution Scope {status} · Ticket Not reassessed"
    return f"Ticket verdict {status}"


def scope_text(
    start: Start, pending: list[str], scope: dict[str, dict[str, list[str]]], actions: list[str]
) -> str:
    data = {
        "Exclusions": start.exclusions,
        "Questions and Gaps": pending,
        "Next actions": actions,
        **scope,
    }
    return fence(msgspec.json.encode({k: v for k, v in data.items() if v}).decode(), LIMIT, MAX_RUN)


def render(events: list[Event], interrupted: bool = False) -> str:
    start = events[0]
    if not isinstance(start, Start):
        raise ValueError
    findings: dict[str, list[str]] = {}
    history: list[str] = []
    revision = current_revision(start, events)
    results = {
        c.id: "BLOCKED" if interrupted else outcome(start, c, events, findings, revision, history)
        for c in start.cases
        if c.id in start.selected
    }
    scope = start.scope()
    covered = {key for key, status in results.items() if status in ("PASS", "FAIL")}
    uncovered = [
        item + " uncovered"
        for group in scope.values()
        for item, ids in group.items()
        if covered.isdisjoint(ids)
    ]
    pending = gaps(start, events)
    lines = [
        f"# /dokimos:{start.command}",
        fence(start.ticket) if start.ticket else "",
        summary(start, results, uncovered, pending),
        *(f"Entry {i}\n{display(e)}" for i, e in enumerate(events, 1) if isinstance(e, (Review, Rollout))),
        " · ".join(f"{s} {list(results.values()).count(s)}" for s in ("PASS", "FAIL", "BLOCKED")),
        *history,
        *cleanup(events),
        *(f"Finding {key} · {', '.join(cases)}" for key, cases in findings.items()),
        *(
            fence(f"Exclusion {e.case} {e.finding} · {e.exclusion}", LIMIT, LIMIT)
            for e in events
            if isinstance(e, Assessment) and e.relevance == "unrelated"
        ),
        scope_text(start, pending + uncovered, scope, _resolutions.next_steps(start, events, uncovered)),
    ]
    for case in start.cases:
        lines.extend(case_evidence(case, results.get(case.id, "Not rerun"), events))
    return "\n\n".join(lines)


def display(e: Event | Case) -> str:
    return fence(msgspec.json.encode(e).decode(), LIMIT, LIMIT)


def case_evidence(case: Case, status: str, events: list[Event]) -> list[str]:
    related = for_case(events, case.id)
    checked = [o for o in related if isinstance(o, Observation)]
    images = [image_bytes(o.screenshot) for o in checked if o.screenshot]
    images.extend(image_bytes(o.last_clean[1]) for o in checked if o.last_clean)
    cost = f"{sum(o.duration_ms for o in checked)} ms · {len(images)} captures · {sum(images)} bytes"
    lines = [f"## {case.id} {status} {case.intent}", f"Case Evidence · {cost}", display(case)]
    lines.extend(display(e) for e in related if not isinstance(e, Batch))
    lines.extend(
        f"Uncertain action on {x.binding.record}. Never replay."
        for x in uncertain(events)
        if x.binding.case == case.id
    )
    return lines


def fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    unique([key for key, _ in pairs])
    return dict(pairs)


def _decode_record(record: str) -> Input | Plan:
    if len(record.encode()) > LIMIT:
        raise ValueError
    event: Input | Plan = msgspec.convert(json.loads(record, object_pairs_hook=fields), type=Input | Plan)
    if isinstance(event, Decision) and event.offset:
        raise ValueError
    return event


def batch_id(run: str) -> str:
    return f"{BATCH_PREFIX}{secrets.token_hex(6)}.{run}"


def report(
    run: str,
    record: str | None,
    review: Callable[[list[Event], Input], None],
    verify: Callable[[Plan], dict[str, bool]],
) -> int:
    event = _decode_record(record) if record is not None else None
    if isinstance(event, Plan):
        if not ID.fullmatch(run):
            raise ValueError
        unique([c.id for c in event.cases])
        print(fence(event.select(time.time_ns() // 1_000_000, verify(event)), LIMIT, LIMIT))
        return 0
    if isinstance(event, Assessment) and event.confirmation:
        if event.confirmation.build:
            raise ValueError
        event.confirmation.build = running_build()
    if isinstance(event, Batch):
        if event.batch or event.build or event.environment or event.components or event.grants:
            raise ValueError
        event.batch, event.build = batch_id(run), running_build()
    if isinstance(event, Start):
        event.started_ms = time.time_ns() // 1_000_000
        validate([], event)
        encode(run, event)
    with journal(run, create=isinstance(event, Start), write=event is not None) as (events, append):
        if event is None:
            print(render(events))
        else:
            review(events, event)
            append(event)
            if isinstance(event, Batch):
                print(event.batch)
    return 0
