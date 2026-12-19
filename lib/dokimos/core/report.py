import fcntl
import json
import os
import re
import secrets
import stat
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

import msgspec

from dokimos.core.build import running_build
from dokimos.core.files import safe_file
from dokimos.core.sanitize import mask


class Case(msgspec.Struct, forbid_unknown_fields=True):
    id: str
    intent: Literal["REPRODUCE", "VERIFY FIX", "CHECK BEHAVIOR", "UNCONFIRMED"]
    criteria: list[str]
    pages: list[str]
    prerequisites: list[str]


class Start(msgspec.Struct, tag="start", tag_field="kind", forbid_unknown_fields=True):
    command: Literal["run", "test", "bug-hunt"]
    ticket: str
    criteria: list[str]
    pages: list[str]
    cases: list[Case]
    selected: list[str]
    gaps: list[str] = []
    questions: list[str] = []
    exclusions: list[str] = []
    actions: list[str] = []


class Decision(msgspec.Struct, tag="decision", tag_field="kind", forbid_unknown_fields=True):
    case: str
    attempt: int
    note: str
    expected: str = ""
    source: str = ""
    authorized: bool = False
    verified: bool = False
    rule: Literal["Current", "Stale Case", "Gap", "Suggestion"] = "Gap"
    revision: str = ""
    checkpoint: str = ""
    conditions: str = ""


class Confirmation(msgspec.Struct, forbid_unknown_fields=True):
    revision: str
    checkpoint: str
    conditions: str
    expected: str
    build: str = ""


class Assessment(msgspec.Struct, tag="assessment", tag_field="kind", forbid_unknown_fields=True):
    case: str
    attempt: int
    batch: str
    actual: str
    conclusion: Literal["match", "contradiction", "uncertain"]
    decisive: bool
    explanation: str = ""
    confirmation: Confirmation | None = None
    finding: str = ""
    match_basis: str = ""
    relevance: Literal["in_scope", "unrelated", "unknown"] = "in_scope"
    exclusion: str = ""
    cause: str = ""
    independent_evidence: str = ""

    def __post_init__(self) -> None:
        if self.finding and (not re.fullmatch("[0-9a-f]{16}", self.finding) or not self.match_basis.strip()):
            raise ValueError
        if self.cause and not self.independent_evidence.strip():
            raise ValueError
        if self.relevance == "unrelated" and not self.exclusion.strip():
            raise ValueError


class Batch(msgspec.Struct, tag="batch", tag_field="kind", forbid_unknown_fields=True):
    case: str
    attempt: int
    revision: str
    record: str
    batch: str = ""
    build: str = ""


class Began(msgspec.Struct, tag="began", tag_field="kind", forbid_unknown_fields=True):
    binding: Batch
    at: int
    ops: list[str]


class Observation(msgspec.Struct, tag="observation", tag_field="kind", forbid_unknown_fields=True):
    began: Began
    duration_ms: int
    completed: int
    route: str | None
    counts: dict[str, int] | None
    screenshot: str | None
    error: str | None


class Fault(msgspec.Struct, tag="fault", tag_field="kind", forbid_unknown_fields=True):
    case: str
    attempt: int
    category: Literal["automation", "environment", "unknown", "safety", "independent"]
    cause: str
    basis: str


Input = Start | Decision | Batch | Assessment | Fault
Event = Input | Began | Observation
LIMIT = 65536


def unique(items: list[str]) -> set[str]:
    if len(set(items)) != len(items) or any(not s.strip() or not s.isprintable() for s in items):
        raise ValueError
    return set(items)


def uncertain(events: list[Event]) -> list[Began]:
    completed = {
        e.began.binding.batch
        for e in events
        if isinstance(e, Observation) and e.error in (None, "check_failed")
    }
    return [e for e in events if isinstance(e, Began) and e.binding.batch not in completed]


def validate_batch(events: list[Event], event: Batch) -> None:
    active = next((e for e in reversed(events) if isinstance(e, Decision)), None)
    if not active or (active.case, active.attempt) != (event.case, event.attempt):
        raise ValueError
    if active.rule in ("Gap", "Stale Case"):
        raise ValueError
    if not (active.authorized and active.verified and active.source.strip() and active.expected.strip()):
        raise ValueError
    if active.rule == "Suggestion" and not (
        active.revision == event.revision and active.conditions.strip() and active.checkpoint.strip()
    ):
        raise ValueError
    if any(isinstance(e, Assessment) and (e.case, e.attempt) == (event.case, event.attempt) for e in events):
        raise ValueError
    if any(e.binding.record == event.record for e in uncertain(events)):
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
        if not active or (event.case, event.attempt) != (active.case, active.attempt):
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
        if not isinstance(e, (Start, Began))
        and (e.began.binding.case if isinstance(e, Observation) else e.case) == case
    ]


def validate_browser(events: list[Event], event: Began | Observation) -> None:
    if not events or events[-1] != (event.binding if isinstance(event, Began) else event.began):
        raise ValueError
    if isinstance(event, Began):
        decision = next(e for e in reversed(events) if isinstance(e, Decision))
        if decision.rule == "Suggestion" and set(event.ops) - {
            "goto",
            "wait",
            "check",
            "scroll",
            "field_state",
        }:
            raise ValueError


def validate(events: list[Event], event: Event) -> None:
    if isinstance(event, (Began, Observation)):
        validate_browser(events, event)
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
            last = prior[-1] if prior else None
            if not isinstance(last, Observation) or last.began.binding.batch != event.batch:
                raise ValueError
            b = last.began.binding
            if (b.case, b.attempt) != (event.case, event.attempt):
                raise ValueError
            return
        if (
            not event.note.strip()
            or not event.note.isprintable()
            or event.attempt < 1
            or any(
                isinstance(e, Decision) and e.case == event.case and e.attempt >= event.attempt
                for e in events
            )
        ):
            raise ValueError


ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")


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
        if not stat.S_ISREG(info.st_mode) or not safe_file(info):
            raise PermissionError
        events: list[Event] = []
        while raw := stream.readline(LIMIT + 2):
            _, saved = msgspec.json.decode(raw, type=tuple[str, Event])
            if raw != encode(run, saved):
                raise ValueError
            validate(events, saved)
            events.append(saved)
        if not events and not create:
            raise ValueError

        def append(event: Event) -> None:
            validate(events, event)
            data = encode(run, event)
            if os.write(fd, data) != len(data):
                raise OSError
            os.fsync(fd)
            events.append(event)

        yield events, append


def complete(o: Observation, a: Assessment) -> bool:
    counts = o.counts or {}
    required = {"console", "page", "http", "graphql_checked", "graphql_errors", "graphql_incomplete"}
    if counts.get("graphql_incomplete") or o.began.binding.revision.lower() in (
        "unknown",
        "pending",
        "unverified",
    ):
        return False
    if not required <= counts.keys() or o.duration_ms < 0:
        return False
    if any(v and k != "graphql_checked" for k, v in counts.items()) and not a.explanation.strip():
        return False
    if o.error == "check_failed" and a.conclusion == "contradiction":
        return o.completed == len(o.began.ops) - 1 and o.began.ops[-1] == "check"
    return not o.error and o.completed == len(o.began.ops)


def grade(case: Case, d: Decision, proof: list[Observation], a: Assessment) -> str:
    if case.intent == "UNCONFIRMED":
        return "BLOCKED"
    if not proof or not a.actual.strip() or not a.decisive or a.conclusion == "uncertain":
        return "BLOCKED"
    last = proof[-1]
    if d.rule == "Suggestion" and a.confirmation != Confirmation(
        last.began.binding.revision, d.checkpoint, d.conditions, d.expected, last.began.binding.build
    ):
        return "BLOCKED"
    if not last.screenshot or not all(complete(o, a) for o in proof):
        return "BLOCKED"
    if any(
        o.began.binding.revision != last.began.binding.revision
        or o.began.binding.build != last.began.binding.build
        for o in proof
    ):
        return "BLOCKED"
    try:
        image = Path(last.screenshot).lstat()
    except OSError:
        return "BLOCKED"
    if not safe_file(image) or not stat.S_ISREG(image.st_mode) or not image.st_size:
        return "BLOCKED"
    if a.relevance == "unknown" or (a.relevance == "unrelated" and a.conclusion == "contradiction"):
        return "BLOCKED"
    return "FAIL" if a.conclusion == "contradiction" else "PASS"


def outcome(case: Case, events: list[Event], findings: dict[str, list[str]]) -> str:
    events = for_case(events, case.id)
    verdict = "BLOCKED"
    for i, d in enumerate(events):
        if not isinstance(d, Decision) or d.case != case.id:
            continue
        proof = []
        issued = 0
        verdict = "BLOCKED"
        for e in events[i + 1 :]:
            if isinstance(e, Decision):
                break
            issued += isinstance(e, Batch)
            if isinstance(e, Observation):
                proof.append(e)
            if isinstance(e, Assessment) and len(proof) == issued:
                verdict = grade(case, d, proof, e)
                if verdict == "FAIL":
                    findings.setdefault(e.finding or f"for {case.id}", []).append(case.id)
                    return verdict
    return verdict


def summary(start: Start, results: dict[str, str], uncovered: list[str]) -> str:
    values = list(results.values())
    status = "FAIL" if "FAIL" in values else "BLOCKED" if "BLOCKED" in values else "PASS"
    if status == "PASS" and (
        start.gaps or start.questions or start.command == "test" and (uncovered or not start.criteria)
    ):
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


def render(events: list[Event]) -> str:
    start = events[0]
    if not isinstance(start, Start):
        raise ValueError
    findings: dict[str, list[str]] = {}
    results = {c.id: outcome(c, events, findings) for c in start.cases if c.id in start.selected}
    covered = {
        ref for c in start.cases if results.get(c.id) in ("PASS", "FAIL") for ref in c.criteria + c.pages
    }
    uncovered = [ref + " uncovered" for ref in start.criteria + start.pages if ref not in covered]
    totals = " · ".join(
        f"{status} {list(results.values()).count(status)}" for status in ("PASS", "FAIL", "BLOCKED")
    )
    lines = [
        f"# /dokimos:{start.command} {start.ticket}",
        summary(start, results, uncovered),
        totals,
        *(f"Finding {key} · {', '.join(cases)}" for key, cases in findings.items()),
        *(
            f"Exclusion {e.case} {e.finding} · {e.exclusion}"
            for e in events
            if isinstance(e, Assessment) and e.relevance == "unrelated"
        ),
        f"Exclusions {start.exclusions} · Gaps {start.gaps + uncovered}",
        f"Questions {start.questions} · Next actions {start.actions}",
        f"Criteria {start.criteria} Pages {start.pages}",
    ]
    for case in start.cases:
        status = results.get(case.id, "Not rerun")
        lines.extend(case_evidence(case, status, events))
    return "\n\n".join(lines)


def case_evidence(case: Case, status: str, events: list[Event]) -> list[str]:
    lines = []
    observations = [e for e in events if isinstance(e, Observation) and e.began.binding.case == case.id]
    lines.append(f"## {case.id} {status} {case.intent} {case.criteria} {case.pages} {case.prerequisites}")
    lines.append(f"Case Evidence · {sum(o.duration_ms for o in observations)} ms")
    for e in events:
        if (
            isinstance(e, (Decision, Assessment, Fault))
            and e.case == case.id
            or isinstance(e, Observation)
            and e in observations
        ):
            lines.append(msgspec.json.encode(e).decode())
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
        event.batch, event.build = f"b.{secrets.token_hex(6)}.{run}", running_build()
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
