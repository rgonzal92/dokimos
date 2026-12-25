"""Run browser batches through an attempt runner and record every attempt in its journal."""

import asyncio
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from contextlib import nullcontext, suppress
from enum import Enum
from functools import partial

import msgspec

from dokimos.core import SettingsError
from dokimos.core.api import ApiCheck, ApiResult
from dokimos.core.models import REF_TOKEN, Act, CheckResult, MacroStep, Outcome, StepResult, opt_str, qualify
from dokimos.core.report._artifacts import RawConsoleEntry, save_png, save_raw_console
from dokimos.core.report._checks import fingerprint
from dokimos.core.report._env import BATCH_PREFIX, DEFAULT_ENV, READ_ONLY, ReadOnlyAttempt, ReportEnv, run_of
from dokimos.core.report._events import Batch, Began, Decision, Fault, Live, Observation, Visit
from dokimos.core.report._journal import RunSession, journal, unrecorded_action
from dokimos.core.report._validation import check_id

_DEADLINE_NS = 30_000_000_000
_UNSAFE = ("safety", "auth", "auth_navigation", "auth_read")
_SAVE_ERROR = "Cannot save the screenshot. Check the local run folder."


class AttemptFailure(Enum):
    """Why an attempt stopped. A failure that permits a fresh read is recorded by its value."""

    PREFLIGHT = "preflight"
    SAFETY = "safety"
    PREREQUISITE = "prerequisite"
    WAIT_TIMEOUT = "wait_timeout"
    CROPPED = "cropped"


class ScreenshotCapture(msgspec.Struct, frozen=True):
    """An image that is empty when the browser could not take it.

    A repeated clean sample needs no image unless it turns out to be the last one before a stop.
    """

    png: bytes
    failed: bool = False
    required: bool = True


def _unapproved() -> None:
    raise ValueError("No live preparation to approve.")


class AttemptRequest(msgspec.Struct, frozen=True):
    cmd: Act
    batch: Batch | None = None
    live: Live | None = None
    sampling: bool = False
    verify_preparation: Callable[[], object] = _unapproved
    api: ApiCheck | None = None
    pages: tuple[str, ...] = ()


class AttemptOutcome(msgspec.Struct, frozen=True):
    result: StepResult
    failure: AttemptFailure | None = None
    capture: ScreenshotCapture | None = None
    diagnostics: tuple[dict[str, str | int], ...] = ()
    dropped: int = 0
    raw_console: tuple[RawConsoleEntry, ...] = ()
    api: ApiResult | None = None


type AttemptRunner = Callable[[AttemptRequest], Awaitable[AttemptOutcome]]
type Admission = Callable[[AttemptRequest], Awaitable[AttemptRequest | AttemptOutcome]]
type Validator = Callable[[Act], str | None]


async def _saved(env: ReportEnv, run: str, capture: ScreenshotCapture) -> str | None:
    """Return no path when the disk fails or a shutdown refuses the thread."""
    if capture.png:
        with suppress(OSError, RuntimeError):
            return await asyncio.to_thread(save_png, env, run, capture.png, failed=capture.failed)
    return None


async def _saved_raw(env: ReportEnv, run: str, batch: str, entries: Sequence[RawConsoleEntry]) -> bool:
    if entries:
        with suppress(OSError, RuntimeError):
            return await asyncio.to_thread(save_raw_console, env, run, batch, entries)
    return False


async def _finish[T](work: Coroutine[None, None, T]) -> T:
    """Complete `work` before passing on a cancellation."""
    task = asyncio.create_task(work)
    cancelled: asyncio.CancelledError | None = None
    while not task.done():
        try:
            await asyncio.wait({task})
        except asyncio.CancelledError as exc:
            cancelled = exc
    if cancelled:
        raise cancelled from task.exception()
    return task.result()


async def _keep(
    env: ReportEnv, run: str, outcome: AttemptOutcome, capture: ScreenshotCapture
) -> AttemptOutcome:
    result = msgspec.structs.replace(outcome.result, screenshot_path=await _saved(env, run, capture))
    if not result.screenshot_path and not result.error:
        result = msgspec.structs.replace(result, ok=False, error=_SAVE_ERROR)
    return msgspec.structs.replace(outcome, result=result)


def _error(began: Began, decision: Decision, outcome: AttemptOutcome) -> str | None:
    result, failure = outcome.result, outcome.failure
    read_only = set(began.ops) <= READ_ONLY
    stopped_read = not result.steps_completed and read_only
    if result.auth_expired:
        if stopped_read:
            return "auth_navigation" if began.ops == ["goto"] else "auth_read"
        return "auth"
    shared_prep = bool(decision.live and decision.live.prepare and decision.live.prepare.shared)
    if failure is AttemptFailure.PREFLIGHT and not result.steps_completed and not shared_prep:
        return AttemptFailure.PREFLIGHT.value
    if result.check_failed is True:
        return "check_failed"
    capture = outcome.capture
    save_failed = (
        bool(capture and capture.png and capture.required and not result.screenshot_path)
        or result.error == _SAVE_ERROR
    )
    if failure and (read_only or failure in (AttemptFailure.SAFETY, AttemptFailure.PREREQUISITE)):
        if failure in (AttemptFailure.WAIT_TIMEOUT, AttemptFailure.CROPPED) and not result.screenshot_path:
            return "execution" if save_failed else "read_interrupted"
        return failure.value
    general = decision.general
    if general and not (result.current_url + "/").startswith(general.application.rstrip("/") + "/"):
        return "application mismatch"
    if result.ok:
        return None
    return "read_interrupted" if read_only and not save_failed else "execution"


def _observation(began: Began, d: Decision, outcome: AttemptOutcome, duration_ms: int) -> Observation:
    result, live = outcome.result, d.live
    error = _error(began, d, outcome)
    checked = bool(live and error in (None, "check_failed"))
    obs = Observation(
        began,
        duration_ms,
        result.steps_completed,
        result.matched_route,
        result.evidence,
        result.screenshot_path,
        error,
        result.errors_observed,
        checked,
        live.row(result=True) if live and live.prepare and live.prepare.shared and not error else (),
        generation=d.intermittent.number(d.offset) if checked and d.intermittent else 0,
        diagnostics=outcome.diagnostics,
        dropped=outcome.dropped,
        api=outcome.api,
    )
    if (
        error == "check_failed"
        and not live
        and 0 <= obs.completed < len(began.ops) - 1
        and began.ops[obs.completed] == "check"
        and set(began.ops) <= {"check", "wait"}
        and obs.screenshot
        and obs.has_counts()
        and not obs.errors_observed
        and not obs.activity()
    ):
        return msgspec.structs.replace(obs, error="partial_check_failed")
    return obs


def _check_result(obs: Observation, env: ReportEnv) -> CheckResult:
    batch, error = obs.began.binding, obs.error
    if error in (None, "check_failed"):
        if (
            not obs.live_checked
            or not obs.has_counts()
            or not obs.screenshot
            or not env.image_bytes(obs.screenshot)
        ):
            error = "missing evidence"
        elif obs.errors_observed or obs.activity():
            error = "passive activity"
    return CheckResult(
        batch.case,
        batch.attempt,
        batch.batch,
        obs.completed,
        obs.screenshot,
        obs.counts,
        error,
        obs.duration_ms,
        obs.errors_observed,
    )


def _names_control(target: str) -> bool:
    """Tell an explicit selector from a Snapshot Ref or a saved name."""
    return ":" in target and not REF_TOKEN.fullmatch(target)


class _Attempted(msgspec.Struct, frozen=True):
    """An attempt that returned and still needs its image, Observation and any Fault saved."""

    began: Began
    outcome: AttemptOutcome
    duration_ms: int
    live: bool
    late: bool


def _refused_before_dispatch(attempt: AttemptOutcome, d: Decision, batch: Batch) -> bool:
    result = attempt.result
    return (
        attempt.failure is AttemptFailure.PREFLIGHT
        and not (result.ok or result.steps_completed or result.auth_expired or result.errors_observed)
        and not (attempt.diagnostics or attempt.dropped or any((result.evidence or {}).values()))
        and not (batch.checks or d.offset or d.live and d.live.prepare and d.live.prepare.shared)
    )


class _Execution(msgspec.Struct, frozen=True):
    """One journaled call. The journal stays locked for as long as this value is in use."""

    cmd: Act
    run_attempt: AttemptRunner
    validate: Validator
    env: ReportEnv
    session: RunSession
    admit: Admission | None

    def _visit(self, cmd: Act, visit: Visit) -> tuple[Act, Live]:
        flags = (*visit.live.flags, (visit.selector, str(visit.number)))
        live = msgspec.structs.replace(visit.live, flags=flags)
        expected = [
            MacroStep("goto", live.route.replace(":id", str(visit.number))),
            MacroStep("wait", "css:" + live.ready[0]),
            MacroStep("check", "css:" + visit.selector, f"text={visit.number}"),
        ]
        if cmd != Act(expected, cmd.run_id, screenshot=True) or self.validate(cmd):
            raise ValueError
        return cmd, live

    def _bound(self, cmd: Act, batch: Batch, d: Decision) -> tuple[Act, Live | None]:
        if batch.visit:
            return self._visit(cmd, batch.visit)
        plan = d.intermittent
        if not plan:
            return cmd, d.live
        if not d.live or self.validate(cmd) or len(cmd.steps) != 1 or cmd.snapshot or cmd.burst:
            raise ValueError
        step = qualify(cmd).steps[0]
        if (
            step.op != "check"
            or step.target != plan.target
            or not _names_control(plan.target)
            or opt_str(step.value) != plan.value
            or opt_str(step.scope) != (batch.row or batch.frame or None)
            or cmd.snapshot_id not in (None, batch.snapshot_id)
        ):
            raise ValueError
        capture = cmd.screenshot or plan.visual or d.offset in (0, plan.threshold - 1)
        return msgspec.structs.replace(cmd, screenshot=capture), plan.bind(d.live, batch.revision, d.offset)

    def _request(self, cmd: Act, batch: Batch, d: Decision) -> AttemptRequest:
        if not self.admit and (reason := self.validate(cmd)):
            raise SettingsError(reason)
        if batch.navigation:
            batch.navigation.check(cmd, self.env.settings())
        request, live = self._bound(msgspec.structs.replace(cmd, run_id=self.session.run), batch, d)
        verify = partial(self.session.authorize_preparation, batch, live) if live else _unapproved
        case = self.session.state.cases[batch.case]
        api = case.api if batch.verify_api else None
        if api:
            api.check_click(cmd, batch.snapshot_id)
        return AttemptRequest(request, batch, live, bool(d.intermittent), verify, api, tuple(case.pages))

    def _next(self, d: Decision, batch: Batch) -> tuple[Decision, Batch]:
        batch = msgspec.structs.replace(
            batch, case=d.case, attempt=d.attempt, batch=self.env.batch_id(self.session.run)
        )
        return self.session.append(d), self.session.append(batch)

    async def _attempt(
        self, request: AttemptRequest, d: Decision, batch: Batch, deadline: int
    ) -> _Attempted | StepResult:
        began = Began(batch, self.env.now_ms(), [step.op for step in request.cmd.steps])
        started = self.env.monotonic_ns()
        try:
            admitted = await self.admit(request) if self.admit else request
        except BaseException:
            self.session.append(began)
            raise
        if isinstance(admitted, AttemptOutcome) and _refused_before_dispatch(admitted, d, batch):
            reason = admitted.result.error or "Request refused."
            return msgspec.structs.replace(
                admitted.result,
                error=f"No step of this call ran. {reason} Correct the request and send the same batch ID.",
            )
        began = self.session.append(began)
        outcome = admitted if isinstance(admitted, AttemptOutcome) else await self.run_attempt(admitted)
        ended = self.env.monotonic_ns()
        return _Attempted(
            began, outcome, (ended - started) // 1_000_000, bool(request.live), ended >= deadline
        )

    async def _observe(self, d: Decision, attempted: _Attempted) -> tuple[AttemptOutcome, Observation]:
        began, outcome = attempted.began, attempted.outcome
        if outcome.capture and outcome.capture.required:
            outcome = await _keep(self.env, self.session.run, outcome, outcome.capture)
        obs = _observation(began, d, outcome, attempted.duration_ms)
        if outcome.raw_console and obs.error not in _UNSAFE:
            if await _saved_raw(self.env, self.session.run, began.binding.batch, outcome.raw_console):
                obs = msgspec.structs.replace(obs, raw_console=True)
        arrived = not (obs.activity() or obs.errors_observed) and obs.has_counts()
        if began.binding.visit and not obs.error and not arrived:
            obs = msgspec.structs.replace(obs, error="execution")
            result = msgspec.structs.replace(outcome.result, ok=False, error="Check arrival activity. Stop.")
            outcome = msgspec.structs.replace(outcome, result=result)
        return outcome, obs

    async def _record(
        self, d: Decision, attempted: _Attempted, previous: tuple[str, ScreenshotCapture] | None
    ) -> tuple[StepResult, Observation, bool]:
        """Save a returned attempt and any Fault. Return true when no attempt may follow it."""
        outcome, obs = await self._observe(d, attempted)
        spare = outcome.capture if outcome.capture and not outcome.capture.required else None
        stopped = bool(obs.error or obs.activity() or obs.errors_observed)
        plan = d.intermittent
        done = stopped or not plan or d.offset + 1 >= plan.threshold or attempted.late
        if done and spare and obs.error not in _UNSAFE:
            outcome = await _keep(self.env, self.session.run, outcome, spare)
            obs = _observation(obs.began, d, outcome, obs.duration_ms)
        if previous and stopped and (path := await _saved(self.env, self.session.run, previous[1])):
            obs = msgspec.structs.replace(obs, last_clean=(previous[0], path))
        self.session.append(obs)
        if attempted.live and obs.error and obs.error in _UNSAFE:
            basis = "Session or identity unverified"
            self.session.append(Fault(d.case, d.attempt, "safety", obs.error, basis))
        return outcome.result, obs, done

    def _current(self, token: str) -> Batch:
        batch = self.session.state.last
        if not isinstance(batch, Batch) or batch.batch != token:
            if token in self.session.state.began:
                raise SettingsError("This batch already started. Its result is in the report.")
            raise SettingsError("This ID is not the run's latest entry. Copy the ID of a fresh batch.")
        if batch.build != self.env.build():
            raise SettingsError(
                "The running Dokimos build is not this batch's build. Stop and reconnect. "
                "If it still differs, start a new Attempt."
            )
        return batch

    async def attempts(self, cmd: Act) -> tuple[StepResult, Observation | None]:
        """Repeat an intermittent check until it stops, meets its threshold or runs out of time."""
        batch = self._current(cmd.run_id)
        d = self.session.state.active
        if not d or d.offset or batch.grants and cmd.burst:
            raise ValueError
        deadline = self.env.monotonic_ns() + _DEADLINE_NS
        previous: tuple[str, ScreenshotCapture] | None = None
        while True:
            request = self._request(cmd, batch, d)
            attempted = await self._attempt(request, d, batch, deadline)
            if isinstance(attempted, StepResult):
                return attempted, None
            result, obs, done = await _finish(self._record(d, attempted, previous))
            if done:
                return result, obs
            spare = attempted.outcome.capture
            previous = (batch.batch, spare) if spare and not spare.required else None
            d, batch = self._next(
                msgspec.structs.replace(d, attempt=d.attempt + 1, offset=d.offset + 1), batch
            )

    def _verify_checks(self, batch: Batch) -> None:
        cmd = self.cmd
        if (
            batch.case != batch.checks[0].case
            or cmd != Act(cmd.steps, batch.batch, True, snapshot_id=batch.snapshot_id)
            or len(cmd.steps) != len(batch.checks)
            or self.validate(cmd)
        ):
            raise ValueError
        for step, binding in zip(qualify(cmd).steps, batch.checks, strict=True):
            if (
                step.op != "check"
                or fingerprint(step) != binding.digest
                or not _names_control(step.target or "")
            ):
                raise ValueError

    async def checks(self, batch: Batch) -> StepResult:
        """Give each grouped Test Case its own batch and observation. Stop on anything but a mismatch."""
        self._current(self.cmd.run_id)
        if not isinstance(d := self.session.state.before_last, Decision):
            raise SettingsError("Grouped checks must directly follow their decision. Start a new Attempt.")
        self._verify_checks(batch)
        deadline = self.env.monotonic_ns() + _DEADLINE_NS
        results: list[CheckResult] = []
        last = error = None
        for step, b in zip(self.cmd.steps, batch.checks, strict=True):
            if last:
                if self.env.monotonic_ns() >= deadline:
                    error = "Check deadline reached."
                    break
                following = msgspec.structs.replace(
                    d, case=b.case, attempt=b.attempt, expected=b.expected, checkpoint=b.expected
                )
                d, batch = self._next(following, batch)
            single = msgspec.structs.replace(self.cmd, steps=[step], run_id=batch.batch)
            last, obs = await self.attempts(single)
            if obs is None:
                raise ValueError
            item = _check_result(obs, self.env)
            results.append(item)
            if item.error:
                error = error or last.error or item.error
                if item.error != "check_failed":
                    break
        if not last:
            raise ValueError
        return StepResult(
            not error,
            sum(r.completed for r in results),
            last.current_url,
            matched_route=last.matched_route,
            auth_expired=last.auth_expired,
            error=error,
            checks=tuple(results),
            unattempted=tuple(b.case for b in batch.checks[len(results) :]),
        )


async def _unrecorded(
    cmd: Act, run_attempt: AttemptRunner, env: ReportEnv, admit: Admission | None
) -> StepResult:
    check_id(cmd.run_id, "run")
    writes = any(step.op not in READ_ONLY for step in cmd.steps)
    with unrecorded_action(env) if writes else nullcontext():
        request = AttemptRequest(cmd)
        admitted = await admit(request) if admit else request
        outcome = admitted if isinstance(admitted, AttemptOutcome) else await run_attempt(admitted)
        if outcome.capture:
            outcome = await _keep(env, cmd.run_id, outcome, outcome.capture)
        if outcome.raw_console and not outcome.result.auth_expired:
            await _saved_raw(env, cmd.run_id, cmd.run_id, outcome.raw_console)
        return outcome.result


def _refusal(exc: ValueError | OSError, *, started: bool) -> str:
    """Give a safe reason when nothing was dispatched or saved. Anything else may have acted."""
    busy = isinstance(exc, BlockingIOError)
    if started or isinstance(exc, OSError) and not busy:
        return "Invalid batch or unavailable evidence. Stop. Never replay."
    reason = "Its steps do not match what the recorded batch and decision allow."
    if busy:
        reason = "Another command is using this report. Wait for it, then send the same batch."
    elif isinstance(exc, SettingsError):
        reason = str(exc)
    return f"Invalid batch. No step of this call ran. {reason} Never replay an earlier action."


async def execute_batch(
    cmd: Act,
    run_attempt: AttemptRunner,
    *,
    validate: Validator,
    env: ReportEnv = DEFAULT_ENV,
    admit: Admission | None = None,
) -> Outcome:
    """Run a plain call as given, or a recorded batch under its run's journal lock.

    With `admit`, the browser validates and checks the live page before dispatch.
    """
    if not cmd.run_id.startswith(BATCH_PREFIX):
        return Outcome(result=await _unrecorded(cmd, run_attempt, env, admit))
    session = None
    try:
        run = run_of(cmd.run_id)
        with journal(run, env) as session:
            if not session.is_active:
                raise SettingsError("This run is finished. Record a new decision and batch to continue.")
            call = _Execution(cmd, run_attempt, validate, env, session, admit)
            if isinstance(batch := session.state.last, Batch) and batch.checks:
                return Outcome(result=await call.checks(batch))
            result, _ = await call.attempts(cmd)
            return Outcome(result=result)
    except ReadOnlyAttempt:
        raise
    except (ValueError, OSError) as exc:
        raise ValueError(_refusal(exc, started=bool(session and session.appended))) from exc
