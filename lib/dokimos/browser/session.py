"""Lifecycle-agnostic live page interaction and unified local/shared browser seam."""

from __future__ import annotations

import asyncio
import re
import sqlite3
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, AsyncExitStack, suppress
from itertools import count
from pathlib import Path
from secrets import randbits
from typing import TYPE_CHECKING, Protocol
from urllib.parse import urljoin, urlsplit

import msgspec
from playwright.async_api import BrowserContext, CDPSession, Error, Page
from playwright.async_api import TimeoutError as BrowserTimeout

from dokimos.browser import auth, locators
from dokimos.browser.monitors import Monitor
from dokimos.browser.snapshot import Snapshot as View
from dokimos.core.config import FieldRule, WorkspaceConfig, load_config
from dokimos.core.models import Act, Command, MacroStep, Outcome, Reset, Snapshot, StepResult
from dokimos.core.sanitize import fence, mask
from dokimos.store import db
from dokimos.store import navigation as nav
from dokimos.store.findings import normalize_route

if TYPE_CHECKING:
    from dokimos.browser.shared import Reply, Request

SAVED_EXPIRY = "Saved sign-in unverified. Check auth status --live with permission."
SAVED_WRITE_QUIET = 0.1
SAVED_WRITE_DRAIN = 8.0
SAVED_WRITE_GRACE = 0.3
RESET_FAILED = "Reset failed. Get approval before retrying browser_reset."
TEMP_EXPIRY = "Temporary browser. Check saved sign-in."
SETUP = "Run /dokimos:setup and check .dokimos/config.toml."
CONNECTION_ERROR = "Run /dokimos:setup to check the browser connection."
TAB_STOP = (
    "Popup request or extra page detected. Browser actions stopped. Document unverified. "
    "An approved reset closes all managed tabs. Never replay."
)


class BrowserPort(Protocol):
    async def execute(self, command: Command) -> Outcome: ...
    async def close(self) -> None: ...


class SharedTransport(Protocol):
    @property
    def lost(self) -> bool: ...
    async def call(self, request: Request) -> Reply: ...
    def close(self) -> None: ...


async def _drain_storage(context: BrowserContext, tabs: list[Page]) -> None:
    # localStorage writes stream to Chromium's Storage Service after JS returns.
    # Wait until DOMStorage observer events go quiet so closing tabs never cuts off in-flight writes.
    sessions: list[CDPSession] = []
    last = time.monotonic()

    def touch(_: object) -> None:
        nonlocal last
        last = time.monotonic()

    try:
        for tab in tabs:
            if tab.is_closed():
                continue
            for frame in tab.frames:
                if not frame.url.startswith(("http://", "https://")):
                    continue
                with suppress(Error):
                    cdp = await context.new_cdp_session(frame)
                    sessions.append(cdp)
                    for event in (
                        "DOMStorage.domStorageItemAdded",
                        "DOMStorage.domStorageItemUpdated",
                        "DOMStorage.domStorageItemRemoved",
                        "DOMStorage.domStorageItemsCleared",
                    ):
                        cdp.on(event, touch)
                    await cdp.send("DOMStorage.enable")
        if not sessions:
            return
        last = time.monotonic()
        while (gap := SAVED_WRITE_QUIET - (time.monotonic() - last)) > 0:
            await asyncio.sleep(gap)
    finally:
        with suppress(Error, TimeoutError):
            async with asyncio.timeout(1):
                for cdp in sessions:
                    with suppress(Error):
                        await cdp.detach()


async def _finish_saved_writes(context: BrowserContext) -> None:
    tabs = context.pages
    with suppress(Error, TimeoutError):
        async with asyncio.timeout(SAVED_WRITE_DRAIN):
            await _drain_storage(context, tabs)
    # Closing the last tab for an origin requests a commit. Keep Chrome alive for it.
    with suppress(Error, TimeoutError):
        async with asyncio.timeout(3):
            await context.new_page()
            for tab in tabs:
                await tab.close()
    # shortcut: Chrome gives no disk-commit signal, use a flush if one becomes available.
    await asyncio.sleep(SAVED_WRITE_GRACE)


def _save_png(run_id: str, prefix: str, png: bytes) -> str:
    runs = Path(".dokimos/runs")
    folder = runs / run_id
    for directory in (runs, folder):
        directory.mkdir(mode=0o700, exist_ok=True)
        if directory.is_symlink():
            raise ValueError("Unsafe screenshot folder.")
    with tempfile.NamedTemporaryFile(
        dir=folder, prefix=f"{prefix}-{db.now_ms()}-", suffix=".png", delete=False
    ) as stream:
        stream.write(png)
        return str(folder / Path(stream.name).name)


def _validate_batch(cmd: Act) -> str | None:
    if not 1 <= len(cmd.steps) <= 20 or not re.fullmatch(r"[a-zA-Z0-9][\w.-]{0,79}", cmd.run_id):
        raise ValueError("Use 1 to 20 steps and a simple run ID.")
    if any(step.op == "field_state" for step in cmd.steps):
        step = cmd.steps[0]
        if (
            len(cmd.steps) != 1
            or not step.target
            or cmd.screenshot
            or step != MacroStep("field_state", step.target)
        ):
            return "Use field_state alone with only a target ref and no screenshot."
        return None
    for step in cmd.steps:
        blank = not (step.target or "").strip()
        if step.op == "goto" and (blank or step.scope is not None or step.value is not None):
            return "Put goto URL in target. Omit scope and value."
        if blank:
            if step.op == "wait":
                return "Give wait a visible target like text:Details."
            if step.op == "press" and step.scope is not None:
                return "Scoped press needs a target and a key in value."
    return None


class LivePage:
    """Interact with one already-open Playwright page without owning browser lifecycle."""

    def __init__(
        self,
        cfg: WorkspaceConfig,
        conn: sqlite3.Connection,
        page: Page,
        generations: Iterator[int],
        *,
        expiry_hint: str = SAVED_EXPIRY,
        load_cfg: Callable[[], WorkspaceConfig] = load_config,
    ) -> None:
        self.cfg = cfg
        self.conn = conn
        self.page = page
        self.expiry_hint = expiry_hint
        self._load_cfg = load_cfg
        self.expired = False
        self._location: tuple[str, str | None, int] = ("", None, 0)
        page.set_default_timeout(4000)
        page.set_default_navigation_timeout(30000)
        self._view = View(page, generations)
        self._monitor = Monitor(page, cfg.app, testing=True)

    @property
    def stopped(self) -> bool:
        return self._monitor.stopped

    @property
    def is_closed(self) -> bool:
        return self.page.is_closed()

    @property
    def outside_app(self) -> bool:
        return self.page.url != "about:blank" and not self.cfg.app.allowed(self.page.url)

    def check_expiry(self) -> bool:
        if self._monitor.expired or self.cfg.app.signing_in(self.page.url):
            self.expired = True
        return self.expired

    def clear_snapshot(self, reason: str = "frame navigated") -> None:
        self._view.clear(reason)

    def checkpoint(self, reason: str = "client or operation changed") -> dict[str, int]:
        self._view.clear(reason)
        return self._monitor.checkpoint()

    def paused(self) -> AbstractContextManager[None]:
        return self._monitor.paused()

    def take_documents(self) -> dict[str, int]:
        return self._monitor.take_documents()

    def take_unassigned(self) -> dict[str, int]:
        return self._monitor.take_unassigned()

    async def close(self) -> None:
        try:
            await self._view.close()
        finally:
            self._monitor.close()

    def _blocked_reason(self) -> str | None:
        if self.expired:
            return self.expiry_hint
        return TAB_STOP if self._monitor.stopped else None

    def _single_page(self) -> None:
        if self._monitor.stopped:
            raise ValueError(TAB_STOP)

    async def _check_page(self) -> None:
        if self.check_expiry() or self.page.is_closed():
            self._view.clear()
            raise ValueError(self.expiry_hint if self.expired else "Window closed. Call browser_reset.")
        if self.outside_app:
            raise ValueError("Outside configured application. Call browser_reset.")
        await self._monitor.watch_windows(self.page)

    def _current_location(self) -> tuple[str, str | None, int]:
        if not self.cfg.app.allowed(self.page.url):
            return "", None, 0
        url = mask(urlsplit(self.page.url)._replace(query="", fragment="").geturl())
        if self._location[0] == url:
            return self._location
        route = normalize_route(url)
        with db.write(self.conn):
            page_id = nav.ensure_page(self.conn, route)
            nav.learn_route_sample(self.conn, route, url, "browser")
        self._location = url, route, page_id
        return self._location

    def _capture_rule(self) -> FieldRule | None:
        try:
            return self._load_cfg().field_state
        except (OSError, ValueError):
            return None

    async def snapshot(self, cmd: Snapshot) -> str:
        if reason := self._blocked_reason():
            raise ValueError(reason)
        self._single_page()
        await self._check_page()
        intents = []
        if cmd.cursor is None and cmd.find is None:
            intents = [item.intent for item in nav.list_locators(self.conn, self._current_location()[2])]
        text = await self._view.capture(
            intents, cmd.scope, cmd.max_lines, cmd.cursor, cmd.find, rule=self._capture_rule()
        )
        self._single_page()
        return text

    async def _control(self, step: MacroStep, page_id: int) -> tuple[MacroStep, str | None]:
        target = step.target or ""
        ref = self._view.has_ref(target)
        cached = None if ref or ":" in target else nav.get_locator(self.conn, page_id, target)
        element, anchor = await locators.control(self._view, step, self._location, cached)
        self._single_page()
        if step.save_as and not anchor:
            raise ValueError("No stable anchor for this control.")
        if step.op == "wait":
            await element.wait_for(state="visible")
        elif step.op == "click":
            await element.click()
        elif step.value is None:
            raise ValueError("This step requires a value.")
        elif step.op == "fill":
            await element.fill(step.value)
        elif step.op == "select":
            await element.select_option(step.value)
        elif step.op == "press":
            await element.press(step.value)
        else:
            raise ValueError("Unknown operation.")
        if not (anchor or cached):
            return step, None
        with db.write(self.conn):
            if cached:
                # A different connection may have changed the identity during the browser action.
                if nav.get_locator(self.conn, page_id, target) != cached:
                    return step, "unknown"
                if not nav.record_hit(self.conn, page_id, target):
                    return step, "unknown"
                outcome = "reused"
            if anchor and cached and anchor != cached:
                nav.record_heal(
                    self.conn, anchor, a11y_regressed=bool(cached.aria_name and not anchor.aria_name)
                )
                outcome = "healed"
            elif anchor and not cached:
                nav.upsert_locator(self.conn, anchor)
                outcome = "stored"
        if anchor:
            step = msgspec.structs.replace(step, target=anchor.intent, save_as=None)
        return step, outcome

    async def _observe(self, step: MacroStep) -> StepResult:
        async def check() -> None:
            await self._check_page()
            self._single_page()

        with self._monitor.batch():
            state = await self._view.observe_field(
                step.target or "", lambda: self._load_cfg().field_state, check=check
            )
            _, counts = self._monitor.drain()
        if state is None:
            reason = self._blocked_reason() or "Field state unknown. Check the private rule and fresh ref."
            return StepResult(False, 0, "", auth_expired=self.expired, error=reason, evidence=counts)
        return StepResult(True, 1, "", field_state=state, evidence=counts)

    async def act(self, cmd: Act) -> StepResult:
        if reason := self._blocked_reason() or _validate_batch(cmd):
            events = self._monitor.take_documents()
            return StepResult(False, 0, "", auth_expired=self.expired, error=reason, evidence=events or None)
        if cmd.steps[0].op == "field_state":
            return await self._observe(cmd.steps[0])
        with self._monitor.batch():
            return await self._execute(cmd)

    async def _execute(self, cmd: Act) -> StepResult:
        self._view.cancel_cursor()
        completed = 0
        healed: list[str] = []
        cache: list[tuple[int, str]] = []
        values: list[str] = []
        error = path = None
        url, route, page_id = self._current_location()
        step = cmd.steps[0]
        try:
            for position, step in enumerate(cmd.steps, 1):
                await self._check_page()
                self._single_page()
                if step.op == "goto":
                    dest = urljoin(url or self.cfg.app.base_url, step.target or "")
                    if not step.target or not self.cfg.app.allowed(dest):
                        raise ValueError("Navigation blocked. Use a configured application URL.")
                    await self.page.goto(dest, wait_until="domcontentloaded")
                elif step.op == "eval":
                    script = step.value or step.target
                    if not script:
                        raise ValueError("Provide a script.")
                    async with asyncio.timeout(5):
                        result = await self._view.root(step.scope).evaluate(script)
                    values.append(fence(msgspec.json.encode(result).decode(), 10, 1000))
                elif step.op == "press" and not step.target and step.value:
                    await self.page.keyboard.press(step.value)
                else:
                    async with asyncio.timeout(4 if step.op == "wait" else None):
                        step, outcome = await self._control(step, page_id)
                    if outcome:
                        cache.append((position, outcome))
                        if outcome == "healed" and step.target:
                            healed.append(step.target)
                if step.op != "wait":
                    await self._monitor.settle()
                await self._check_page()
                url, route, page_id = self._current_location()
                completed += 1
                self._single_page()
        except ValueError as exc:
            error = str(exc)
        except (BrowserTimeout, TimeoutError):
            if step.op in ("goto", "eval"):
                error = f"{step.op} timed out. Check readiness."
            else:
                root = self._view.describe_root(step.scope, step.target)
                error = f"Locator timed out in {root}. Check frame, readiness, visibility and active filters."
        except (Error, TypeError) as exc:
            error = (
                "Invalid selector."
                if "selector" in str(exc).lower()
                else "Browser step failed. Take a new snapshot."
            )
        expired = self.check_expiry()
        if expired:
            error = self.expiry_hint
        url, route, _ = self._current_location()
        if (cmd.screenshot or error) and url and not expired:
            with suppress(Error, OSError, ValueError):
                fields = "input, textarea, [contenteditable], [autocomplete]"
                png = await self.page.screenshot(mask=[frame.locator(fields) for frame in self.page.frames])
                path = await asyncio.to_thread(_save_png, cmd.run_id, "fail" if error else "step", png)
            if not path and not error:
                error = "Cannot save the screenshot. Check the local run folder."
        if expired or self.page.is_closed():
            self._view.clear()
        errors, counts = self._monitor.drain()
        if self._monitor.stopped and not expired:
            error = TAB_STOP
        return StepResult(
            ok=not error,
            steps_completed=completed,
            current_url=url,
            matched_route=route,
            healed_locators=tuple(healed),
            errors_observed=errors,
            screenshot_path=path,
            auth_expired=expired,
            error=error,
            eval_results=tuple(values),
            evidence=counts,
            cache=tuple(cache),
        )


def _default_shared(cfg: WorkspaceConfig, build: str) -> SharedTransport:
    from dokimos.browser.shared import Client

    return Client(cfg, build)


class Browser:
    """Unified BrowserPort managing local browser lifecycle and shared-owner routing."""

    def __init__(
        self,
        database: Path,
        build: str = "",
        *,
        load_cfg: Callable[[], WorkspaceConfig] = load_config,
        make_shared: Callable[[WorkspaceConfig, str], SharedTransport] = _default_shared,
    ) -> None:
        self.database = database
        self.build = build
        self._load_cfg = load_cfg
        self._make_shared = make_shared
        self._generations = count(randbits(40) + 1)
        self._conn: sqlite3.Connection | None = None
        self._cfg: WorkspaceConfig | None = None
        self._resources: AsyncExitStack | None = None
        self._live: LivePage | None = None
        self._shared: SharedTransport | None = None
        self._reload_auth = True
        self._expired = False
        self._stopped_reason: str | None = None
        self._reset_error = ""
        self._pending_unassigned: dict[str, int] = {}

    @property
    def live(self) -> LivePage | None:
        return self._live

    async def _close_live(self, *, keep_unassigned: bool = False) -> None:
        if self._live:
            if keep_unassigned:
                for key, value in self._live.take_unassigned().items():
                    self._pending_unassigned[key] = self._pending_unassigned.get(key, 0) + value
            else:
                self._live.take_unassigned()
            self._live = None
        if self._resources:
            stack, self._resources = self._resources, None
            await stack.aclose()

    async def close(self) -> None:
        if self._shared:
            self._shared.close()
            self._shared = None
        try:
            await self._close_live()
        finally:
            if self._conn:
                self._conn.close()
                self._conn = None

    async def _prepare(self, command: Command) -> None:
        if not isinstance(command, Reset) and (self._cfg is not None or self._shared is not None):
            return
        if self._live or self._resources:
            self._reset_error = RESET_FAILED
            await self._close_live(keep_unassigned=True)
        cfg = self._load_cfg()
        if cfg.browser.shared and (not isinstance(command, Reset) or command.reload_auth):
            if self._conn:
                self._conn.close()
                self._conn = None
            self._cfg = None
            if not self._shared or self._shared.lost:
                self._shared = self._make_shared(cfg, self.build)
        else:
            if self._shared:
                self._shared.close()
                self._shared = None
            self._cfg = cfg
            if self._conn is None:
                self._conn = db.connect(self.database)

    async def _open_local(self, reload_auth: bool) -> str:
        assert self._cfg is not None and self._conn is not None  # noqa: S101 - established by _prepare
        self._reset_error = RESET_FAILED
        self._reload_auth = reload_auth
        await self._close_live(keep_unassigned=True)
        self._expired = False
        self._stopped_reason = None
        async with AsyncExitStack() as stack:
            path = stack.enter_context(auth.profile(self._cfg)) if reload_auth else ""
            manager = auth.browser_page(self._cfg, path, self._cfg.browser.headless)
            page = await stack.enter_async_context(manager)
            live = LivePage(
                self._cfg,
                self._conn,
                page,
                self._generations,
                expiry_hint=SAVED_EXPIRY if reload_auth else TEMP_EXPIRY,
                load_cfg=self._load_cfg,
            )
            if reload_auth:
                stack.push_async_callback(_finish_saved_writes, page.context)
            stack.push_async_callback(live.close)
            self._live = live
            self._resources = stack.pop_all()
        self._reset_error = ""
        pending = ""
        if self._pending_unassigned:
            pending = "\n" + " ".join(f"{k}={v}" for k, v in sorted(self._pending_unassigned.items()))
            self._pending_unassigned.clear()
        return pending

    def _local_blocked(self) -> str | None:
        if self._expired:
            return self._stopped_reason or (SAVED_EXPIRY if self._reload_auth else TEMP_EXPIRY)
        if self._reset_error:
            return self._reset_error
        if self._stopped_reason:
            return self._stopped_reason
        if self._live and self._live.stopped:
            return TAB_STOP
        return None

    async def _execute_shared(self, command: Command) -> Outcome:
        from dokimos.browser.shared import Request

        assert self._shared is not None  # noqa: S101 - established by _prepare
        if isinstance(command, Reset):
            self._reset_error = "Shared reset failed. Ask before retrying browser_reset."
        reply = await self._shared.call(Request.tool(command))
        if reply.error:
            return Outcome(error=reply.error)
        self._reset_error = ""
        if isinstance(command, Reset):
            text = f"{self.build}\n{reply.text}" if self.build else reply.text
            return Outcome(text=text)
        if isinstance(command, Snapshot):
            return Outcome(text=reply.text)
        if reply.result is None:
            return Outcome(error=SETUP)
        return Outcome(result=reply.result)

    async def _finish_live_call(self) -> None:
        if self._live and (self._live.expired or self._live.is_closed):
            if self._live.expired:
                self._expired = True
                self._stopped_reason = self._live.expiry_hint
            elif self._live.stopped:
                self._stopped_reason = TAB_STOP
            await self._close_live()

    async def _execute_local(self, command: Command) -> Outcome:
        assert self._cfg is not None  # noqa: S101 - established by _prepare
        if isinstance(command, Reset):
            pending = await self._open_local(command.reload_auth)
            mode = "Saved profile" if command.reload_auth else "Temporary browser without saved sign-in"
            reset = (
                f"Detached from shared mode. {mode} opened."
                if self._cfg.browser.shared
                else f"Closed any prior session on this connection. {mode} opened."
            )
            check = "Verify sign-in and workspace selection before protected actions."
            text = f"{reset} {check}{pending}"
            return Outcome(text=f"{self.build}\n{text}" if self.build else text)
        if isinstance(command, Snapshot):
            if reason := self._local_blocked():
                return Outcome(error=reason)
            if not self._live:
                await self._open_local(self._reload_auth)
            assert self._live is not None  # noqa: S101 - opened above
            try:
                return Outcome(text=await self._live.snapshot(command))
            finally:
                await self._finish_live_call()
        # Act
        if reason := self._local_blocked() or _validate_batch(command):
            events = self._live.take_documents() if self._live else None
            return Outcome(
                result=StepResult(
                    False, 0, "", auth_expired=self._expired, error=reason, evidence=events or None
                )
            )
        if not self._live:
            if command.steps[0].op == "field_state":
                return Outcome(result=StepResult(False, 0, "", error="Field state needs a current snapshot."))
            await self._open_local(self._reload_auth)
        assert self._live is not None  # noqa: S101 - opened above
        try:
            result = await self._live.act(command)
        finally:
            await self._finish_live_call()
        return Outcome(result=result)

    async def execute(self, command: Command) -> Outcome:
        if self._reset_error and not isinstance(command, Reset):
            return Outcome(error=self._reset_error)
        try:
            await self._prepare(command)
        except (OSError, sqlite3.Error, ValueError):
            if self._cfg is not None or self._shared is not None or self._pending_unassigned:
                self._reset_error = SETUP
            return Outcome(error=SETUP)
        try:
            self._reset_error = ""
            if self._shared is not None:
                return await self._execute_shared(command)
            if self._cfg is None:
                return Outcome(error=SETUP)
            return await self._execute_local(command)
        except ValueError as exc:
            return Outcome(error=str(exc))
        except (Error, OSError, sqlite3.Error):
            return Outcome(error=CONNECTION_ERROR)
