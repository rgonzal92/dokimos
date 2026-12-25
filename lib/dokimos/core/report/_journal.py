"""Record, read and finish runs in their private append-only journals."""

import fcntl
import os
import stat
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import BinaryIO, cast

import msgspec
from msgspec.structs import replace

from dokimos.core import SettingsError
from dokimos.core.files import ACTIVE_RUN_PREFIX, MAX_RUN, safe_file
from dokimos.core.report import _checks, _deployment, _resolutions
from dokimos.core.report._activity import activate, marked_runs, release_marker, run_lock
from dokimos.core.report._authority import UNAVAILABLE_AUTHORITY, ExpectationAuthority
from dokimos.core.report._env import (
    BATCH_SUPPLIED,
    DEFAULT_ENV,
    LIMIT,
    READ_ONLY,
    ReportEnv,
    printable,
)
from dokimos.core.report._events import (
    Assessment,
    Batch,
    Began,
    Decision,
    Event,
    Fault,
    Input,
    Live,
    RefreshJira,
    Review,
    Rollout,
    Start,
)
from dokimos.core.report._input import numbered
from dokimos.core.report._preparation import authorize, check_history, settings_current
from dokimos.core.report._render import render
from dokimos.core.report._state import RunState, attempt_of, case_blocked
from dokimos.core.report._validation import RunReducer, Transition, check_id
from dokimos.core.sanitize import mask


class ReportView(msgspec.Struct, frozen=True):
    """An interrupted view renders only the valid prefix, with every verdict blocked."""

    text: str
    interrupted: bool = False


class RecordResult(msgspec.Struct, frozen=True):
    """A notice holds text from GitLab, so fence it."""

    batch: str = ""
    notice: str = ""
    entry: int = 0
    revision_blocked: bool = False
    configured_revision: str = ""
    started_ms: int = 0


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
    if write and env.runs_dir is not None:
        raise SettingsError("Archived runs are read-only.")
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


def _opening_group(events: Sequence[Event]) -> tuple[Start, Rollout] | None:
    match events:
        case [Start(versions=versions) as start, Rollout(reason="start") as deployment] if versions:
            return start, deployment
    return None


def _step(run: str, reducer: RunReducer, raw: bytes) -> None:
    """Saved text is masked when shown, so a mask that widens later does not lock an older journal."""
    try:
        _, saved = msgspec.json.decode(raw, type=tuple[str, Event | list[Event]])
        if raw != msgspec.json.encode((run, saved)) + b"\n" or saved == []:
            raise ValueError
        events = saved if isinstance(saved, list) else [saved]
        if (opening := _opening_group(events)) and not (opening[1].components or opening[1].unrecorded):
            start, deployment = opening
            events = [start, replace(deployment, components=start.versions, unrecorded=start.unrecorded)]
        for event in events:
            reducer.step(event)
    except ValueError:
        entry = len(reducer.state.events) + 1
        raise SettingsError(
            f"Invalid saved entry #{entry}. Keep the journal. Stop and never replay."
        ) from None


def _replay(
    run: str, stream: BinaryIO, *, allow_empty: bool = False, write: bool = False
) -> tuple[RunReducer, bool]:
    """Read the valid entries. Only a reader may stop before an unfinished one, reported as true."""
    reducer = RunReducer()
    while raw := stream.readline(LIMIT + 2):
        if not write and reducer.state.events and not raw.endswith(b"\n") and len(raw) <= LIMIT:
            return reducer, True
        _step(run, reducer, raw)
    if not reducer.state.events and not allow_empty:
        raise SettingsError("Empty report journal. Verify the run ID. Never replay uncertain actions.")
    return reducer, False


def read_run(run: str, env: ReportEnv) -> tuple[RunState, bool]:
    with _opened(run, env) as stream:
        reducer, interrupted = _replay(run, stream)
    return reducer.state, interrupted


def _encode(run: str, first: Event, *rest: Event) -> bytes:
    """Entries recorded together share one line, so a torn write can never leave only some of them."""
    events = (first, *rest)
    grouped: Event | tuple[Event, ...] = events if rest else first
    if opening := _opening_group(events):
        start, deployment = opening
        if (deployment.components, deployment.unrecorded) == (start.versions, start.unrecorded):
            grouped = start, replace(deployment, components=(), unrecorded={})
    data = msgspec.json.encode((run, grouped))
    text = data.decode()
    if len(data) > LIMIT:
        raise SettingsError(f"Shorten the report record to fit {LIMIT} bytes including the run ID.")
    if mask(text) != text:
        private = (
            f"{event.__struct_config__.tag}.{field.name}"
            for event in events
            for field in msgspec.structs.fields(event)
            if mask(value := msgspec.json.encode(getattr(event, field.name)).decode()) != value
        )
        label = next(private, first.__struct_config__.tag)
        raise SettingsError(f"Remove sensitive text or control characters from {label}.")
    return data + b"\n"


def check_start(start: Start) -> None:
    """Refuse a start that no journal could hold, whatever its run ID and start time."""
    start = replace(start, scoped=True, started_ms=10**13 - 1)
    RunReducer().prepare(start)
    _encode("x" * 64, start)


def _check_proof(fault: Fault) -> None:
    proof = fault.independent_evidence.strip()
    if fault.category in ("automation", "environment") and (
        not printable(proof) or proof.casefold() == fault.basis.strip().casefold()
    ):
        raise SettingsError("Provide separate fault.independent_evidence or use category unknown.")


def _check_record(state: RunState, batch: Batch, issued: bool) -> None:
    if (
        state.start.scoped
        and not issued
        and any(
            isinstance(e, Batch) and attempt_of(e) == attempt_of(batch) and e.record != batch.record
            for e in state.events
        )
    ):
        raise SettingsError(
            "Record alias changed within the attempt. Keep one record or separate prerequisite work."
        )


def _admit_batch(state: RunState, batch: Batch, env: ReportEnv, *, issued: bool = False) -> Batch:
    """Bind a batch to what is approved and deployed now. An issued one must still match."""
    if not issued and batch.batch in state.issued_ids:
        raise SettingsError("Fresh batch ID unavailable. Request a new batch.")
    _resolutions.reassess(state, batch)
    if not (active := state.active):
        raise ValueError
    case = state.cases[batch.case]
    if case_blocked(state.start, case) and active.rule != "Prerequisite":
        raise SettingsError(f"{case.id} is BLOCKED. Resolve the plan blocker and start a new run.")
    _check_record(state, batch, issued)
    if not settings_current(state, case, batch, active.live, dispatch=env):
        raise SettingsError("Recheck the shared setting and its version before dependent work.")
    if live := active.live:
        if not batch.bound(live) or active.revision and active.revision != batch.revision:
            raise SettingsError("Bind live Prerequisites to the current Snapshot and record.")
        check_history(state.changes, batch, live, env)
        if live.prepare:
            batch = replace(batch, grants=authorize(batch, live, env, state.changes))
    elif batch.row or batch.frame or batch.snapshot_id or case.protected and active.rule != "Prerequisite":
        raise SettingsError("This case needs live Prerequisites.")
    if batch.checks:
        _checks.validate(state, active, batch)
    return _deployment.check(state, batch, active, env, issued=issued)


def _prevent_replay(state: RunState, event: Began) -> None:
    if not set(event.ops) - READ_ONLY:
        return
    batch, changed = event.binding, False
    for e in reversed(state.events):
        if isinstance(e, Rollout):
            changed = True
        if isinstance(e, Began) and (changed or e.binding.revision != batch.revision):
            old = e.binding
            if old.case == batch.case and old.batch in state.assessed:
                raise SettingsError(
                    "This case was assessed under another batch.revision or deployment. "
                    "Never repeat its action. Use only read-only steps."
                )
            related = old.case == batch.case or old.record == batch.record
            if related and set(e.ops) - READ_ONLY and old.batch not in state.refused:
                raise SettingsError(
                    "An action already ran for this case or record before the recorded deployment. "
                    "Never repeat it. Use only read-only steps."
                    if changed
                    else "An action already ran for this case or record under another batch.revision. "
                    "Never repeat it. If the application did not change, copy the earlier batch.revision "
                    "exactly in a new Attempt for any other step. Otherwise use only read-only steps."
                )


def _admit(run: str, state: RunState, event: Event, env: ReportEnv) -> Event:
    """Return the entry to save. These rules apply to new entries only, never to a saved journal."""
    match event:
        case Fault():
            _check_proof(event)
        case Decision():
            if event.deployment:
                start = state.start
                _deployment.confirm(
                    event.deployment, start.versions, bool(start.versions or start.unrecorded)
                )
        case Batch():
            return _admit_batch(state, event, env)
        case Began():
            event = replace(event, binding=_admit_batch(state, event.binding, env, issued=True))
            _prevent_replay(state, event)
        case Rollout():
            return _deployment.stamp(state, event, env)
        case Review():
            return _resolutions.admit(run, state, event, env)
        case Assessment():
            return replace(event, require_same_record=True)
    return event


class RunSession:
    """One run held under its write lock. An entry joins the run only once it is on disk.

    A failed save may have left part of an entry, so nothing may follow it.
    """

    def __init__(self, run: str, env: ReportEnv, fd: int, reducer: RunReducer) -> None:
        self.run = run
        self.state = reducer.state
        self.appended = False
        self._unsaved = False
        self._env, self._fd, self._reducer = env, fd, reducer

    @property
    def is_active(self) -> bool:
        return (self._env.runs / (ACTIVE_RUN_PREFIX + self.run)).is_file()

    def authorize_preparation(self, batch: Batch, live: Live) -> dict[str, str]:
        return authorize(batch, live, self._env, self.state.changes)

    def append[E: Event](self, event: E) -> E:
        """Save the entry with the fields Dokimos adds, and return it as saved."""
        transition = self._check(self._reducer, event)
        self._save([transition])
        return cast(E, transition.event)

    def append_group(self, events: Sequence[Event]) -> Event:
        """Save every entry or none. Each is checked as if the ones before it were saved."""
        trial, accepted = self._reducer.fork(), list[Transition]()
        for position, event in enumerate(events, 1):
            with numbered(position):
                accepted.append(self._check(trial, event))
            trial.commit(accepted[-1])
        self._save(accepted)
        return accepted[-1].event

    def _check(self, reducer: RunReducer, event: Event) -> Transition:
        if self._unsaved:
            raise OSError("An earlier entry may be incomplete.")
        reducer.prepare(event)
        return reducer.prepare(_admit(self.run, reducer.state, event, self._env))

    def _save(self, accepted: Sequence[Transition]) -> None:
        data = _encode(self.run, *(entry.event for entry in accepted))
        reserve = LIMIT + 1 if isinstance(accepted[-1].event, Began) else 0
        if os.fstat(self._fd).st_size + len(data) + reserve > MAX_RUN:
            raise SettingsError("Run journal full. Stop and preserve existing evidence. Never replay.")
        self._unsaved = True
        if os.write(self._fd, data) != len(data):
            raise OSError
        os.fsync(self._fd)
        for entry in accepted:
            self._reducer.commit(entry)
        self._unsaved = False
        self.appended = True


@contextmanager
def journal(run: str, env: ReportEnv = DEFAULT_ENV, *, create: bool = False) -> Iterator[RunSession]:
    """Hold the run's write lock while the caller checks its entries and appends new ones."""
    with _opened(run, env, create=create, write=True) as stream:
        reducer, _ = _replay(run, stream, allow_empty=create, write=True)
        yield RunSession(run, env, stream.fileno(), reducer)


@contextmanager
def unrecorded_action(env: ReportEnv) -> Iterator[None]:
    """Release only abandoned starts. A writer holds the journal lock before creating its marker."""
    with run_lock(env) as folder:
        for run in marked_runs(env):
            with suppress(SettingsError, OSError), _opened(run, env, write=True) as stream:
                if not os.fstat(stream.fileno()).st_size:
                    release_marker(folder / (ACTIVE_RUN_PREFIX + run))
                    continue
            raise ValueError("Active run. Request a fresh batch and copy its ID into run_id before acting.")
        yield


def _supply(run: str, event: Input, env: ReportEnv) -> Input:
    """Supply fields for new entries only so older journals stay readable."""
    if isinstance(event, (Start, RefreshJira)) and event.jira is not None:
        raise SettingsError("Omit jira. Dokimos reads the live ticket.")
    if isinstance(event, Assessment) and event.confirmation:
        if event.confirmation.build:
            raise SettingsError("Omit assessment.confirmation.build. Dokimos records the running build.")
        return replace(event, confirmation=replace(event.confirmation, build=env.build()))
    if isinstance(event, Decision) and event.revision:
        check_id(event.revision, "decision.revision")
    if isinstance(event, Batch):
        for field in BATCH_SUPPLIED:
            if getattr(event, field):
                raise SettingsError(f"Omit batch.{field}. Dokimos supplies this field.")
        return replace(event, batch=env.batch_id(run), build=env.build())
    if isinstance(event, Start):
        return _supply_start(run, event, env)
    return event


def _supply_start(run: str, event: Start, env: ReportEnv) -> Start:
    if event.configured_revision:
        raise SettingsError("Omit start.configured_revision. Dokimos records the Workspace revision.")
    revision = env.optional_revision()
    if revision and revision == env.build():
        raise SettingsError("Set an application revision in app.revision. It matches the Dokimos build.")
    event = replace(event, scoped=True, started_ms=env.now_ms(), configured_revision=revision)
    RunReducer().prepare(event)
    _encode(run, event)
    return event


def _recorded(state: RunState, event: Event, entry: int, notice: str = "") -> RecordResult:
    if isinstance(event, Start):
        return RecordResult("", notice, entry, False, event.configured_revision, event.started_ms)
    if not isinstance(event, Batch):
        return RecordResult(notice=notice, entry=entry)
    decision = state.decisions[attempt_of(event)]
    blocked = decision.rule in ("Current", "Suggestion", "Ticket + Code") and _deployment.revision_blocks(
        state.start, state.cases[event.case], decision, event
    )
    return RecordResult(event.batch, notice, entry, blocked)


def _start_notice(event: Start, notice: str) -> str:
    if not event.configured_revision:
        return notice
    note = f"Application revision {event.configured_revision} from config."
    return "\n".join(filter(None, (notice, note)))


def record_event(
    run: str,
    event: Input,
    *,
    authority: ExpectationAuthority = UNAVAILABLE_AUTHORITY,
    history: Callable[[], _deployment.DeploymentHistory] = _deployment.DeploymentHistory,
    env: ReportEnv = DEFAULT_ENV,
) -> RecordResult:
    """Record one entry. A start or deployment record also reads the versions running now."""
    event, notice = _supply(run, event, env), ""
    if isinstance(event, Start) and event.ticket and authority.jira_criteria:
        event = replace(event, jira=authority.snapshot(event))
        _encode(run, event)
    if isinstance(event, (Start, Rollout)):
        fetched = history()
        event, notice = _deployment.fill(event, fetched), fetched.notice()
        if isinstance(event, Start):
            notice = _start_notice(event, notice)
    with journal(run, env, create=isinstance(event, Start)) as session:
        entry = len(session.state.events) + 1
        event = authority.check(session.state, event, env)
        if isinstance(event, (Start, Decision, Batch)):
            with activate(run, env):
                if isinstance(event, Start) and (release := _deployment.opening(event)):
                    session.append_group((event, release))
                else:
                    event = session.append(event)
        else:
            event = session.append(event)
        return _recorded(session.state, event, entry, notice)


def record_group(
    run: str,
    events: Sequence[Input],
    *,
    authority: ExpectationAuthority = UNAVAILABLE_AUTHORITY,
    env: ReportEnv = DEFAULT_ENV,
) -> RecordResult:
    """Record a decision with its first batch, or several reviews, all or none (ADR-0016)."""
    match [_supply(run, event, env) for event in events]:
        case [Decision() as decision, Batch() as batch]:
            with journal(run, env) as session:
                batch = authority.check_pair(session.state, decision, batch, env)
                with activate(run, env):
                    saved = session.append_group([decision, batch])
                return _recorded(session.state, saved, len(session.state.events))
        case [_, _, *_] as reviews if all(
            isinstance(e, Review) and e.source != "correction" for e in reviews
        ):
            with journal(run, env) as session:
                for position, review in enumerate(reviews, 1):
                    with numbered(position):
                        authority.check(session.state, review, env)
                session.append_group(reviews)
                return RecordResult(entry=len(session.state.events) - len(reviews) + 1)
    raise SettingsError(
        "Group only one decision with its first batch, or several reviews without a correction."
    )


def read_report(run: str, *, env: ReportEnv = DEFAULT_ENV) -> ReportView:
    state, interrupted = read_run(run, env)
    return ReportView(render(state, env, interrupted), interrupted)


def finish_run(run: str, *, env: ReportEnv = DEFAULT_ENV) -> FinishResult:
    with _opened(run, env, write=True) as stream:
        reducer, _ = _replay(run, stream, allow_empty=True, write=True)
        with run_lock(env) as folder:
            release_marker(folder / (ACTIVE_RUN_PREFIX + run))
    if not reducer.state.events:
        return FinishResult("Abandoned start released. The empty journal and run ID are preserved.")
    return FinishResult("Run finished. Journal and replay restrictions preserved.")
