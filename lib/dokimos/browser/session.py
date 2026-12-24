"""Manage one live tab for either the shared or local browser host."""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Awaitable, Callable, Iterator
from contextlib import AbstractContextManager, suppress
from functools import partial
from urllib.parse import urlsplit

import msgspec
from playwright.async_api import Error, Page
from playwright.async_api import TimeoutError as BrowserTimeout

from dokimos.browser import _navigation, _prerequisites, locators
from dokimos.browser._act import query_keys, rejection, validate_act
from dokimos.browser._checkpoint import Checkpoint
from dokimos.browser._health import SAVED_EXPIRY, TAB_STOP, PageHealth
from dokimos.browser.field_state import FieldTracker
from dokimos.browser.monitors import Monitor
from dokimos.browser.record_guard import RecordGuard
from dokimos.browser.snapshot import Snapshot as View
from dokimos.core.config import FieldRule, WorkspaceConfig, load_config
from dokimos.core.models import Act, MacroStep, Outcome, Snapshot, StepResult, opt_str
from dokimos.core.report import (
    READ_ONLY,
    AttemptFailure,
    AttemptOutcome,
    AttemptRequest,
    Batch,
    Live,
    ScreenshotCapture,
    execute_batch,
)
from dokimos.core.sanitize import fence, mask
from dokimos.store import navigation as nav

type Settle = Callable[[Monitor], Awaitable[None]]


class PageOptions(msgspec.Struct, frozen=True):
    """What a browser host decides for its page. A reset hint makes a closed or outside page need a reset."""

    expiry_hint: str = SAVED_EXPIRY
    reset_hint: str | None = None
    load_cfg: Callable[[], WorkspaceConfig] = load_config
    settle: Settle = Monitor.settle


DEFAULT_OPTIONS = PageOptions()
_GOTO_ONLY = "page requested, sign-in interrupted it, no click or form step ran,"


class LivePage:
    """Interact with one already-open Playwright page, owning health, snapshots and passive monitoring."""

    def __init__(
        self,
        cfg: WorkspaceConfig,
        conn: sqlite3.Connection,
        page: Page,
        generations: Iterator[int],
        options: PageOptions = DEFAULT_OPTIONS,
    ) -> None:
        self.cfg, self.conn, self.page = cfg, conn, page
        self._load_cfg = options.load_cfg
        self._data_version = None
        self._location: tuple[str, str | None, int] = ("", None, 0)
        self._wait_seconds = wait = cfg.browser.wait_timeout_seconds
        page.set_default_timeout(wait * 1000)
        page.set_default_navigation_timeout(30000)
        self._fields = FieldTracker(page, self._field_rule, lambda frame: self._view.watch_frame(frame), wait)
        self._view = View(page, generations, self._fields, lambda tree, fresh: self._guard.sync(tree, fresh))
        self._checkpoint = Checkpoint()
        self._monitor = Monitor(
            page, cfg.app, testing=True, settle_seconds=cfg.browser.settle_timeout_seconds
        )
        self._monitor.set_raw_console(cfg.browser.keep_raw_console)
        self._settle_page = partial(options.settle, self._monitor)
        self._guard = RecordGuard.for_page(self._view, conn, self._fields, self._settle_page, wait)
        self._health = PageHealth(
            page, cfg.app, self._monitor, self._view.clear, options.expiry_hint, options.reset_hint
        )
        self.health_error = self._health.error

    @property
    def expired(self) -> bool:
        return self._health.expired

    @property
    def expiry_hint(self) -> str:
        return self._health.expiry_hint

    def clean_blank(self) -> bool:
        return (
            self.page.url == "about:blank" and self.page.context.pages == [self.page] and self._health.clean
        )

    def suspend_tab_watch(self) -> AbstractContextManager[None]:
        return self._monitor.paused()

    def drain_background(self, *, clear_snapshot: str | None = None) -> dict[str, int]:
        if clear_snapshot is not None:
            self._checkpoint = Checkpoint()
            self._guard.forget_focus()
            self._view.reset(clear_snapshot)
            return self._monitor.checkpoint().counts
        return self._monitor.take_unassigned()

    async def close(self) -> None:
        try:
            self._guard.close()
            await self._view.close()
            await self._fields.close()
        finally:
            self._monitor.close()

    async def _check_page(self, *, check_tab: bool = True) -> None:
        self._health.require(check_tab=check_tab)
        await self._monitor.watch_windows(self.page)
        await self._view.check_documents()
        self._health.require(check_tab=check_tab)

    def _current_location(self) -> tuple[str, str | None, int]:
        if not self.cfg.app.allowed(self.page.url):
            return "", None, 0
        url = mask(urlsplit(self.page.url)._replace(query="", fragment="").geturl())
        version = self.conn.execute("PRAGMA data_version").fetchone()[0]
        if self._location[0] == url and self._data_version == version:
            return self._location
        route, page_id = nav.locate(self.conn, url)
        if route is None or page_id:
            self._data_version = version
            self._location = url, route, page_id
        return url, route, page_id

    def _field_rule(self) -> FieldRule | None:
        with suppress(OSError, ValueError):
            return self._load_cfg().field_state
        return None

    async def _capture(self, cmd: Snapshot) -> str:
        intents = []
        if cmd.cursor is None and cmd.find is None:
            intents = [item.intent for item in nav.list_locators(self.conn, self._current_location()[2])]
        return await self._view.capture(cmd, intents)

    async def execute(self, cmd: Snapshot | Act) -> Outcome:
        if isinstance(cmd, Act):
            with self._monitor.phase("batch before actions"):
                return await execute_batch(cmd, self._attempt, validate=validate_act, admit=self._admit)
        with self._monitor.phase("snapshot, no action"):
            if reason := await self._health.resolve_401():
                return Outcome(error=reason)
            await self._check_page()
            try:
                text = await self._capture(cmd)
            except (Error, ValueError):
                if reason := await self._health.resolved_error():
                    return Outcome(error=reason)
                raise
            reason = await self._health.resolved_error()
            return Outcome(error=reason) if reason else Outcome(text=text)

    async def _attempt(self, request: AttemptRequest) -> AttemptOutcome:
        try:
            outcome = await self._act(request)
        finally:
            await self._checkpoint.release()
            late = self._monitor.take_diagnostics()
        return late.attach(outcome, safe=not self.expired and not self._health.unverified)

    async def _admit(self, request: AttemptRequest) -> AttemptRequest | AttemptOutcome:
        """Return the request with full refs, or its refusal before any step starts."""
        cmd, batch, live = request.cmd, request.batch, request.live
        reason = self.health_error(check_url=False)
        failure = None if reason else AttemptFailure.PREFLIGHT
        if batch and batch.checks and self._monitor.activity:
            reason = reason or "Pending activity. Inspect the previous case before proceeding."
        reason = reason or validate_act(cmd)
        if not reason:
            try:
                if live:
                    await _prerequisites.verify_session(self._view, live, self.cfg, self._load_cfg)
                cmd = await self._view.qualify(cmd)
                page_id = 0 if live else self._current_location()[2]
                if all(s.op == "check" for s in cmd.steps):
                    await self._check_page()
                    await locators.check_targets(self._view, self.conn, cmd.steps, page_id)
                await self._guard.plan(cmd.steps, page_id)
            except _prerequisites.UnsafeSession as exc:
                return self._admission_stop(str(exc), AttemptFailure.SAFETY)
            except ValueError as exc:
                reason = self.health_error() or str(exc)
            except Error:
                reason = self.health_error() or "Cannot verify references. Take a fresh snapshot."
        if reason:
            stop = (
                AttemptFailure.SAFETY
                if self._health.unverified or self.page.is_closed()
                else (failure if self._health.usable() else None)
            )
            return self._admission_stop(reason, stop)
        return msgspec.structs.replace(request, cmd=cmd)

    def _admission_stop(self, reason: str, failure: AttemptFailure | None) -> AttemptOutcome:
        counts = self._monitor.take_documents() or None
        outcome = rejection(reason, failure, expired=self.expired, counts=counts)
        return self._monitor.take_diagnostics().attach(outcome, safe=False)

    async def _act(self, admitted: AttemptRequest) -> AttemptOutcome:
        cmd, batch, live = admitted.cmd, admitted.batch, admitted.live
        if cmd.steps[0].op == "field_state":
            return await self._observe(cmd.steps[0])
        single = len(cmd.steps) == 1 and cmd.steps[0].op == "check"
        requested = self._checkpoint.requested(cmd, batch if single else None, sampling=admitted.sampling)
        outcome = await self._execute(admitted, requested=requested)
        result = outcome.result
        if live and batch and (batch.checks or batch.visit) and (result.ok or result.check_failed is True):
            if stop := await self._unconfirmed(admitted, batch, live):
                result = msgspec.structs.replace(result, ok=False, check_failed=msgspec.UNSET, error=stop)
                return msgspec.structs.replace(outcome, result=result, failure=AttemptFailure.SAFETY)
        return outcome

    async def _unconfirmed(self, request: AttemptRequest, batch: Batch, live: Live) -> str | None:
        try:
            await self._check_page()
            await _prerequisites.verify_session(self._view, live, self.cfg, self._load_cfg)
            if self._monitor.activity:
                return "Late activity. Inspect before continuing."
            if batch.visit:
                await _prerequisites.arrival(self._view, self.conn, batch, live, "check")
            else:
                steps = request.cmd.steps
                await self._view.validate(steps)
                await _prerequisites.verify(self._view, request, steps[-1], self._current_location()[1])
            return None
        except (ValueError, Error):
            return "Identity lost at capture. Stop."

    async def _control(
        self, step: MacroStep, route: str | None, page_id: int, *, proof: bool
    ) -> tuple[str | None, str | None]:
        if step.op == "check":
            checkpoint = self._checkpoint if proof else None
            await locators.check(self._view, self.conn, step, page_id, checkpoint, self._fields)
            return None, None
        target = await locators.control(self._view, self.conn, step, route, page_id, load_cfg=self._load_cfg)
        await self._check_page()
        if step.op == "wait":
            await target.element.wait_for(state="visible")
            if proof:
                await self._checkpoint.reveal(self._view, target.element, step)
        else:
            await self._guard.dispatch(target.element, step)
        return nav.commit_locator(self.conn, target.anchor, target.cached, target.frame)

    async def _observe(self, step: MacroStep) -> AttemptOutcome:
        if reason := await self._health.resolve_401():
            stop = AttemptFailure.SAFETY if self._health.unverified else None
            return rejection(reason, stop, expired=self.expired)
        self._view.cancel_cursors()
        state, (_, counts, seen) = await self._monitor.run(
            lambda: self._fields.observe(step.target or "", check=self._check_page)
        )
        reason = await self._health.resolved_error(check_url=False)
        stop = AttemptFailure.SAFETY if self._health.unverified else None
        if state is not None and not reason:
            result = StepResult(True, 1, "", field_state=state, evidence=counts)
        else:
            reason = reason or "Field state unknown. Check the private rule and fresh ref."
            result = StepResult(False, 0, "", auth_expired=self.expired, error=reason, evidence=counts)
        return seen.attach(
            AttemptOutcome(result, stop), safe=not self.expired and not self._health.unverified
        )

    async def _settle(self, op: str, steps: list[MacroStep], *, last: bool) -> None:
        if op != "wait" and (
            self._monitor.busy
            or op in ("goto", "click", "press", "eval", "hover", "back", "reload")
            or (last and any(step.op != "check" for step in steps))
        ):
            await self._settle_page()

    def _timeout_hint(self, step: MacroStep, root: str | None = None) -> str:
        if step.op in ("goto", "eval"):
            return f"{step.op} timed out. Check readiness."
        root = root or self._view.describe_root(opt_str(step.scope), step.target)
        return f"Locator timed out in {root}. Check frame, readiness, visibility and active filters."

    async def _screenshot(self, *, failed: bool, required: bool) -> ScreenshotCapture:
        png = b""
        with suppress(Error, OSError, ValueError):
            image = await self.page.screenshot()
            if self._health.usable(check_tab=False):
                png = image
        return ScreenshotCapture(png, failed, required or not png)

    def _step_error(self, exc: Exception, step: MacroStep) -> tuple[str, type[Exception] | None]:
        if isinstance(exc, ValueError):
            return str(exc), type(exc)
        if isinstance(exc, (BrowserTimeout, TimeoutError)):
            return self._timeout_hint(step), None
        invalid = "selector" in str(exc).lower()
        return "Invalid selector." if invalid else "Browser step failed. Take a new snapshot.", None

    async def _wait(
        self, step: MacroStep, route: str | None, page_id: int, *, proof: bool
    ) -> tuple[str | None, str | None]:
        """Run a wait. It changes nothing, so a timeout or a duplicate match allows a corrected read."""
        cause: Exception
        root = locators.wait_root(self._view, self.conn, step, page_id)
        try:
            async with asyncio.timeout(self._wait_seconds):
                return await self._control(step, route, page_id, proof=proof)
        except (BrowserTimeout, TimeoutError) as exc:
            cause, reason = exc, self._timeout_hint(step, root)
        except Error as exc:
            if "strict mode violation" not in str(exc):
                raise
            cause, reason = exc, await locators.ambiguous_wait(self._view, self.conn, step, page_id)
        raise _prerequisites.WaitTimeout(reason, step) from cause

    async def _run_step(
        self, step: MacroStep, route: str | None, page_id: int, values: list[str], proof: bool, visit: bool
    ) -> tuple[str | None, str | None]:
        val, scope = opt_str(step.value), opt_str(step.scope)
        if step.op == "scroll":
            await self._view.scroll_region(scope)
        elif step.op == "goto":
            await _navigation.goto(self.page, self.cfg, step.target, visit, self._monitor.expire)
        elif step.op in ("back", "reload"):
            await _navigation.history(self.page, self.cfg, step.op, self._check_page)
        elif step.op == "eval":
            script = val or step.target
            if not script:
                raise ValueError("Provide a script.")
            async with asyncio.timeout(5):
                result = await self._view.root(scope).evaluate(script)
            values.append(fence(msgspec.json.encode(result).decode(), 10, 1000))
        elif step.op == "press" and not step.target and val:
            await self._guard.press_key(step)
        elif step.op == "wait":
            return await self._wait(step, route, page_id, proof=proof)
        else:
            return await self._control(step, route, page_id, proof=proof)
        return None, None

    async def _batch_snapshot(
        self, cmd: Act, error: str | None, *, wait_timeout: bool
    ) -> tuple[str | msgspec.UnsetType, str | None]:
        text: str | msgspec.UnsetType = msgspec.UNSET
        normal = not error and not self._monitor.stopped and (cmd.snapshot or cmd.steps[0].op == "scroll")
        recovering = (
            wait_timeout
            and cmd.snapshot
            and all(step.op in READ_ONLY for step in cmd.steps)
            and self._health.usable()
        )
        if normal or recovering:
            with suppress(Error, ValueError):
                text = await self._capture(Snapshot(cmd.scope, find=cmd.find, snapshot_id=cmd.snapshot_id))
            if text is msgspec.UNSET:
                if recovering:
                    self._view.clear("capture interrupted")
                error = error or "Snapshot interrupted. Take a fresh snapshot. Never replay the action."
        return text, error

    async def _execute(self, request: AttemptRequest, *, requested: bool) -> AttemptOutcome:
        cmd, batch, live, sampling = request.cmd, request.batch, request.live, request.sampling
        self._fields.begin_batch(cmd.run_id)
        self._view.begin_batch(cmd.steps)
        wait: tuple[MacroStep, int] | None = None
        effect = _GOTO_ONLY if all(s.op == "goto" for s in cmd.steps) else "action may have run"
        completed, cache = 0, []
        values: list[str] = []
        failure: type[Exception] | None = None
        image: ScreenshotCapture | None = None
        error = route = None
        snap_text: str | msgspec.UnsetType = msgspec.UNSET
        url = ""

        async def prepare(step: MacroStep, route: str | None) -> None:
            if sampling and live and batch:
                await _prerequisites.wait_sample(self._view, live, batch)
                await _prerequisites.verify_session(self._view, live, self.cfg, self._load_cfg)
            if completed:
                await self._guard.recheck(step)
                if live:
                    await _prerequisites.verify_session(self._view, live, self.cfg, self._load_cfg)
            if batch and batch.visit and live:
                await _prerequisites.arrival(self._view, self.conn, batch, live, step.op)
            elif live and batch:
                await _prerequisites.verify(self._view, request, step, route)

        async def run_steps() -> None:
            nonlocal completed, failure, error, wait
            _, route, page_id = self._current_location()
            visit = bool(batch and batch.visit)
            for position, step in enumerate(cmd.steps, 1):
                try:
                    await prepare(step, route)
                    await self._check_page()
                    self._monitor.advance(f"step {position}, {effect}", step.op)
                    proof = requested and position == len(cmd.steps)
                    page_id = 0 if live and not visit else page_id
                    async with self._guard.step(cmd.steps[completed:], page_id, first=not completed) as step:
                        outcome, intent = await self._run_step(step, route, page_id, values, proof, visit)
                    if outcome and intent:
                        cache.append((position, outcome, mask(intent)))
                    if not cmd.burst:
                        await self._settle(step.op, cmd.steps, last=position == len(cmd.steps))
                    await self._check_page(check_tab=False)
                    _, route, page_id = self._current_location()
                    completed += 1
                    if self._monitor.stopped:
                        raise ValueError(TAB_STOP)
                except (ValueError, Error, TimeoutError, TypeError) as exc:
                    error, failure = self._step_error(exc, step)
                    if isinstance(exc, _prerequisites.WaitTimeout) and exc.step is not None:
                        wait = exc.step, page_id
                    if failure is locators.CheckFailed and not cmd.burst:
                        await self._settle("check", cmd.steps[:completed], last=True)
                    break
            if cmd.burst:
                await self._settle_page()
                await self._view.check_documents()
            if interruption := await self._health.resolved_error(check_url=False):
                error = interruption
                failure = _prerequisites.UnsafeSession if self._health.unverified else None
            await capture()

        async def capture() -> None:
            nonlocal url, route, error, failure, snap_text, image
            if failure is _prerequisites.UnsafeSession:
                return
            self._monitor.advance(f"evidence after {completed} completed steps")
            url, route, _ = self._current_location()
            if live and batch and (sampling or (live.prepare and not error)):
                try:
                    await _prerequisites.verify_session(self._view, live, self.cfg, self._load_cfg)
                    if not error or failure is locators.CheckFailed:
                        await _prerequisites.confirm(self._view, request, cmd.steps[0], route)
                except _prerequisites.UnsafeSession as exc:
                    failure, error = type(exc), str(exc)
                    return
                except ValueError as exc:
                    error, failure = (
                        (str(exc), type(exc))
                        if sampling
                        else ("Preparation result uncertain. Never replay.", None)
                    )
            self._view.note_steps(cmd.steps)
            retry = wait is not None and failure is _prerequisites.WaitTimeout
            snap_text, error = await self._batch_snapshot(cmd, error, wait_timeout=retry)
            changed = requested and await self._checkpoint.changed(cmd, batch, self._view)
            take = cmd.screenshot or error or changed or (requested and self._monitor.activity)
            if (take or sampling) and url and not self.health_error(check_tab=False):
                image = await self._screenshot(failed=bool(error), required=bool(take))
            if not await self._checkpoint.verified():
                failure = None if error else _prerequisites.Cropped
                error = error or "Checkpoint cropped or obscured. For cells, check the row. Never replay."

        async def finish() -> None:
            nonlocal error, failure, snap_text
            recovery_snapshot = wait is not None and isinstance(snap_text, str)
            if wait and error and (recovery_snapshot or failure is _prerequisites.WaitTimeout):
                if self._health.usable():
                    snap_text, error = await locators.wait_diagnostic(
                        self._view, self.conn, snap_text, error, *wait
                    )
            if post := await self._health.resolved_error(check_url=recovery_snapshot):
                error = post
                failure = _prerequisites.UnsafeSession if self._health.unverified else None
                snap_text = msgspec.UNSET

        _, (errors, counts, seen) = await self._monitor.run(run_steps)
        await finish()
        result = StepResult(
            ok=not error,
            steps_completed=completed,
            current_url=url,
            matched_route=route,
            healed_locators=tuple(name for _, state, name in cache if state == "healed"),
            errors_observed=errors,
            auth_expired=self.expired,
            error=error,
            eval_results=tuple(values),
            evidence=counts,
            cache=tuple(cache),
            snapshot=snap_text,
            check_failed=failure is locators.CheckFailed or msgspec.UNSET,
            query_keys=query_keys(self.page.url, self.cfg) if url and not self.expired else msgspec.UNSET,
        )
        stop = failure.failure if failure and issubclass(failure, _prerequisites.AttemptStop) else None
        if stop in (AttemptFailure.WAIT_TIMEOUT, AttemptFailure.CROPPED) and not (image and image.png):
            stop = None
        safe = not self.expired and not self._health.unverified
        return seen.attach(AttemptOutcome(result, stop, image if safe else None), safe=safe)
