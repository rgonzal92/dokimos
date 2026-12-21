"""Manage one live tab for either the shared or local browser host."""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, suppress
from urllib.parse import urlsplit

import msgspec
from playwright.async_api import Error, Page
from playwright.async_api import TimeoutError as BrowserTimeout

from dokimos.browser import _navigation, _prerequisites, auth, locators
from dokimos.browser._act import query_keys, record_batch, save_png, validate_act
from dokimos.browser._checkpoint import Checkpoint
from dokimos.browser._diagnostics import Diagnostics
from dokimos.browser.monitors import Monitor
from dokimos.browser.snapshot import RejectedReference
from dokimos.browser.snapshot import Snapshot as View
from dokimos.core.config import FieldRule, WorkspaceConfig, load_config
from dokimos.core.models import Act, MacroStep, Outcome, Snapshot, StepResult, opt_str
from dokimos.core.run_events import Batch, Live
from dokimos.core.sanitize import fence, mask
from dokimos.store import navigation as nav

UNVERIFIED_401 = "Sign-in verification inconclusive. Check sign-in and reset before continuing. Never replay."
LOCAL_401 = "HTTP 401 interrupted the action. Sign-in verified. Never replay."
SAVED_EXPIRY = "Saved sign-in unverified. Check auth status --live."
TAB_STOP = (
    "Popup request or extra page detected. Browser actions stopped. Document unverified. "
    "An approved reset closes all managed tabs. Never replay."
)


class LivePage:
    """Interact with one already-open Playwright page, owning health, snapshots and passive monitoring."""

    def __init__(
        self,
        cfg: WorkspaceConfig,
        conn: sqlite3.Connection,
        page: Page,
        generations: Iterator[int],
        *,
        expiry_hint: str = SAVED_EXPIRY,
        reset_hint: str | None = None,
        load_cfg: Callable[[], WorkspaceConfig] = load_config,
    ) -> None:
        self.cfg, self.conn, self.page = cfg, conn, page
        self.expiry_hint, self._reset_hint, self._load_cfg = expiry_hint, reset_hint, load_cfg
        self.expired, self._sticky_reset, self._auth_unverified = False, False, False
        self._data_version = None
        self._location: tuple[str, str | None, int] = ("", None, 0)
        page.set_default_timeout(4000)
        page.set_default_navigation_timeout(30000)
        self._view = View(page, generations)
        self._checkpoint = Checkpoint()
        self._monitor = Monitor(page, cfg.app, testing=True)

    def clean_blank(self) -> bool:
        return (
            self.page.url == "about:blank"
            and self.page.context.pages == [self.page]
            and not self._monitor.expired
            and not self._monitor.pending_401
            and not self._monitor.stopped
        )

    def suspend_tab_watch(self) -> AbstractContextManager[None]:
        return self._monitor.paused()

    def drain_background(self, *, clear_snapshot: str | None = None) -> dict[str, int]:
        self._monitor.details = Diagnostics()
        if clear_snapshot is not None:
            self._view.clear_fills()
            self._checkpoint = Checkpoint()
            self._view.clear(clear_snapshot)
            return self._monitor.checkpoint()
        return self._monitor.take_unassigned()

    async def close(self) -> None:
        try:
            await self._view.close()
        finally:
            self._monitor.close()

    def health_error(self, *, check_url: bool = True, check_tab: bool = True) -> str | None:
        if not self.expired and (self._monitor.expired or auth.sign_in_url(self.page.url, self.cfg.app)):
            self.expired = True
            self._monitor.expire("login page")
            self.expiry_hint += f" First signal: {self._monitor.expiry}. Never replay."
        reason = (
            self.expiry_hint
            if self.expired
            else UNVERIFIED_401
            if self._auth_unverified
            else TAB_STOP
            if check_tab and self._monitor.stopped
            else None
        )
        outside_msg = "Outside configured application. Call browser_reset."
        if not reason and (check_url or self._reset_hint):
            closed = self.page.is_closed()
            outside = (
                not closed and self.page.url != "about:blank" and not self.cfg.app.allowed(self.page.url)
            )
            if closed or outside:
                self._sticky_reset = bool(self._reset_hint)
                reason = self._reset_hint or ("Window closed. Call browser_reset." if closed else outside_msg)
            elif self._sticky_reset:
                reason = self._reset_hint
        if reason and reason != outside_msg:
            self._view.clear()
        return reason

    async def _resolve_401(self) -> str | None:
        signal = self._monitor.pending_401
        if not signal or self.expired or self._auth_unverified:
            return None
        try:
            async with asyncio.timeout(35):
                tab = await self._monitor.verification_tab()
                try:
                    status = await auth.verify_page(tab, self.cfg.app)
                finally:
                    await tab.close()
        except (Error, ValueError, TimeoutError):
            status = None
        self._monitor.pending_401 = ""
        if status == "EXPIRED":
            self._monitor.expiry = signal
        elif status != "VALID":
            self._auth_unverified = True
        return self.health_error(check_url=False) or LOCAL_401

    async def _check_page(self, *, check_tab: bool = True) -> None:
        def require_healthy() -> None:
            reason = self.health_error(check_tab=check_tab)
            if reason or self._monitor.pending_401:
                raise ValueError(reason or LOCAL_401)

        require_healthy()
        await self._monitor.watch_windows(self.page)
        await self._view.check_documents()
        require_healthy()

    def _current_location(self) -> tuple[str, str | None, int]:
        if not self.cfg.app.allowed(self.page.url):
            return "", None, 0
        url = mask(urlsplit(self.page.url)._replace(query="", fragment="").geturl())
        version = self.conn.execute("PRAGMA data_version").fetchone()[0]
        if self._location[0] == url and self._data_version == version:
            return self._location
        route, page_id = _navigation.locate(self.conn, url)
        self._data_version = version
        self._location = url, route, page_id
        return self._location

    def _field_rule(self) -> FieldRule | None:
        with suppress(OSError, ValueError):
            return self._load_cfg().field_state
        return None

    async def _capture(self, cmd: Snapshot) -> str:
        intents = []
        if cmd.cursor is None and cmd.find is None:
            intents = [item.intent for item in nav.list_locators(self.conn, self._current_location()[2])]
        return await self._view.capture(cmd, intents, self._field_rule())

    async def execute(self, cmd: Snapshot | Act) -> Outcome:
        self._monitor.phase = "snapshot, no action" if isinstance(cmd, Snapshot) else "batch before actions"
        try:
            if isinstance(cmd, Snapshot):
                if reason := await self._resolve_401():
                    return Outcome(error=reason)
                await self._check_page()
                try:
                    text = await self._capture(cmd)
                except (Error, ValueError):
                    if reason := (await self._resolve_401()) or self.health_error():
                        return Outcome(error=reason)
                    raise
                if reason := (await self._resolve_401()) or self.health_error():
                    return Outcome(error=reason)
                return Outcome(text=text)
            return await record_batch(cmd, self._recorded, checkpoint=self._checkpoint)
        finally:
            self._monitor.phase = "idle, no action started"

    async def _recorded(
        self, cmd: Act, batch: Batch | None, live: Live | None
    ) -> tuple[StepResult, str | None]:
        try:
            return await self._act(cmd, batch, live)
        finally:
            details = self._monitor.details
            self._checkpoint.diagnostics = (tuple(details.rows), details.dropped)
            self._monitor.details = Diagnostics()

    async def _act(self, cmd: Act, batch: Batch | None, live: Live | None) -> tuple[StepResult, str | None]:
        single = len(cmd.steps) == 1 and cmd.steps[0].op == "check"
        requested = self._checkpoint.requested(cmd, batch if single else None)
        reason = self.health_error(check_url=False)
        stale = False
        rejected = not reason
        if batch and batch.checks and self._monitor.activity:
            reason = reason or "Pending activity. Inspect the previous case before proceeding."
        reason = reason or validate_act(cmd)
        if not reason:
            try:
                if live:
                    await _prerequisites.verify_session(self._view, live, self.cfg, self._load_cfg)
                cmd = await self._view.qualify(cmd)
                if all(s.op == "check" for s in cmd.steps):
                    await self._check_page()
                    await locators.check_targets(
                        self._view, self.conn, cmd.steps, 0 if live else self._current_location()[2]
                    )
            except _prerequisites.UnsafeSession as exc:
                return StepResult(False, 0, "", error=str(exc)), "safety"
            except (Error, ValueError) as exc:
                stale = not live and isinstance(exc, RejectedReference) and len(cmd.steps) == 1
                rejected = isinstance(exc, ValueError)
                reason = self.health_error() or (
                    str(exc) if rejected else "Cannot verify references. Take a fresh snapshot."
                )
        if reason:
            counts = self._monitor.take_documents() or None
            result = StepResult(False, 0, "", auth_expired=self.expired, error=reason, evidence=counts)
            safe = rejected and not self.health_error() and not self._monitor.pending_401
            return result, ("stale_preflight" if stale else "preflight") if safe else None
        if cmd.steps[0].op == "field_state":
            return await self._observe(cmd.steps[0]), None
        result, recovery = await self._execute(cmd, batch, live, requested=requested)
        if live and batch and (batch.checks or batch.visit) and (result.ok or result.check_failed is True):
            return await self._confirmed(cmd, batch, live, result)
        return result, recovery

    async def _confirmed(
        self, cmd: Act, batch: Batch, live: Live, result: StepResult
    ) -> tuple[StepResult, str | None]:
        try:
            await self._check_page()
            await _prerequisites.verify_session(self._view, live, self.cfg, self._load_cfg)
            if self._monitor.activity:
                return msgspec.structs.replace(
                    result,
                    ok=False,
                    check_failed=msgspec.UNSET,
                    error="Late activity. Inspect before continuing.",
                ), "safety"
            if batch.visit:
                await _prerequisites.arrival(self._view, self.conn, batch, live, "check")
            else:
                await self._view.validate(cmd.steps)
                await _prerequisites.verify(
                    self._view, live, batch, cmd.steps[-1], self._current_location()[1]
                )
            return result, None
        except (ValueError, Error):
            return msgspec.structs.replace(
                result, ok=False, check_failed=msgspec.UNSET, error="Identity lost at capture. Stop."
            ), "safety"

    async def _control(
        self, step: MacroStep, route: str | None, page_id: int, *, proof: bool
    ) -> tuple[str | None, str | None]:
        if step.op == "check":
            await locators.check(self._view, self.conn, step, page_id, self._checkpoint if proof else None)
            return None, None
        target = await locators.control(self._view, self.conn, step, route, page_id, load_cfg=self._load_cfg)
        await self._check_page()
        val = opt_str(step.value)
        if step.op == "wait":
            await target.element.wait_for(state="visible")
            if proof:
                await self._checkpoint.reveal(self._view, target.element, step)
        elif step.op in ("click", "hover"):
            await getattr(target.element, step.op)()
        elif val is None:
            raise ValueError("This step requires a value.")
        elif step.op == "fill":
            await self._view.fill(target.element, val)
        elif step.op in ("select", "press"):
            await getattr(target.element, "select_option" if step.op == "select" else step.op)(val)
        else:
            raise ValueError("Unknown operation.")
        return target.commit(self.conn)

    async def _observe(self, step: MacroStep) -> StepResult:
        reason = await self._resolve_401()
        counts = None
        if not reason:
            state, _, counts = await self._monitor.run(
                lambda: self._view.observe_field(step.target or "", self._field_rule, check=self._check_page)
            )
            blocked = self.health_error(check_url=False)
            reason = (await self._resolve_401()) or blocked
            if state is not None and not reason:
                return StepResult(True, 1, "", field_state=state, evidence=counts)
            reason = reason or "Field state unknown. Check the private rule and fresh ref."
        return StepResult(False, 0, "", auth_expired=self.expired, error=reason, evidence=counts)

    async def _settle(self, op: str, steps: list[MacroStep], *, last: bool) -> None:
        if op != "wait" and (
            self._monitor.busy
            or op in ("goto", "click", "press", "eval", "hover", "back", "reload")
            or (last and any(step.op != "check" for step in steps))
        ):
            await self._monitor.settle()

    def _timeout_hint(self, step: MacroStep) -> str:
        if step.op in ("goto", "eval"):
            return f"{step.op} timed out. Check readiness."
        root = self._view.describe_root(opt_str(step.scope), step.target)
        return f"Locator timed out in {root}. Check frame, readiness, visibility and active filters."

    async def _screenshot(self, run_id: str, error: str | None, keep: bool) -> str | None:
        with suppress(Error, OSError, ValueError):
            png = await self.page.screenshot()
            if not self._monitor.pending_401 and not self.health_error(check_tab=False):
                if not keep:
                    self._checkpoint.pending = png
                    return None
                return await asyncio.to_thread(save_png, run_id, "fail" if error else "step", png)
        return None

    async def _run_step(
        self, step: MacroStep, route: str | None, page_id: int, values: list[str], proof: bool, visit: bool
    ) -> tuple[str | None, str | None]:
        val, scope = opt_str(step.value), opt_str(step.scope)
        if step.op == "scroll":
            await self._view.scroll(scope)
        elif step.op == "goto":
            await _navigation.goto(self.page, self.cfg, step.target, visit)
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
            await self.page.keyboard.press(val)
        elif step.op == "wait":
            try:
                async with asyncio.timeout(4):
                    return await self._control(step, route, page_id, proof=proof)
            except (BrowserTimeout, TimeoutError) as exc:
                raise _prerequisites.WaitTimeout(self._timeout_hint(step)) from exc
        else:
            return await self._control(step, route, page_id, proof=proof)
        return None, None

    async def _execute(
        self, cmd: Act, batch: Batch | None, live: Live | None, *, requested: bool
    ) -> tuple[StepResult, str | None]:
        self._view.begin_fill_batch(cmd.run_id)
        scrolling = cmd.steps[0].op == "scroll"
        self._view.cancel_cursor()
        completed, cache = 0, []
        values: list[str] = []
        failure = None
        error = path = route = recovery = None
        snap_text: str | msgspec.UnsetType = msgspec.UNSET
        url = ""

        async def prepare(step: MacroStep, route: str | None) -> None:
            if self._checkpoint.sampling and live and batch:
                await _prerequisites.wait_sample(self._view, live, batch)
                await _prerequisites.verify_session(self._view, live, self.cfg, self._load_cfg)
            if completed:
                await self._view.validate([step])
                if live:
                    await _prerequisites.verify_session(self._view, live, self.cfg, self._load_cfg)
            if batch and batch.visit and live:
                await _prerequisites.arrival(self._view, self.conn, batch, live, step.op)
            elif live and batch:
                await _prerequisites.verify(self._view, live, batch, step, route)

        async def run_steps() -> None:
            nonlocal completed, failure, error
            _, route, page_id = self._current_location()
            visit = bool(batch and batch.visit)
            try:
                for position, step in enumerate(cmd.steps, 1):
                    if completed or live:
                        await prepare(step, route)
                    await self._check_page()
                    self._monitor.phase = f"step {position}, action may have run"
                    proof = requested and position == len(cmd.steps)
                    page_id = 0 if live and not visit else page_id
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
            except ValueError as exc:
                error, failure = str(exc), type(exc)
                if failure is locators.CheckFailed and not cmd.burst:
                    await self._settle("check", cmd.steps[:completed], last=True)
            except (BrowserTimeout, TimeoutError):
                error = self._timeout_hint(step)
            except (Error, TypeError) as exc:
                error = (
                    "Invalid selector."
                    if "selector" in str(exc).lower()
                    else "Browser step failed. Take a new snapshot."
                )
            if cmd.burst:
                await self._monitor.settle()
                await self._view.check_documents()
            if interruption := (await self._resolve_401()) or self.health_error(check_url=False):
                error, failure = interruption, None
            await capture()

        async def capture() -> None:
            nonlocal url, route, error, failure, snap_text, path, recovery
            if failure is _prerequisites.UnsafeSession:
                return
            self._monitor.phase = f"evidence after {completed} completed steps"
            url, route, _ = self._current_location()
            sampling = self._checkpoint.sampling
            if live and batch and (sampling or (live.prepare and not error)):
                try:
                    await _prerequisites.verify_session(self._view, live, self.cfg, self._load_cfg)
                    step = cmd.steps[0] if not error or failure is locators.CheckFailed else None
                    await _prerequisites.confirm(self._view, live, batch, step, route)
                except _prerequisites.UnsafeSession as exc:
                    failure, error = type(exc), str(exc)
                    return
                except ValueError as exc:
                    error, failure = (
                        (str(exc), type(exc))
                        if sampling
                        else ("Preparation result uncertain. Never replay.", None)
                    )
            self._view.discovery.dirty |= bool(
                batch and any(s.op not in ("wait", "check", "field_state") for s in cmd.steps)
            )
            if (cmd.snapshot or scrolling) and not error and not self._monitor.stopped:
                with suppress(Error, ValueError):
                    request = Snapshot(cmd.scope, find=cmd.find, snapshot_id=cmd.snapshot_id)
                    snap_text = await self._capture(request)
                if snap_text is msgspec.UNSET:
                    error = "Snapshot interrupted. Take a fresh snapshot. Never replay the action."
            changed = requested and await self._checkpoint.changed(cmd, batch, self._view)
            take = cmd.screenshot or error or changed or (requested and self._monitor.activity)
            if (take or sampling) and url and not self.health_error(check_tab=False):
                path = await self._screenshot(cmd.run_id, error, bool(take))
                if not path and not error and not self._checkpoint.pending:
                    error = "Cannot save the screenshot. Check the local run folder."

            if not await self._checkpoint.verified():
                recovery = "cropped" if not error else None
                failure = None
                error = error or "Checkpoint cropped or obscured. For cells, check the row. Never replay."

        _, errors, counts = await self._monitor.run(run_steps)
        if self.page.is_closed():
            self._view.clear()
        if post := (await self._resolve_401()) or self.health_error(check_url=False):
            error = post
            failure = None
            snap_text = msgspec.UNSET
        result = StepResult(
            ok=not error,
            steps_completed=completed,
            current_url=url,
            matched_route=route,
            healed_locators=tuple(name for _, state, name in cache if state == "healed"),
            errors_observed=errors,
            screenshot_path=None if self.expired else path,
            auth_expired=self.expired,
            error=error,
            eval_results=tuple(values),
            evidence=counts,
            cache=tuple(cache),
            snapshot=snap_text,
            check_failed=failure is locators.CheckFailed or msgspec.UNSET,
            query_keys=query_keys(self.page.url, self.cfg) if url and not self.expired else msgspec.UNSET,
        )
        if failure is _prerequisites.WaitTimeout:
            recovery = "wait_timeout"
        if failure in (_prerequisites.UnsafeSession, _prerequisites.Unavailable):
            return result, "safety" if failure is _prerequisites.UnsafeSession else "prerequisite"
        return result, recovery if path and not post else None
