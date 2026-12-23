"""Record, read and finish runs in their private append-only journals."""

import fcntl
import os
import stat
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from copy import deepcopy
from functools import partial
from pathlib import Path
from typing import BinaryIO

import msgspec

from dokimos.core import SettingsError
from dokimos.core.files import safe_file
from dokimos.core.report import _deployment, _resolutions
from dokimos.core.report._authority import UNAVAILABLE_AUTHORITY, ExpectationAuthority
from dokimos.core.report._env import DEFAULT_ENV, ReportEnv
from dokimos.core.report._events import (
    Assessment,
    Batch,
    Began,
    Decision,
    Event,
    Fault,
    Input,
    Review,
    Rollout,
    Start,
)
from dokimos.core.report._grading import prevent_replay
from dokimos.core.report._input import BATCH_SUPPLIED
from dokimos.core.report._render import LIMIT, MAX_RUN, render
from dokimos.core.report._validation import check_deployment, check_id, require_proof, validate
from dokimos.core.sanitize import mask

ACTIVE = ".active-"


class ReportView(msgspec.Struct, frozen=True):
    """An interrupted view renders only the valid prefix, with every verdict blocked."""

    text: str
    interrupted: bool = False


class RecordResult(msgspec.Struct, frozen=True):
    batch: str = ""


class FinishResult(msgspec.Struct, frozen=True):
    text: str


def _folder(run: str, env: ReportEnv, create: bool) -> Path:
    check_id(run, "run")
    work = env.workspace / ".dokimos"
    for folder in (*((work,) if env.runs_dir is None else ()), env.runs, env.runs / run):
        if create and folder != work:
            folder.mkdir(mode=0o700, exist_ok=folder == env.runs)
        info = folder.lstat()
        owned = info.st_uid == os.getuid() and stat.S_ISDIR(info.st_mode)
        if not owned or env.private and stat.S_IMODE(info.st_mode) != 0o700:
            raise PermissionError
    return env.runs / run


@contextmanager
def _opened(run: str, env: ReportEnv, *, create: bool = False, write: bool = False) -> Iterator[BinaryIO]:
    flags = os.O_RDWR | os.O_APPEND if write else os.O_RDONLY
    if create:
        flags |= os.O_CREAT | os.O_EXCL
    try:
        path = _folder(run, env, create) / "report.jsonl"
        fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    except FileExistsError:
        raise SettingsError(
            "This run ID is in use. Read its report. Use a fresh ID only for new work."
        ) from None
    except FileNotFoundError:
        raise SettingsError(
            "No journal found. Check the run ID and workspace before recording work."
        ) from None
    with os.fdopen(fd, "rb") as stream:
        fcntl.flock(fd, fcntl.LOCK_NB | (fcntl.LOCK_EX if write else fcntl.LOCK_SH))
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not safe_file(info, private=env.private, limit=MAX_RUN):
            raise PermissionError
        yield stream


def _entry(run: str, events: list[Event], raw: bytes) -> Event:
    """Saved text is masked when shown, so a mask that widens later does not lock an older journal."""
    try:
        _, saved = msgspec.json.decode(raw, type=tuple[str, Event])
        if raw != msgspec.json.encode((run, saved)) + b"\n":
            raise ValueError
        validate(events, saved)
    except ValueError:
        raise SettingsError(
            f"Invalid saved entry #{len(events) + 1}. Keep the journal. Stop and never replay."
        ) from None
    return saved


def _entries(
    run: str, stream: BinaryIO, *, create: bool = False, write: bool = False
) -> tuple[list[Event], bool]:
    """Return the valid entries. Only a reader may stop before an unfinished one, reported as true."""
    events: list[Event] = []
    while raw := stream.readline(LIMIT + 2):
        if not write and events and not raw.endswith(b"\n") and len(raw) <= LIMIT:
            return events, True
        events.append(_entry(run, events, raw))
    if not events and not create:
        raise SettingsError("Empty report journal. Verify the run ID. Never replay uncertain actions.")
    return events, False


def read_events(run: str, env: ReportEnv) -> tuple[list[Event], bool]:
    with _opened(run, env) as stream:
        return _entries(run, stream)


def _encode(run: str, event: Event) -> bytes:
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


def check_start(start: Start) -> None:
    """Refuse a start that no journal could hold, whatever its run ID and start time."""
    start = msgspec.structs.replace(start, scoped=True, started_ms=10**13 - 1)
    validate([], start)
    _encode("x" * 64, start)


def _append(fd: int, run: str, events: list[Event], env: ReportEnv, event: Event) -> None:
    validate(events, event)
    if isinstance(event, Fault):
        require_proof(event)
    if isinstance(event, (Batch, Began)):
        check_deployment(events, event, env)
    if isinstance(event, Began):
        prevent_replay(events, event)
    if isinstance(event, Rollout):
        _deployment.stamp(events, event, env)
    if isinstance(event, Review) and isinstance(events[0], Start):
        _resolutions.validate(run, events[0], events, event, env)
    if isinstance(event, Assessment):
        event = msgspec.structs.replace(event, require_same_record=True)
    data = _encode(run, event)
    reserve = LIMIT + 1 if isinstance(event, Began) else 0
    if os.fstat(fd).st_size + len(data) + reserve > MAX_RUN:
        raise SettingsError("Run journal full. Stop and preserve existing evidence. Never replay.")
    if os.write(fd, data) != len(data):
        raise OSError
    os.fsync(fd)
    events.append(event)


@contextmanager
def journal(
    run: str, env: ReportEnv = DEFAULT_ENV, *, create: bool = False
) -> Iterator[tuple[list[Event], Callable[[Event], None]]]:
    """Hold the run's write lock while the caller checks its entries and appends new ones."""
    if env.runs_dir is not None:
        raise SettingsError("Archived runs are read-only.")
    with _opened(run, env, create=create, write=True) as stream:
        events, _ = _entries(run, stream, create=create, write=True)
        yield events, partial(_append, stream.fileno(), run, events, env)


@contextmanager
def run_lock(env: ReportEnv = DEFAULT_ENV) -> Iterator[Path]:
    fd = os.open(env.workspace, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield env.runs
    finally:
        os.close(fd)


def _supply(run: str, event: Input, env: ReportEnv) -> None:
    """Fill in the fields that Dokimos records itself.

    Checks here apply to new records only, so older journals stay readable.
    """
    if isinstance(event, Assessment) and event.confirmation:
        if event.confirmation.build:
            raise SettingsError("Omit assessment.confirmation.build. Dokimos records the running build.")
        event.confirmation.build = env.build()
    if isinstance(event, Decision) and event.revision:
        check_id(event.revision, "decision.revision")
    if isinstance(event, Batch):
        for field in BATCH_SUPPLIED:
            if getattr(event, field):
                raise SettingsError(f"Omit batch.{field}. Dokimos supplies this field.")
        event.batch, event.build = env.batch_id(run), env.build()
    if isinstance(event, Start):
        event.scoped = True
        event.started_ms = env.now_ms()
        validate([], event)
        _encode(run, event)


@contextmanager
def _active(run: str, env: ReportEnv) -> Iterator[None]:
    with run_lock(env) as folder:
        marker = folder / (ACTIVE + run)
        try:
            with marker.open("xb") as stream:
                os.fchmod(stream.fileno(), 0o600)
            created = True
        except FileExistsError:
            if marker.is_symlink() or not marker.is_file():
                raise PermissionError from None
            created = False
        try:
            yield
        except SettingsError:
            if created:
                marker.unlink()
            raise


def record_event(
    run: str,
    event: Input,
    *,
    authority: ExpectationAuthority = UNAVAILABLE_AUTHORITY,
    env: ReportEnv = DEFAULT_ENV,
) -> RecordResult:
    event = deepcopy(event)
    _supply(run, event, env)
    with journal(run, env, create=isinstance(event, Start)) as (events, append):
        event = authority.check(events, event, env)
        if isinstance(event, (Start, Decision, Batch)):
            with _active(run, env):
                append(event)
        else:
            append(event)
    return RecordResult(event.batch if isinstance(event, Batch) else "")


def read_report(run: str, *, env: ReportEnv = DEFAULT_ENV) -> ReportView:
    events, interrupted = read_events(run, env)
    return ReportView(render(events, env, interrupted), interrupted)


def finish_run(run: str, *, env: ReportEnv = DEFAULT_ENV) -> FinishResult:
    with journal(run, env), run_lock(env) as folder:
        marker = folder / (ACTIVE + run)
        if not marker.is_file():
            raise SettingsError("No active run with that ID.")
        marker.unlink()
    return FinishResult("Run finished. Journal and replay restrictions preserved.")
