import fcntl
import json
import os
import re
import secrets
import stat
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from itertools import groupby
from pathlib import Path

import msgspec

from dokimos.core import SettingsError
from dokimos.core.build import running_build
from dokimos.core.files import safe_file
from dokimos.core.run_events import (
    Assessment,
    Batch,
    Began,
    Case,
    Confirmation,
    Decision,
    Event,
    Fault,
    Input,
    Observation,
    Review,
    Start,
)
from dokimos.core.sanitize import fence, mask

LIMIT = 65536
MAX_RUN = 4 * 1024 * 1024
BATCH_PREFIX = "b."
READ_ONLY = {"goto", "wait", "check", "scroll", "field_state"}
RECOVERABLE = {"preflight", "wait_timeout", "cropped"}
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")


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
        and (e.error in safe or e.error == "check_failed" and e.completed + 1 == len(e.began.ops))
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
    active = next((e for e in reversed(events) if isinstance(e, Decision)), None)
    if not active or not same_attempt(active, event):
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


def for_case(events: list[Event], case: str) -> list[Event]:
    return [
        e
        for e in events
        if not isinstance(e, (Start, Began, Review))
        and (e.began.binding.case if isinstance(e, Observation) else e.case) == case
    ]


def validate_browser(events: list[Event], event: Began | Observation) -> None:
    if not events or events[-1] != (event.binding if isinstance(event, Began) else event.began):
        raise ValueError
    if isinstance(event, Began) and set(event.ops) - READ_ONLY:
        decision = next(e for e in reversed(events) if isinstance(e, Decision))
        if decision.rule in ("Suggestion", "Prerequisite") or pending_recovery(events, event.binding):
            raise ValueError


def validate_review(events: list[Event], event: Review) -> None:
    if not events or not isinstance(events[0], Start) or isinstance(events[-1], Fault):
        raise ValueError
    if event.resolved:
        known = events[0].questions + events[0].gaps + gaps(events[0], events)
        if not event.evidence.strip() or not unique(event.resolved) <= set(known):
            raise ValueError


def validate(events: list[Event], event: Event) -> None:
    if isinstance(event, (Began, Observation)):
        validate_browser(events, event)
    elif isinstance(event, Review):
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
            if not binding or binding.batch != event.batch or not same_attempt(binding, event):
                raise ValueError
            return
        attempts = (e.attempt for e in events if isinstance(e, Decision) and e.case == event.case)
        previous = max(attempts, default=0)
        if not event.note.strip() or not event.note.isprintable() or event.attempt <= previous:
            raise ValueError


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
    run: str, *, create: bool = False, write: bool = True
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
            if isinstance(event, Review) and (event.counts or event.reset_id):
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


def activity(o: Observation) -> set[str]:
    counts = o.counts or {}
    kinds = {k for k, n in counts.items() if n and k != "graphql_checked"}
    if "graphql_incomplete" in kinds:
        kinds = {k for k in kinds if k == "incomplete_requests" or not k.startswith("incomplete_")}
    if o.began.binding.graphql_required and not counts.get("graphql_checked"):
        kinds.add("graphql_incomplete")
    return kinds


def needs_review(kind: str) -> bool:
    return kind in ("console", "page") or kind.startswith("unassigned_")


def complete(o: Observation, a: Assessment) -> bool:
    counts = o.counts or {}
    required = {"console", "page", "http", "graphql_checked", "graphql_errors", "graphql_incomplete"}
    if o.began.binding.revision.lower() in ("unknown", "pending", "unverified"):
        return False
    kinds = activity(o)
    if not required <= counts.keys() or o.duration_ms < 0 or "graphql_incomplete" in kinds:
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


def grade(case: Case, d: Decision, proof: list[Observation], a: Assessment) -> str:
    if d.rule == "Prerequisite" or (case.intent == "UNCONFIRMED" and not d.confirmed_intent):
        return "BLOCKED"
    if not proof or not a.actual.strip() or not a.decisive or a.conclusion == "uncertain":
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
    if not last.screenshot or not all(complete(o, a) for o in proof):
        return "BLOCKED"
    for ops, repeats in groupby(proof, key=lambda o: o.began.ops):
        checks = list(repeats)
        if ops == ["check"] and len(checks) > 1 and not (checks[0].screenshot and checks[-1].screenshot):
            return "BLOCKED"
    if any(
        ((case.transition or a.require_same_record) and o.began.binding.record != last.began.binding.record)
        or o.began.binding.revision != last.began.binding.revision
        or o.began.binding.build != last.began.binding.build
        or (o.screenshot and not image_bytes(o.screenshot))
        for o in proof
    ):
        return "BLOCKED"
    if a.relevance == "unknown" or (a.relevance == "unrelated" and a.conclusion == "contradiction"):
        return "BLOCKED"
    return "FAIL" if a.conclusion == "contradiction" else "PASS"


def outcome(case: Case, events: list[Event], findings: dict[str, list[str]], revision: str) -> str:
    failures: dict[str, str] = {}
    verdict = "BLOCKED"
    decision = None
    proof: list[Observation] = []
    issued = 0
    for e in for_case(events, case.id):
        if isinstance(e, Decision):
            decision, proof, issued = e, [], 0
            verdict = "BLOCKED"
        elif isinstance(e, Batch):
            issued += 1
        elif isinstance(e, Observation):
            proof.append(e)
        elif isinstance(e, Assessment) and decision and len(proof) == issued:
            verdict = grade(case, decision, proof, e)
            observed = proof[-1].began.binding.revision
            if verdict == "FAIL":
                failures.setdefault(observed, e.finding or f"for {case.id}")
            if observed != revision or (failures and not decision.deployment_fix.strip()):
                verdict = "BLOCKED"
    if revision in failures:
        findings.setdefault(failures[revision], []).append(case.id)
        return "FAIL"
    return verdict


def gaps(start: Start, events: list[Event]) -> list[str]:
    pending = dict.fromkeys(start.gaps + start.questions)
    explained = {(e.case, e.attempt) for e in events if isinstance(e, Assessment) and e.explanation.strip()}
    for entry, e in enumerate(events, 1):
        if isinstance(e, Review):
            for item in e.resolved:
                pending.pop(item, None)
            if any(e.counts.values()) and not e.evidence.strip():
                pending[f"Unexplained reset activity at entry {entry}"] = None
        elif isinstance(e, Observation):
            b = e.began.binding
            for kind in sorted(activity(e)):
                if needs_review(kind) or kind == "graphql_incomplete" or (b.case, b.attempt) not in explained:
                    pending[f"{kind} in {b.batch}"] = None
    return list(pending)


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


def scope_text(start: Start, pending: list[str]) -> str:
    data = {
        "Exclusions": start.exclusions,
        "Questions and Gaps": pending,
        "Next actions": start.actions,
        "Criteria": start.criteria,
        "Pages": start.pages,
    }
    return fence(msgspec.json.encode({k: v for k, v in data.items() if v}).decode(), LIMIT, MAX_RUN)


def render(events: list[Event], interrupted: bool = False) -> str:
    start = events[0]
    if not isinstance(start, Start):
        raise ValueError
    findings: dict[str, list[str]] = {}
    revision = next((e.binding.revision for e in reversed(events) if isinstance(e, Began)), "")
    results = {
        c.id: "BLOCKED" if interrupted else outcome(c, events, findings, revision)
        for c in start.cases
        if c.id in start.selected
    }
    covered = [c for c in start.cases if results.get(c.id) in ("PASS", "FAIL")]
    uncovered = [r + " uncovered" for r in start.criteria if not any(r in c.criteria for c in covered)]
    uncovered.extend(r + " uncovered" for r in start.pages if not any(r in c.pages for c in covered))
    totals = " · ".join(
        f"{status} {list(results.values()).count(status)}" for status in ("PASS", "FAIL", "BLOCKED")
    )
    pending = gaps(start, events)
    lines = [
        f"# /dokimos:{start.command}",
        fence(start.ticket) if start.ticket else "",
        summary(start, results, uncovered, pending),
        *(display(e) for e in events if isinstance(e, Review)),
        totals,
        *(f"Finding {key} · {', '.join(cases)}" for key, cases in findings.items()),
        *(
            fence(f"Exclusion {e.case} {e.finding} · {e.exclusion}", LIMIT, LIMIT)
            for e in events
            if isinstance(e, Assessment) and e.relevance == "unrelated"
        ),
        scope_text(start, pending + uncovered),
    ]
    for case in start.cases:
        status = results.get(case.id, "Not rerun")
        lines.extend(case_evidence(case, status, events))
    return "\n\n".join(lines)


def display(e: Event | Case) -> str:
    return fence(msgspec.json.encode(e).decode(), LIMIT, LIMIT)


def case_evidence(case: Case, status: str, events: list[Event]) -> list[str]:
    related = for_case(events, case.id)
    checked = [o for o in related if isinstance(o, Observation)]
    images = [image_bytes(o.screenshot) for o in checked if o.screenshot]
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


def report(run: str, record: str | None) -> int:
    event = None
    if record is not None:
        if len(record.encode()) > LIMIT:
            raise ValueError
        event = msgspec.convert(json.loads(record, object_pairs_hook=fields), type=Input)
    if isinstance(event, Assessment) and event.confirmation:
        if event.confirmation.build:
            raise ValueError
        event.confirmation.build = running_build()
    if isinstance(event, Batch):
        if event.batch or event.build:
            raise ValueError
        event.batch, event.build = f"{BATCH_PREFIX}{secrets.token_hex(6)}.{run}", running_build()
    if isinstance(event, Start):
        validate([], event)
        encode(run, event)
    with journal(run, create=isinstance(event, Start), write=event is not None) as (events, append):
        if event is None:
            print(render(events))
        else:
            append(event)
            if isinstance(event, Batch):
                print(event.batch)
    return 0
