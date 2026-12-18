"""Manage one live tab for either the shared or local browser host."""

from __future__ import annotations

import asyncio
import re
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, suppress
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import parse_qsl, urljoin, urlsplit

import msgspec
from playwright.async_api import Error, Page
from playwright.async_api import TimeoutError as BrowserTimeout

from dokimos.browser import auth, locators
from dokimos.browser.monitors import Monitor
from dokimos.browser.snapshot import Snapshot as View
from dokimos.core.config import FieldRule, WorkspaceConfig, load_config
from dokimos.core.models import Act, MacroStep, Outcome, Snapshot, StepResult, opt_str
from dokimos.core.sanitize import fence, mask, private
from dokimos.store import db
from dokimos.store import navigation as nav

UNVERIFIED_401 = "Sign-in verification inconclusive. Check sign-in and reset before continuing. Never replay."
LOCAL_401 = "HTTP 401 interrupted the action. Sign-in verified. Never replay."
SAVED_EXPIRY = "Saved sign-in unverified. Check auth status --live."
TAB_STOP = (
    "Popup request or extra page detected. Browser actions stopped. Document unverified. "
    "An approved reset closes all managed tabs. Never replay."
)


def _save_png(run_id: str, prefix: str, png: bytes) -> str:
    runs = Path(".dokimos/runs")
    folder = runs / run_id
    for directory in (runs, folder):
        directory.mkdir(mode=0o700, exist_ok=True)
        if directory.is_symlink():
            raise ValueError("Unsafe screenshot folder.")
    with NamedTemporaryFile(
        dir=folder, prefix=f"{prefix}-{db.now_ms()}-", suffix=".png", delete=False
    ) as stream:
        stream.write(png)
        return str(folder / Path(stream.name).name)


def validate_act(cmd: Act) -> str | None:
    if not 1 <= len(cmd.steps) <= 20 or not re.fullmatch(r"[a-zA-Z0-9][\w.-]{0,79}", cmd.run_id):
        raise ValueError("Use 1 to 20 steps and a simple run ID.")
    if not cmd.snapshot and (cmd.scope is not None or cmd.find is not None):
        return "Use snapshot=true for find or scope. For actions use steps[i].scope."
    if cmd.burst and any(
        step.op == "eval" or (step.op == "press" and not (step.target or "").strip()) for step in cmd.steps
    ):
        return "Burst requires scoped actions. Omit scripts and unscoped keys."
    if any(step.op == "scroll" for step in cmd.steps):
        step = cmd.steps[0]
        if (
            len(cmd.steps) != 1
            or not step.scope
            or step != MacroStep("scroll", scope=step.scope)
            or cmd.scope is not None
            or cmd.find is not None
        ):
            return "Use scroll alone with only steps[i].scope set to a frame or scrollable subtree ref."
        return None
    if any(step.op == "field_state" for step in cmd.steps):
        step = cmd.steps[0]
        if (
            len(cmd.steps) != 1
            or not step.target
            or cmd.screenshot
            or cmd.snapshot
            or step != MacroStep("field_state", step.target)
        ):
            return "Use field_state alone with only a target ref and no screenshot or snapshot."
        return None
    return _validate_steps(cmd.steps)


def _validate_steps(steps: list[MacroStep]) -> str | None:
    for step in steps:
        blank, scope, val = not (step.target or "").strip(), opt_str(step.scope), opt_str(step.value)
        if step.op == "goto" and (blank or scope is not None or val is not None):
            return "Put goto URL in target. Omit scope and value."
        if step.op in ("back", "reload") and step != MacroStep(step.op):
            return "Use back or reload without target, value, scope or save_as."
        if blank:
            if step.op == "wait":
                return "Give wait a visible target like text:Details."
            if step.op == "press" and scope is not None:
                return "Scoped press needs a target and a key in value."
    return None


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
        if clear_snapshot is not None:
            self._view.clear_fills()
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
        status = None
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
        if reason := self.health_error(check_tab=check_tab):
            raise ValueError(reason)
        if self._monitor.pending_401:
            raise ValueError(LOCAL_401)
        await self._monitor.watch_windows(self.page)
        await self._view.check_documents()
        if reason := self.health_error(check_tab=check_tab):
            raise ValueError(reason)
        if self._monitor.pending_401:
            raise ValueError(LOCAL_401)

    def _current_location(self) -> tuple[str, str | None, int]:
        if not self.cfg.app.allowed(self.page.url):
            return "", None, 0
        url = mask(urlsplit(self.page.url)._replace(query="", fragment="").geturl())
        version = self.conn.execute("PRAGMA data_version").fetchone()[0]
        if self._location[0] == url and self._data_version == version:
            return self._location
        route = nav.mapped_route(self.conn, url)
        if route is None:
            return url, None, 0
        row = self.conn.execute("SELECT page_id FROM pages WHERE route_pattern=?", (route,)).fetchone()
        try:
            with db.write(self.conn, busy_ms=100):
                page_id = int(row[0]) if row else nav.ensure_page(self.conn, route)
                nav.learn_route_sample(self.conn, route, url, "browser")
        except sqlite3.Error as exc:
            if not db.busy(exc):
                raise
            if not row:
                return url, route, 0
            page_id = int(row[0])
        self._data_version = version
        self._location = url, route, page_id
        return self._location

    def _capture_rule(self) -> FieldRule | None:
        try:
            return self._load_cfg().field_state
        except (OSError, ValueError):
            return None

    async def _capture(self, cmd: Snapshot | Act) -> str:
        cursor = cmd.cursor if isinstance(cmd, Snapshot) else None
        limit = cmd.max_lines if isinstance(cmd, Snapshot) else 55
        intents = []
        if cursor is None and cmd.find is None:
            intents = [item.intent for item in nav.list_locators(self.conn, self._current_location()[2])]
        return await self._view.capture(
            intents,
            cmd.scope,
            limit,
            cursor,
            cmd.find,
            rule=self._capture_rule(),
            snapshot_id=cmd.snapshot_id,
        )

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
            return await self._act(cmd)
        finally:
            self._monitor.phase = "idle, no action started"

    async def _act(self, cmd: Act) -> Outcome:
        reason = self.health_error(check_url=False) or validate_act(cmd)
        if not reason:
            try:
                cmd = await self._view.qualify(cmd)
            except (Error, ValueError) as exc:
                reason = self.health_error() or (
                    str(exc)
                    if isinstance(exc, ValueError)
                    else "Cannot verify references. Take a fresh snapshot."
                )
        if reason:
            return Outcome(
                result=StepResult(
                    False,
                    0,
                    "",
                    auth_expired=self.expired,
                    error=reason,
                    evidence=self._monitor.take_documents() or None,
                )
            )
        if cmd.steps[0].op == "field_state":
            if reason := await self._resolve_401():
                return Outcome(result=StepResult(False, 0, "", auth_expired=self.expired, error=reason))
            result = await self._observe(cmd.steps[0])
            if reason := await self._resolve_401():
                result = StepResult(
                    False, 0, "", auth_expired=self.expired, error=reason, evidence=result.evidence
                )
            return Outcome(result=result)
        return Outcome(result=await self._execute(cmd))

    async def _scroll(self, scope: str | None) -> None:
        if self._view.scrolls >= 5:
            raise ValueError("Five-scroll limit reached. Report remaining rows as unknown.")
        root = self._view.root(scope, allow_iframe_owner=False)
        moved = await root.evaluate("""el => {
            const frame = el === document.body;
            const box = frame ? document.scrollingElement : el;
            if (!box || (!frame && !['auto','scroll'].includes(getComputedStyle(box).overflowY)))
                return false;
            const prior = box.scrollTop;
            box.scrollBy({top: box.clientHeight, behavior: 'instant'});
            return box.scrollTop > prior;
        }""")
        if not moved:
            raise ValueError("No scroll movement. Check the region or end of content.")
        self._view.scrolls += 1
        self._view.clear("scrolled")

    async def _control(
        self, step: MacroStep, route: str | None, page_id: int
    ) -> tuple[str | None, str | None]:
        if step.op == "scroll":
            await self._scroll(opt_str(step.scope))
            return None, None
        if step.op == "check":
            await locators.check(self._view, self.conn, step, page_id)
            return None, None
        target = await locators.control(self._view, self.conn, step, route, page_id, load_cfg=self._load_cfg)
        if reason := self.health_error():
            raise ValueError(reason)
        if self._monitor.pending_401:
            raise ValueError(LOCAL_401)
        val = opt_str(step.value)
        if step.op == "wait":
            await target.element.wait_for(state="visible")
        elif step.op == "click":
            await target.element.click()
        elif step.op == "hover":
            await target.element.hover()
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
        state, _, counts = await self._monitor.run(
            lambda: self._view.observe_field(
                step.target or "", lambda: self._load_cfg().field_state, check=self._check_page
            )
        )
        if state is None:
            reason = (
                self.health_error(check_url=False)
                or "Field state unknown. Check the private rule and fresh ref."
            )
            return StepResult(False, 0, "", auth_expired=self.expired, error=reason, evidence=counts)
        if blocked := self.health_error(check_url=False):
            return StepResult(False, 0, "", auth_expired=self.expired, error=blocked, evidence=counts)
        return StepResult(True, 1, "", field_state=state, evidence=counts)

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

    async def _screenshot(self, run_id: str, error: str | None) -> str | None:
        with suppress(Error, OSError, ValueError):
            fields = "input, textarea, [contenteditable], [autocomplete]"
            masks = [frame.locator(fields) for frame in self.page.frames]
            png = await self.page.screenshot(mask=masks)
            if not self._monitor.pending_401 and not self.health_error(check_tab=False):
                return await asyncio.to_thread(_save_png, run_id, "fail" if error else "step", png)
        return None

    async def _history_action(self, op: str) -> None:
        destination = self.page.url
        if op == "back":
            cdp = await self.page.context.new_cdp_session(self.page)
            try:
                history = await cdp.send("Page.getNavigationHistory", timeout=4000)
            finally:
                await cdp.detach()
            index = history["currentIndex"]
            destination = history["entries"][index - 1]["url"] if index else ""
        if not self.cfg.app.allowed(destination):
            raise ValueError("Navigation blocked. Destination must be inside the configured application.")
        await self._check_page()
        if op == "back":
            await self.page.go_back(wait_until="domcontentloaded")
        else:
            await self.page.reload(wait_until="domcontentloaded")

    def _query_keys(self) -> tuple[str, ...] | msgspec.UnsetType:
        if not self.cfg.app.allowed(self.page.url):
            return msgspec.UNSET
        query = urlsplit(self.page.url).query
        if len(query) > 8192:
            return msgspec.UNSET
        keys = {
            key
            for key, _ in parse_qsl(query, keep_blank_values=True)
            if re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,49}", key) and not private(key) and mask(key) == key
        }
        return tuple(sorted(keys)) or msgspec.UNSET

    async def _execute(self, cmd: Act) -> StepResult:
        self._view.begin_fill_batch(cmd.run_id)
        scrolling = cmd.steps[0].op == "scroll"
        self._view.cancel_cursor()
        completed, healed, cache, values = 0, [], [], []
        check_failed = False
        error = path = route = None
        snap_text: str | msgspec.UnsetType = msgspec.UNSET
        url = ""

        async def run_steps() -> None:
            nonlocal completed, check_failed, error, path, url, route, snap_text
            url, route, page_id = self._current_location()
            try:
                for position, step in enumerate(cmd.steps, 1):
                    if completed:
                        await self._view.validate([step])
                    await self._check_page()
                    self._monitor.phase = f"step {position}, action may have run"
                    val, scope = opt_str(step.value), opt_str(step.scope)
                    if step.op == "goto":
                        dest = urljoin(url or self.cfg.app.base_url, step.target or "")
                        if not step.target or not self.cfg.app.allowed(dest):
                            raise ValueError("Navigation blocked. Use a configured application URL.")
                        await self.page.goto(dest, wait_until="domcontentloaded")
                    elif step.op in ("back", "reload"):
                        await self._history_action(step.op)
                    elif step.op == "eval":
                        script = val or step.target
                        if not script:
                            raise ValueError("Provide a script.")
                        async with asyncio.timeout(5):
                            result = await self._view.root(scope).evaluate(script)
                        values.append(fence(msgspec.json.encode(result).decode(), 10, 1000))
                    elif step.op == "press" and not step.target and val:
                        await self.page.keyboard.press(val)
                    else:
                        async with asyncio.timeout(4 if step.op == "wait" else None):
                            outcome, intent = await self._control(step, route, page_id)
                        if outcome and intent:
                            cache.append((position, outcome, mask(intent)))
                            if outcome == "healed":
                                healed.append(intent)
                    if not cmd.burst:
                        await self._settle(step.op, cmd.steps, last=position == len(cmd.steps))
                    await self._check_page(check_tab=False)
                    url, route, page_id = self._current_location()
                    completed += 1
                    if self._monitor.stopped:
                        raise ValueError(TAB_STOP)
            except ValueError as exc:
                error = str(exc)
                check_failed = isinstance(exc, locators.CheckFailed)
                if check_failed and not cmd.burst:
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
            error = (
                (await self._resolve_401()) or self.health_error(check_url=False, check_tab=False) or error
            )
            self._monitor.phase = f"evidence after {completed} completed steps"
            url, route, page_id = self._current_location()
            if (cmd.snapshot or scrolling) and not error and not self._monitor.stopped:
                with suppress(Error, ValueError):
                    snap_text = await self._capture(cmd)
                if scrolling and snap_text is msgspec.UNSET:
                    error = "Scroll snapshot interrupted. Take a fresh snapshot. Never replay."
            if (cmd.screenshot or error) and url and not self.health_error(check_tab=False):
                path = await self._screenshot(cmd.run_id, error)
                if not path and not error:
                    error = "Cannot save the screenshot. Check the local run folder."
            if self.expired or self.page.is_closed():
                self._view.clear()

        _, errors, counts = await self._monitor.run(run_steps)
        if post := (await self._resolve_401()) or self.health_error(check_url=False):
            error = post
            check_failed = False
            snap_text = msgspec.UNSET
        return StepResult(
            ok=not error,
            steps_completed=completed,
            current_url=url,
            matched_route=route,
            healed_locators=tuple(healed),
            errors_observed=errors,
            screenshot_path=None if self.expired else path,
            auth_expired=self.expired,
            error=error,
            eval_results=tuple(values),
            evidence=counts,
            cache=tuple(cache),
            snapshot=snap_text,
            check_failed=check_failed or msgspec.UNSET,
            query_keys=self._query_keys() if url and not self.expired else msgspec.UNSET,
        )
