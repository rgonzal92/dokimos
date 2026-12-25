"""Count the validated journal prefix without rendering its private text."""

import os
import re
import stat
from collections import Counter
from itertools import islice
from pathlib import Path

import msgspec

from dokimos.core import SettingsError
from dokimos.core.files import MAX_RUN, safe_file
from dokimos.core.report._env import DEFAULT_ENV, ReportEnv
from dokimos.core.report._events import ID, Batch, Began, Decision, Fault, Observation, Review, Rollout
from dokimos.core.report._grading import Grading
from dokimos.core.report._journal import _folder, read_run
from dokimos.core.report._state import RunState

_ERRORS = frozenset(
    "ok preflight wait_timeout check_failed read_interrupted execution safety prerequisite cropped".split()
)
_COUNTS = frozenset(
    """
    console page http http_failed graphql_checked graphql_errors graphql_incomplete graphql_during_load
    approved_notice frame_load_incomplete incomplete_requests incomplete_failed incomplete_pending
    incomplete_unsupported_content incomplete_unreadable_json incomplete_unexpected_shape
    incomplete_reading incomplete_unknown unassigned_console unassigned_page unassigned_http
    unassigned_graphql popup popup_blob_seen dialog download external_navigation
""".split()
)
_KINDS = frozenset(
    (
        "console notice page http graphql unassigned_console unassigned_page "
        "unassigned_http unassigned_graphql"
    ).split()
)
_REASONS = frozenset(
    {
        "none",
        "transport failure",
        "HTTP failure",
        "unsupported_content",
        "unreadable_json",
        "unexpected_shape",
        "errors",
        "response",
        "reading at cutoff",
        "pending at cutoff",
    }
)
_PHASES = frozenset(
    {"background", "page load", "batch before actions", "snapshot", "snapshot, no action", "idle"}
)


class RunAudit(msgspec.Struct, frozen=True):
    status: str
    decisions: dict[str, int] = {}
    batches: dict[str, int] = {}
    observations: dict[str, int] = {}
    steps_completed: int = 0
    steps_sent: int = 0
    counts: dict[str, int] = {}
    diagnostics: dict[str, int] = {}
    diagnostics_dropped: int = 0
    faults: dict[str, int] = {}
    reviews: int = 0
    assessments: dict[str, int] = {}
    rollouts: int = 0
    checks: dict[str, int] = {}


def _journal_time(folder: Path, env: ReportEnv) -> int:
    try:
        info = folder.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            return -1
        if env.private and stat.S_IMODE(info.st_mode) != 0o700:
            return -1
        journal = (folder / "report.jsonl").lstat()
        if stat.S_ISREG(journal.st_mode) and safe_file(journal, private=env.private, limit=MAX_RUN):
            return journal.st_mtime_ns
    except OSError:
        pass
    return -1


def newest_run(env: ReportEnv) -> str | None:
    parents = (env.runs,) if env.runs_dir is not None else (env.workspace / ".dokimos", env.runs)
    for parent in parents:
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            raise PermissionError
        if env.private and stat.S_IMODE(info.st_mode) != 0o700:
            raise PermissionError
    with os.scandir(env.runs) as entries:
        scanned = list(islice(entries, 4096))
        if next(entries, None) is not None:
            raise OverflowError("Run scan incomplete")
    names = (Path(child.path) for child in scanned if ID.fullmatch(child.name))
    when, name = max(((_journal_time(child, env), child.name) for child in names), default=(-1, ""))
    return name if when >= 0 else None


def _diagnostic(row: dict[str, str | int]) -> str:
    kind, reason, phase = (
        row.get(key, default) for key, default in (("kind", ""), ("reason", "none"), ("phase", ""))
    )
    if isinstance(phase, str) and re.fullmatch(r"step (?:[1-9]|1\d|20)", phase):
        phase = "step"
    elif isinstance(phase, str) and re.fullmatch(r"evidence after (?:[0-9]|1\d|20) completed steps", phase):
        phase = "evidence"
    elif phase not in _PHASES:
        phase = "other"
    return "/".join(
        (str(kind) if kind in _KINDS else "other", str(reason) if reason in _REASONS else "other", phase)
    )


def _passive(observations: list[Observation]) -> dict[str, int]:
    counts: Counter[str] = Counter()
    for event in observations:
        for key, total in (event.counts or {}).items():
            counts[key if key in _COUNTS else "other"] += max(0, total)
    return dict(counts)


def _checks(state: RunState, observed: list[Observation]) -> dict[str, int]:
    counts: Counter[str] = Counter()
    for event in observed:
        batch = event.began.binding
        if "check" in event.began.ops:
            outcome = event.error or "ok"
            counts["ui/" + (outcome if outcome in _ERRORS else "other")] += 1
        if batch.verify_api:
            expected = state.cases[batch.case].api
            outcome = "gap"
            if expected and event.api and not event.api.gap:
                outcome = "matched" if event.api.status == expected.status else "mismatched"
            counts["api/" + outcome] += 1
        if batch.scan:
            if not event.scan or event.scan.gap:
                counts["accessibility/gap"] += 1
            if event.scan:
                counts.update("accessibility/" + rule.outcome for rule in event.scan.rules)
    return dict(counts)


def _verdicts(state: RunState, interrupted: bool, env: ReportEnv) -> dict[str, int]:
    grading = Grading(state, env)
    verdicts: Counter[str] = Counter()
    for records in state.attempts.values():
        for attempt in records:
            if attempt.assessment:
                record = attempt.record()
                verdicts[grading.evidence(record).verdict if record and not interrupted else "BLOCKED"] += 1
    return dict(verdicts)


def _summarize(state: RunState, interrupted: bool, env: ReportEnv) -> RunAudit:
    events = state.events
    observed = [event for event in events if isinstance(event, Observation)]
    began = {event.binding.batch: len(event.ops) for event in events if isinstance(event, Began)}
    began.update({event.began.binding.batch: len(event.began.ops) for event in observed})
    return RunAudit(
        status="interrupted" if interrupted else "readable",
        decisions=dict(Counter(event.rule for event in events if isinstance(event, Decision))),
        batches=dict(
            Counter(event.revision_source or "unknown" for event in events if isinstance(event, Batch))
        ),
        observations=dict(
            Counter(
                (event.error or "ok") if (event.error or "ok") in _ERRORS else "other" for event in observed
            )
        ),
        steps_completed=sum(event.completed for event in observed),
        steps_sent=sum(began.values()),
        counts=_passive(observed),
        checks=_checks(state, observed)
        if any(c.api or c.accessibility for c in state.cases.values())
        else {},
        diagnostics=dict(Counter(_diagnostic(row) for event in observed for row in event.diagnostics)),
        diagnostics_dropped=sum(max(0, event.dropped) for event in observed),
        faults=dict(Counter(event.category for event in events if isinstance(event, Fault))),
        reviews=sum(isinstance(event, Review) for event in events),
        assessments=_verdicts(state, interrupted, env),
        rollouts=sum(isinstance(event, Rollout) for event in events),
    )


def summarize_run(run: str | None = None, *, env: ReportEnv = DEFAULT_ENV) -> RunAudit:
    if run is not None and not ID.fullmatch(run):
        return RunAudit("invalid")
    try:
        name = newest_run(env) if run is None else run
        if name is None:
            return RunAudit("none")
        (_folder(name, env, False) / "report.jsonl").lstat()
        state, interrupted = read_run(name, env)
        return _summarize(state, interrupted, env)
    except FileNotFoundError:
        return RunAudit("none" if run is None else "missing")
    except OverflowError:
        return RunAudit("partial")
    except BlockingIOError:
        return RunAudit("busy")
    except PermissionError:
        return RunAudit("unsafe")
    except (OSError, ValueError, SettingsError):
        return RunAudit("unreadable")
