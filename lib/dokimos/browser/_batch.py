"""Run one admitted batch of browser steps and collect its evidence."""

import asyncio
from contextlib import suppress

import msgspec
from playwright.async_api import Error, Locator
from playwright.async_api import TimeoutError as BrowserTimeout

from dokimos.browser import _check_result, _errors, _navigation, _prerequisites
from dokimos.browser._act import query_keys, step_error, timeout_hint
from dokimos.browser._checkpoint import Checkpoint
from dokimos.browser._diagnostics import Drained
from dokimos.browser._env import PageEnv
from dokimos.browser._health import TAB_STOP
from dokimos.browser._locators import Control
from dokimos.browser._record_port import Host, PlaywrightRecordPort
from dokimos.browser.record_guard import StepHooks
from dokimos.core.models import MacroStep, Snapshot, StepResult, opt_str
from dokimos.core.report import READ_ONLY, AttemptFailure, AttemptOutcome, AttemptRequest, ScreenshotCapture
from dokimos.core.sanitize import fence, mask

_GOTO_ONLY = "page requested, sign-in interrupted it, no click or form step ran,"


class BatchRunner:
    """Hold the progress of one batch, so each instance runs once."""

    def __init__(self, env: PageEnv, checkpoint: Checkpoint, request: AttemptRequest) -> None:
        self._env, self._checkpoint, self._request = env, checkpoint, request
        self._cmd, self._batch, self._live = cmd, batch, _ = request.cmd, request.batch, request.live
        single = len(cmd.steps) == 1 and cmd.steps[0].op == "check"
        self._requested = checkpoint.requested(cmd, batch if single else None, sampling=request.sampling)
        self._path = batch.navigation.path if batch and batch.navigation else None
        self._completed = 0
        self._cache, self._values = list[tuple[int, str, str]](), list[str]()
        self._error: str | None = None
        self._failure: type[Exception] | None = None
        self._timed_out: MacroStep | None = None
        self._used: Control | None = None
        self._url = ""
        self._route: str | None = None
        self._text: str | msgspec.UnsetType = msgspec.UNSET
        self._image: ScreenshotCapture | None = None

    async def run(self, port: PlaywrightRecordPort) -> AttemptOutcome:
        port.host = Host(self._locate, self._perform, self._path)
        self._env.fields.begin_batch(self._cmd.run_id, recorded=self._batch is not None)
        self._env.view.begin_batch(self._cmd.steps)
        _, seen = await self._env.monitor.run(self._steps)
        await self._finish()
        return self._outcome(seen)

    async def _steps(self) -> None:
        env = self._env
        env.locators.arrive()
        try:
            await env.guard.run(self._cmd.steps, planned=True, hooks=StepHooks(self._before, self._after))
        except (ValueError, Error, _errors.PageError, TimeoutError, TypeError) as exc:
            await self._stopped(exc)
        if self._cmd.burst:
            await env.settle()
            await env.view.documents.check()
        if reason := await env.health.resolved_error(check_url=False):
            self._interrupted(reason)
        await self._capture()

    async def _before(self, step: MacroStep) -> None:
        env, batch, live, sampling = self._env, self._batch, self._live, self._request.sampling
        if sampling and live and batch:
            await _prerequisites.wait_sample(env, live, batch)
        if live and (self._completed or (sampling and batch)):
            await _prerequisites.verify_session(env, live)
        if batch and batch.visit and live:
            await _prerequisites.arrival(env, batch, live, step.op)
        elif live and batch:
            await _prerequisites.verify(env, self._request, step, env.locators.route)
            env.locators.ignore_saved()
        await env.check_page()
        effect = _GOTO_ONLY if all(s.op == "goto" for s in self._cmd.steps) else "action may have run"
        env.monitor.advance(f"step {self._completed + 1}, {effect}", step.op)

    async def _after(self, step: MacroStep) -> None:
        env, steps = self._env, self._cmd.steps
        if self._used:
            outcome, intent = env.locators.commit(self._used)
            if outcome and intent:
                self._cache.append((self._completed + 1, outcome, mask(intent)))
            self._used = None
        if not self._cmd.burst:
            await self._settle(step.op, steps, last=self._completed + 1 == len(steps))
        await env.check_page(check_tab=False)
        env.locators.arrive()
        self._completed += 1
        if env.monitor.stopped:
            raise ValueError(TAB_STOP)

    async def _stopped(self, exc: Exception) -> None:
        steps = self._cmd.steps
        step = steps[min(self._completed, len(steps) - 1)]
        self._error, self._failure = step_error(self._env.view, exc, step)
        if isinstance(exc, _errors.WaitTimeout):
            self._timed_out = exc.step
        if self._failure is _errors.CheckFailed and not self._cmd.burst:
            await self._settle("check", steps[: self._completed], last=True)

    def _interrupted(self, reason: str) -> None:
        self._error = reason
        self._failure = _errors.UnsafeSession if self._env.health.unverified else None

    async def _settle(self, op: str, steps: list[MacroStep], *, last: bool) -> None:
        if op != "wait" and (
            self._env.monitor.busy
            or op in ("goto", "click", "press", "eval", "hover", "back", "reload")
            or (last and any(step.op != "check" for step in steps))
        ):
            await self._env.settle()

    async def _locate(self, step: MacroStep) -> Locator:
        env = self._env
        self._used = used = await env.locators.control(step)
        await env.check_page()
        if self._path is not None and not env.cfg.app.allowed(env.page.url, base_only=True):
            raise _errors.Refused("Navigation requires the configured application.")
        return used.element

    async def _perform(self, step: MacroStep) -> None:
        """Run a step that changes no control. Only a wait finds one to commit."""
        env, cfg = self._env, self._env.cfg
        scope = opt_str(step.scope)
        proof = self._requested and self._completed + 1 == len(self._cmd.steps)
        checkpoint = self._checkpoint if proof else None
        if step.op == "scroll":
            await env.view.scroll_region(scope)
        elif step.op == "goto":
            visit = bool(self._batch and self._batch.visit)
            await _navigation.goto(env.page, cfg, step.target, visit, env.monitor.expire)
        elif step.op in ("back", "reload"):
            await _navigation.history(env.page, cfg, step.op, env.check_page)
        elif step.op == "eval":
            script = opt_str(step.value) or step.target or ""
            async with asyncio.timeout(5):
                result = await env.view.root(scope).evaluate(script)
            self._values.append(fence(msgspec.json.encode(result).decode(), 10, 1000))
        elif step.op == "wait":
            self._used = await self._wait(step, checkpoint)
        else:
            await _check_result.check(env, step, checkpoint)

    async def _wait(self, step: MacroStep, checkpoint: Checkpoint | None) -> Control:
        """Run a wait. It changes nothing, so a timeout or a duplicate match allows a corrected read."""
        cause: Exception
        env = self._env
        root = env.locators.wait_root(step)
        try:
            async with asyncio.timeout(env.cfg.browser.wait_timeout_seconds):
                target = await env.locators.control(step)
                await env.check_page()
                await target.element.wait_for(state="visible")
                if checkpoint:
                    await checkpoint.reveal(env, target.element, step)
                return target
        except (BrowserTimeout, TimeoutError) as exc:
            cause, reason = exc, timeout_hint(env.view, step, root)
        except Error as exc:
            if "strict mode violation" not in str(exc):
                raise
            cause, reason = exc, await env.locators.ambiguous_wait(step)
        raise _errors.WaitTimeout(reason, step) from cause

    async def _capture(self) -> None:
        """Take evidence after a failed step too, but none from an unsafe session."""
        env, cmd = self._env, self._cmd
        if self._failure is _errors.UnsafeSession:
            return
        env.monitor.advance(f"evidence after {self._completed} completed steps")
        self._url, self._route, _ = env.locators.location()
        if not await self._confirmed():
            return
        env.view.note_steps(cmd.steps)
        await self._snapshot()
        changed = self._requested and await self._checkpoint.changed(cmd, self._batch, env.view)
        take = cmd.screenshot or self._error or changed or (self._requested and env.monitor.activity)
        if (take or self._request.sampling) and self._url and not env.health.error(check_tab=False):
            self._image = await self._screenshot(required=bool(take))
        if not await self._checkpoint.verified():
            if not self._error or self._failure is _errors.CheckFailed:
                self._failure = _errors.Cropped
                self._error = "Checkpoint cropped or obscured. For cells, check the row. Never replay."
            else:
                self._failure = None

    async def _confirmed(self) -> bool:
        """Recheck a sample or a preparation. Say whether the session is still safe to capture."""
        live, sampling = self._live, self._request.sampling
        if not (live and self._batch and (sampling or (live.prepare and not self._error))):
            return True
        try:
            await _prerequisites.verify_session(self._env, live)
            if not self._error or self._failure is _errors.CheckFailed:
                await _prerequisites.confirm(self._env, self._request, self._cmd.steps[0], self._route)
        except _errors.UnsafeSession as exc:
            self._error, self._failure = str(exc), type(exc)
            return False
        except ValueError as exc:
            uncertain = "Preparation result uncertain. Never replay.", None
            self._error, self._failure = (str(exc), type(exc)) if sampling else uncertain
        return True

    async def _snapshot(self) -> None:
        env, cmd = self._env, self._cmd
        wanted = cmd.snapshot or cmd.steps[0].op == "scroll"
        normal = not self._error and not env.monitor.stopped and wanted
        recovering = (
            self._timed_out is not None
            and self._failure is _errors.WaitTimeout
            and cmd.snapshot
            and all(step.op in READ_ONLY for step in cmd.steps)
            and env.health.usable()
        )
        if not (normal or recovering):
            return
        with suppress(Error, ValueError):
            self._text = await env.capture(Snapshot(cmd.scope, find=cmd.find, snapshot_id=cmd.snapshot_id))
        if self._text is msgspec.UNSET:
            if recovering:
                env.view.clear("capture interrupted")
            reason = "Snapshot interrupted. Take a fresh snapshot. Never replay the action."
            self._error = self._error or reason

    async def _screenshot(self, *, required: bool) -> ScreenshotCapture:
        png = b""
        with suppress(Error, OSError, ValueError):
            image = await self._env.page.screenshot()
            if self._env.health.usable(check_tab=False):
                png = image
        return ScreenshotCapture(png, bool(self._error), required or not png)

    async def _finish(self) -> None:
        """Explain a timed-out wait, then drop the Snapshot if the session failed meanwhile."""
        env, step = self._env, self._timed_out
        recovered = step is not None and isinstance(self._text, str)
        if step and self._error and (recovered or self._failure is _errors.WaitTimeout):
            if env.health.usable():
                self._text, self._error = await env.locators.wait_diagnostic(self._text, self._error, step)
        if reason := await env.health.resolved_error(check_url=recovered):
            self._interrupted(reason)
            self._text = msgspec.UNSET

    def _outcome(self, drained: Drained) -> AttemptOutcome:
        env, failure = self._env, self._failure
        errors, counts, seen = drained
        expired = env.health.expired
        result = StepResult(
            ok=not self._error,
            steps_completed=self._completed,
            current_url=self._url,
            matched_route=self._route,
            healed_locators=tuple(name for _, state, name in self._cache if state == "healed"),
            errors_observed=errors,
            auth_expired=expired,
            error=self._error,
            eval_results=tuple(self._values),
            evidence=counts,
            cache=tuple(self._cache),
            snapshot=self._text,
            check_failed=failure is _errors.CheckFailed or msgspec.UNSET,
            query_keys=query_keys(env.page.url, env.cfg) if self._url and not expired else msgspec.UNSET,
        )
        stop = failure.failure if failure and issubclass(failure, _errors.AttemptStop) else None
        image = self._image
        if stop in (AttemptFailure.WAIT_TIMEOUT, AttemptFailure.CROPPED) and not (image and image.png):
            stop = None
        safe = not expired and not env.health.unverified
        return seen.attach(AttemptOutcome(result, stop, image if safe else None), safe=safe)
