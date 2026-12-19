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


class Decision(msgspec.Struct, tag="decision", tag_field="kind", forbid_unknown_fields=True):
    case: str
    attempt: int
    note: str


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


Input = Start | Decision | Batch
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


def validate(events: list[Event], event: Event) -> None:
    if isinstance(event, (Began, Observation)):
        if not events or events[-1] != (event.binding if isinstance(event, Began) else event.began):
            raise ValueError
    elif isinstance(event, Start):
        validate_start(events, event)
    else:
        if not events or not isinstance(events[0], Start) or event.case not in events[0].selected:
            raise ValueError
        if isinstance(event, Batch):
            validate_batch(events, event)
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


def render(events: list[Event]) -> str:
    start = events[0]
    if not isinstance(start, Start):
        raise ValueError
    lines = [f"# /dokimos:{start.command} {start.ticket}", f"Criteria {start.criteria} Pages {start.pages}"]
    for case in start.cases:
        status = "BLOCKED" if case.id in start.selected else "Not rerun"
        lines.append(f"## {case.id} {status} {case.intent} {case.criteria} {case.pages} {case.prerequisites}")
        lines.extend(e.note for e in events if isinstance(e, Decision) and e.case == case.id)
        for e in events:
            if isinstance(e, Observation) and e.began.binding.case == case.id:
                lines.append(f"{e.duration_ms} ms {msgspec.json.encode(e).decode()}")
        lines.extend(
            f"Uncertain action on {x.binding.record}. Never replay."
            for x in uncertain(events)
            if x.binding.case == case.id
        )
    return "\n".join(lines)


def fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    unique([key for key, _ in pairs])
    return dict(pairs)


def report(run: str, record: str | None) -> int:
    event = None
    if record is not None:
        if len(record.encode()) > LIMIT:
            raise ValueError
        event = msgspec.convert(json.loads(record, object_pairs_hook=fields), type=Input)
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
