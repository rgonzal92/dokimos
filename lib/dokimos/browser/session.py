"""Manage one live tab for either the shared or local browser host."""

from __future__ import annotations

import sqlite3
from collections.abc import Awaitable, Callable, Iterator
from contextlib import AbstractContextManager, suppress
from functools import partial

import msgspec
from playwright.async_api import Error, Page

from dokimos.browser import _accessibility, _api, _check_result, _errors, _prerequisites
from dokimos.browser._act import rejection, validate_act
from dokimos.browser._batch import BatchRunner
from dokimos.browser._checkpoint import Checkpoint
from dokimos.browser._documents import DocumentWatch
from dokimos.browser._env import PageEnv
from dokimos.browser._field_state import FieldTracker
from dokimos.browser._health import SAVED_EXPIRY, PageHealth
from dokimos.browser._locators import LocatorResolver
from dokimos.browser._record_port import PlaywrightRecordPort
from dokimos.browser._snapshot import Snapshot as View
from dokimos.browser.monitors import Monitor
from dokimos.browser.record_guard import RecordGuard
from dokimos.core.config import FieldRule, WorkspaceConfig, load_config
from dokimos.core.models import Act, MacroStep, Outcome, Snapshot, StepResult
from dokimos.core.report import AttemptFailure, AttemptOutcome, AttemptRequest, Batch, Live, execute_batch

type Settle = Callable[[Monitor], Awaitable[None]]


class PageOptions(msgspec.Struct, frozen=True):
    """What a browser host decides for its page. A reset hint makes a closed or outside page need a reset."""

    expiry_hint: str = SAVED_EXPIRY
    reset_hint: str | None = None
    load_cfg: Callable[[], WorkspaceConfig] = load_config
    settle: Settle = Monitor.settle


DEFAULT_OPTIONS = PageOptions()


def _field_rule(load_cfg: Callable[[], WorkspaceConfig]) -> FieldRule | None:
    with suppress(OSError, ValueError):
        return load_cfg().field_state
    return None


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
        self.page, browser = page, cfg.browser
        wait = browser.wait_timeout_seconds
        page.set_default_timeout(wait * 1000)
        page.set_default_navigation_timeout(30000)
        documents = DocumentWatch(page)
        fields = FieldTracker(page, partial(_field_rule, options.load_cfg), documents, wait)
        self._view = view = View(page, generations, fields, documents)
        self._checkpoint = Checkpoint()
        self._monitor = monitor = Monitor(
            page, cfg.app, testing=True, settle_seconds=browser.settle_timeout_seconds
        )
        monitor.set_raw_console(browser.keep_raw_console)
        settle = partial(options.settle, monitor)
        locators = LocatorResolver(view, conn, cfg.app, options.load_cfg)
        self._port = PlaywrightRecordPort(view, fields, locators, settle, wait)
        guard = RecordGuard(self._port, wait)
        self._health = health = PageHealth(
            page, cfg.app, monitor, view.clear, options.expiry_hint, options.reset_hint
        )
        self._env = PageEnv(
            cfg, options.load_cfg, conn, page, view, fields, locators, guard, monitor, health, settle
        )
        self.health_error = health.error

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
            self._env.guard.forget_focus()
            self._view.reset(clear_snapshot)
            return self._monitor.checkpoint().counts
        return self._monitor.take_unassigned()

    async def close(self) -> None:
        try:
            self._env.guard.forget_focus()
            await self._view.documents.close()
            self._view.reset()
            await self._env.fields.close()
        finally:
            self._monitor.close()

    async def execute(self, cmd: Snapshot | Act) -> Outcome:
        if isinstance(cmd, Act):
            with self._monitor.phase("batch before actions"):
                return await execute_batch(cmd, self._attempt, validate=validate_act, admit=self._admit)
        with self._monitor.phase("snapshot, no action"):
            if reason := await self._health.resolve_401():
                return Outcome(error=reason)
            await self._env.check_page()
            try:
                text = await self._env.capture(cmd)
            except (Error, ValueError):
                if reason := await self._health.resolved_error():
                    return Outcome(error=reason)
                raise
            reason = await self._health.resolved_error()
            return Outcome(error=reason) if reason else Outcome(text=text)

    async def _attempt(self, request: AttemptRequest) -> AttemptOutcome:
        try:
            if scan := request.accessibility:
                outcome = await _accessibility.observe(self._env, request, scan, self._act)
            elif api := request.api:
                outcome = await _api.observe(self._env, request, api, self._act)
            else:
                outcome = await self._act(request)
        finally:
            await self._checkpoint.release()
            late = self._monitor.take_diagnostics()
        return late.attach(outcome, safe=not self.expired and not self._health.unverified)

    async def _admit(self, request: AttemptRequest) -> AttemptRequest | AttemptOutcome:
        """Return the request with full refs, or its refusal before any step starts."""
        cmd, batch = request.cmd, request.batch
        reason = self.health_error(check_url=False)
        failure = None if reason else AttemptFailure.PREFLIGHT
        if batch and batch.checks and self._monitor.activity:
            reason = reason or "Pending activity. Inspect the previous case before proceeding."
        reason = reason or validate_act(cmd)
        if not reason:
            try:
                cmd = await self._prepare(request)
            except _errors.UnsafeSession as exc:
                return self._admission_stop(str(exc), AttemptFailure.SAFETY)
            except ValueError as exc:
                reason = self.health_error() or str(exc)
            except (Error, _errors.PageError):
                reason = self.health_error() or "Cannot verify references. Take a fresh snapshot."
        if reason:
            stop = (
                AttemptFailure.SAFETY
                if self._health.unverified or self.page.is_closed()
                else (failure if self._health.usable() else None)
            )
            return self._admission_stop(reason, stop)
        return msgspec.structs.replace(request, cmd=cmd)

    async def _prepare(self, request: AttemptRequest) -> Act:
        """Check the session, each Ref and every later step on the page as it is now."""
        env, locators, live = self._env, self._env.locators, request.live
        if live:
            await _prerequisites.verify_session(env, live)
        cmd = await self._view.qualify(request.cmd)
        await env.validate(cmd.steps, cmd.scope)
        if request.api:
            _api.admit(env, request, request.api)
        if request.accessibility:
            _accessibility.admit(env, request)
        locators.arrive()
        if live:
            locators.ignore_saved()
        if all(step.op == "check" for step in cmd.steps):
            await env.check_page()
            await _check_result.check_targets(locators, cmd.steps)
        await env.guard.plan(cmd.steps)
        return cmd

    def _admission_stop(self, reason: str, failure: AttemptFailure | None) -> AttemptOutcome:
        counts = self._monitor.take_documents() or None
        outcome = rejection(reason, failure, expired=self.expired, counts=counts)
        return self._monitor.take_diagnostics().attach(outcome, safe=False)

    async def _act(self, admitted: AttemptRequest) -> AttemptOutcome:
        cmd, batch, live = admitted.cmd, admitted.batch, admitted.live
        if cmd.steps[0].op == "field_state":
            return await self._observe(cmd.steps[0])
        outcome = await BatchRunner(self._env, self._checkpoint, admitted).run(self._port)
        result = outcome.result
        if live and batch and (batch.checks or batch.visit) and (result.ok or result.check_failed is True):
            if stop := await self._unconfirmed(admitted, batch, live):
                result = msgspec.structs.replace(result, ok=False, check_failed=msgspec.UNSET, error=stop)
                return msgspec.structs.replace(outcome, result=result, failure=AttemptFailure.SAFETY)
        return outcome

    async def _unconfirmed(self, request: AttemptRequest, batch: Batch, live: Live) -> str | None:
        env = self._env
        try:
            await env.check_page()
            await _prerequisites.verify_session(env, live)
            if self._monitor.activity:
                return "Late activity. Inspect before continuing."
            if batch.visit:
                await _prerequisites.arrival(env, batch, live, "check")
            else:
                steps = request.cmd.steps
                await env.validate(steps)
                await _prerequisites.verify(env, request, steps[-1], self._env.locators.location()[1])
            return None
        except (ValueError, Error):
            return "Identity lost at capture. Stop."

    async def _observe(self, step: MacroStep) -> AttemptOutcome:
        if reason := await self._health.resolve_401():
            stop = AttemptFailure.SAFETY if self._health.unverified else None
            return rejection(reason, stop, expired=self.expired)
        self._view.cancel_cursors()
        state, (_, counts, seen) = await self._monitor.run(
            lambda: self._env.fields.observe(step.target or "", check=self._env.check_page)
        )
        reason = await self._health.resolved_error(check_url=False)
        stop = AttemptFailure.SAFETY if self._health.unverified else None
        if state is not None and not reason:
            result = StepResult(True, 1, "", field_state=state, evidence=counts)
        else:
            reason = reason or "Field state unknown. Check the private rule and fresh ref."
            result = StepResult(False, 0, "", auth_expired=self.expired, error=reason, evidence=counts)
        return seen.attach(AttemptOutcome(result, stop), safe=not self.expired and stop is None)
