"""Keep one browser session per connection and route commands cleanly across local or shared modes."""

from __future__ import annotations

import asyncio
import re
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, AsyncExitStack, suppress
from itertools import count
from pathlib import Path
from secrets import randbits
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING, Literal, Protocol
from urllib.parse import urljoin, urlsplit

import msgspec
from playwright.async_api import Error, Page
from playwright.async_api import TimeoutError as BrowserTimeout

from dokimos.browser import auth, locators
from dokimos.browser.monitors import Monitor
from dokimos.browser.snapshot import Snapshot as View
from dokimos.browser.snapshot import qualify
from dokimos.core.config import FieldRule, WorkspaceConfig, load_config
from dokimos.core.endpoints import normalize_route
from dokimos.core.models import Act, Command, MacroStep, Outcome, Reset, Snapshot, StepResult, opt_str
from dokimos.core.sanitize import fence, mask
from dokimos.store import db
from dokimos.store import navigation as nav

if TYPE_CHECKING:
    from dokimos.browser.shared import Reply, Request

SAVED_EXPIRY = "Saved sign-in unverified. Check auth status --live."
RESET_FAILED = "Reset failed. Get approval before retrying browser_reset."
TEMP_EXPIRY = "Temporary browser. Check saved sign-in."
CONNECTION_ERROR = "Run /dokimos:setup to check the browser connection."
TAB_STOP = (
    "Popup request or extra page detected. Browser actions stopped. Document unverified. "
    "An approved reset closes all managed tabs. Never replay."
)


PageState = Literal["none", "blank", "open", "unknown"]


class BrowserPort(Protocol):
    async def execute(self, command: Command) -> Outcome: ...

    def page_state(self) -> PageState: ...

    async def close(self) -> None: ...


class SharedTransport(Protocol):
    lost: bool

    async def call(self, request: Request) -> Reply: ...

    def close(self) -> None: ...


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
    for step in cmd.steps:
        blank, scope, val = not (step.target or "").strip(), opt_str(step.scope), opt_str(step.value)
        if step.op == "goto" and (blank or scope is not None or val is not None):
            return "Put goto URL in target. Omit scope and value."
        if blank:
            if step.op == "wait":
                return "Give wait a visible target like text:Details."
            if step.op == "press" and scope is not None:
                return "Scoped press needs a target and a key in value."
    return None


def _qualified(cmd: Act) -> Act:
    steps = [
        msgspec.structs.replace(
            step,
            target=step.target if step.op in ("goto", "eval") else qualify(step.target, cmd.snapshot_id),
            scope=qualify(scope, cmd.snapshot_id) if isinstance(scope := step.scope, str) else scope,
        )
        for step in cmd.steps
    ]
    return msgspec.structs.replace(cmd, steps=steps)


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
        self.expired, self._sticky_reset = False, False
        self._location: tuple[str, str | None, int] = ("", None, 0)
        page.set_default_timeout(4000)
        page.set_default_navigation_timeout(30000)
        self._view = View(page, generations)
        self._monitor = Monitor(page, cfg.app, testing=True)

    def suspend_tab_watch(self) -> AbstractContextManager[None]:
        return self._monitor.paused()

    def drain_background(self, *, clear_snapshot: str | None = None) -> dict[str, int]:
        if clear_snapshot is not None:
            self._view.clear(clear_snapshot)
            return self._monitor.checkpoint()
        return self._monitor.take_unassigned()

    async def close(self) -> None:
        try:
            await self._view.close()
        finally:
            self._monitor.close()

    def health_error(self, *, check_url: bool = True, check_tab: bool = True) -> str | None:
        if self._monitor.expired or self.cfg.app.signing_in(self.page.url):
            self.expired = True
        reason = (
            self.expiry_hint if self.expired else TAB_STOP if (check_tab and self._monitor.stopped) else None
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

    async def _check_page(self, *, check_tab: bool = True) -> None:
        if reason := self.health_error(check_tab=check_tab):
            raise ValueError(reason)
        await self._monitor.watch_windows(self.page)

    def _current_location(self) -> tuple[str, str | None, int]:
        if not self.cfg.app.allowed(self.page.url):
            return "", None, 0
        url = mask(urlsplit(self.page.url)._replace(query="", fragment="").geturl())
        if self._location[0] == url:
            return self._location
        route = normalize_route(url)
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
        self._location = url, route, page_id
        return self._location

    def _capture_rule(self) -> FieldRule | None:
        try:
            return self._load_cfg().field_state
        except (OSError, ValueError):
            return None

    async def execute(self, cmd: Snapshot | Act) -> Outcome:
        if isinstance(cmd, Snapshot):
            await self._check_page()
            intents = []
            if cmd.cursor is None and cmd.find is None:
                intents = [item.intent for item in nav.list_locators(self.conn, self._current_location()[2])]
            # A cursor already names its snapshot, so snapshot_id is ignored and the cursor rules apply.
            scope = cmd.scope if cmd.cursor is not None else qualify(cmd.scope, cmd.snapshot_id)
            text = await self._view.capture(
                intents, scope, cmd.max_lines, cmd.cursor, cmd.find, rule=self._capture_rule()
            )
            if reason := self.health_error():
                return Outcome(error=reason)
            return Outcome(text=text)
        reason = self.health_error(check_url=False) or validate_act(cmd)
        if not reason:
            try:
                if (qualified := _qualified(cmd)) != cmd and cmd.snapshot_id:
                    self._view.require_current(cmd.snapshot_id)
                cmd = qualified
            except ValueError as exc:
                reason = str(exc)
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
            return Outcome(result=await self._observe(cmd.steps[0]))
        return Outcome(result=await self._execute(cmd))

    async def _control(
        self, step: MacroStep, route: str | None, page_id: int
    ) -> tuple[str | None, str | None]:
        target = await locators.control(self._view, self.conn, step, route, page_id, load_cfg=self._load_cfg)
        if self._monitor.stopped:
            raise ValueError(TAB_STOP)
        val = opt_str(step.value)
        if step.op == "wait":
            await target.element.wait_for(state="visible")
        elif step.op == "click":
            await target.element.click()
        elif val is None:
            raise ValueError("This step requires a value.")
        elif step.op in ("fill", "select", "press"):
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

    async def _execute(self, cmd: Act) -> StepResult:
        self._view.cancel_cursor()
        completed, healed, cache, values = 0, [], [], []
        error = path = route = None
        snap_text: str | msgspec.UnsetType = msgspec.UNSET
        url = ""

        async def run_steps() -> None:
            nonlocal completed, error, path, url, route, snap_text
            url, route, page_id = self._current_location()
            step = cmd.steps[0]
            try:
                for position, step in enumerate(cmd.steps, 1):
                    await self._check_page()
                    val, scope = opt_str(step.value), opt_str(step.scope)
                    if step.op == "goto":
                        dest = urljoin(url or self.cfg.app.base_url, step.target or "")
                        if not step.target or not self.cfg.app.allowed(dest):
                            raise ValueError("Navigation blocked. Use a configured application URL.")
                        await self.page.goto(dest, wait_until="domcontentloaded")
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
                            outcome, healed_intent = await self._control(step, route, page_id)
                        if outcome:
                            cache.append((position, outcome))
                            if healed_intent:
                                healed.append(healed_intent)
                    is_last = position == len(cmd.steps)
                    if step.op != "wait" and (
                        is_last or step.op in ("goto", "click", "press", "eval") or self._monitor.busy
                    ):
                        await self._monitor.settle()
                    await self._check_page(check_tab=False)
                    url, route, page_id = self._current_location()
                    completed += 1
                    if self._monitor.stopped:
                        raise ValueError(TAB_STOP)
            except ValueError as exc:
                error = str(exc)
            except (BrowserTimeout, TimeoutError):
                if step.op in ("goto", "eval"):
                    error = f"{step.op} timed out. Check readiness."
                else:
                    root = self._view.describe_root(opt_str(step.scope), step.target)
                    error = (
                        f"Locator timed out in {root}. Check frame, readiness, visibility and active filters."
                    )
            except (Error, TypeError) as exc:
                error = (
                    "Invalid selector."
                    if "selector" in str(exc).lower()
                    else "Browser step failed. Take a new snapshot."
                )
            if self._monitor.expired or self.cfg.app.signing_in(self.page.url):
                self.expired = True
            if self.expired:
                error = self.expiry_hint
            url, route, page_id = self._current_location()
            if (cmd.screenshot or error) and url and not self.expired:
                with suppress(Error, OSError, ValueError):
                    fields = "input, textarea, [contenteditable], [autocomplete]"
                    masks = [frame.locator(fields) for frame in self.page.frames]
                    png = await self.page.screenshot(mask=masks)
                    path = await asyncio.to_thread(_save_png, cmd.run_id, "fail" if error else "step", png)
                if not path and not error:
                    error = "Cannot save the screenshot. Check the local run folder."
            if cmd.snapshot and not error and not self.expired and not self._monitor.stopped:
                with suppress(Error, ValueError):
                    intents = [item.intent for item in nav.list_locators(self.conn, page_id)]
                    snap_text = await self._view.capture(
                        intents, None, 55, None, None, rule=self._capture_rule()
                    )
            if self.expired or self.page.is_closed():
                self._view.clear()

        _, errors, counts = await self._monitor.run(run_steps)
        if post := self.health_error(check_url=False):
            error = post
            snap_text = msgspec.UNSET
        return StepResult(
            ok=not error,
            steps_completed=completed,
            current_url=url,
            matched_route=route,
            healed_locators=tuple(healed),
            errors_observed=errors,
            screenshot_path=path,
            auth_expired=self.expired,
            error=error,
            eval_results=tuple(values),
            evidence=counts,
            cache=tuple(cache),
            snapshot=snap_text,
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
        driver: auth.BrowserDriver = auth.DEFAULT_DRIVER,
    ) -> None:
        self.database, self.build = database, build
        self._load_cfg, self._make_shared, self._driver = load_cfg, make_shared, driver
        self._generations = count(randbits(40) + 1)
        self._conn: sqlite3.Connection | None = None
        self._cfg: WorkspaceConfig | None = None
        self._resources: AsyncExitStack | None = None
        self._live: LivePage | None = None
        self._shared: SharedTransport | None = None
        self._reload_auth, self._expired, self._acted = True, False, False
        self._stopped_reason: str | None = None
        self._reset_error = ""
        self._pending_unassigned: dict[str, int] = {}

    def page_state(self) -> PageState:
        """Report none, blank, open or unknown (shared) without launching a browser."""
        if self._live:
            page = self._live.page
            blank = not self._acted and page.url == "about:blank" and len(page.context.pages) == 1
            return "blank" if blank else "open"
        if self._shared is None and self._cfg is None:
            try:
                return "unknown" if self._load_cfg().browser.shared else "none"
            except (OSError, ValueError):
                return "unknown"
        return "unknown" if self._shared else "none"

    async def _close_live(self, *, keep_unassigned: bool = False) -> None:
        if self._live:
            taken = self._live.drain_background()
            if keep_unassigned:
                for key, value in taken.items():
                    self._pending_unassigned[key] = self._pending_unassigned.get(key, 0) + value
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
            self._conn, self._cfg = None, None
            if not self._shared or self._shared.lost:
                self._shared = self._make_shared(cfg, self.build)
        else:
            if self._shared:
                self._shared.close()
            self._shared, self._cfg = None, cfg
            if self._conn is None:
                self._conn = db.connect(self.database)

    async def _open_local(self, reload_auth: bool) -> str:
        assert self._cfg is not None and self._conn is not None  # noqa: S101 - established by _prepare
        self._reset_error = RESET_FAILED
        self._reload_auth = reload_auth
        await self._close_live(keep_unassigned=True)
        self._expired, self._stopped_reason = False, None
        async with AsyncExitStack() as stack:
            path = stack.enter_context(auth.profile(self._cfg)) if reload_auth else ""
            ctx = auth.browser_page(self._cfg, path, self._cfg.browser.headless, driver=self._driver)
            page = await stack.enter_async_context(ctx)
            live = LivePage(
                self._cfg,
                self._conn,
                page,
                self._generations,
                expiry_hint=SAVED_EXPIRY if reload_auth else TEMP_EXPIRY,
                load_cfg=self._load_cfg,
            )
            stack.push_async_callback(live.close)
            self._live, self._resources, self._acted = live, stack.pop_all(), False
        self._reset_error = ""
        if not self._pending_unassigned:
            return ""
        pending = "\n" + " ".join(f"{k}={v}" for k, v in sorted(self._pending_unassigned.items()))
        self._pending_unassigned.clear()
        return pending

    def _local_blocked(self) -> str | None:
        if self._expired:
            return self._stopped_reason or (SAVED_EXPIRY if self._reload_auth else TEMP_EXPIRY)
        if self._reset_error or self._stopped_reason:
            return self._reset_error or self._stopped_reason
        if self._live and self._live.health_error(check_url=False) == TAB_STOP:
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
        if isinstance(command, (Reset, Snapshot)):
            text = f"{self.build}\n{reply.text}" if isinstance(command, Reset) and self.build else reply.text
            return Outcome(text=text)
        return Outcome(error=auth.SETUP) if reply.result is None else Outcome(result=reply.result)

    async def _finish_live_call(self) -> None:
        if self._live and (self._live.expired or self._live.page.is_closed()):
            if self._live.expired:
                self._expired, self._stopped_reason = True, self._live.expiry_hint
            elif self._live.health_error(check_url=False) == TAB_STOP:
                self._stopped_reason = TAB_STOP
            await self._close_live()

    async def _execute_local(self, command: Command) -> Outcome:
        assert self._cfg is not None  # noqa: S101 - established by _prepare
        if isinstance(command, Reset):
            pending = await self._open_local(command.reload_auth)
            mode = "Saved profile" if command.reload_auth else "Temporary browser without saved sign-in"
            head = (
                "Detached from shared mode."
                if self._cfg.browser.shared
                else "Closed any prior session on this connection."
            )
            text = (
                f"{head} {mode} opened. Verify sign-in and workspace selection before protected actions."
                f"{pending}"
            )
            return Outcome(text=f"{self.build}\n{text}" if self.build else text)
        if isinstance(command, Snapshot):
            if reason := self._local_blocked():
                return Outcome(error=reason)
        elif not self._live and command.steps[0].op == "field_state":
            return Outcome(result=StepResult(False, 0, "", error="Field state needs a current snapshot."))
        if not self._live:
            await self._open_local(self._reload_auth)
        assert self._live is not None  # noqa: S101 - opened above
        self._acted |= isinstance(command, Act)
        try:
            return await self._live.execute(command)
        finally:
            await self._finish_live_call()

    async def execute(self, command: Command) -> Outcome:
        if self._reset_error and not isinstance(command, Reset):
            return Outcome(error=self._reset_error)
        try:
            await self._prepare(command)
        except (OSError, sqlite3.Error, ValueError):
            if self._cfg is not None or self._shared is not None or self._pending_unassigned:
                self._reset_error = auth.SETUP
            return Outcome(error=auth.SETUP)
        try:
            self._reset_error = ""
            if isinstance(command, Act) and self._live is None:
                reason = (self._local_blocked() if self._shared is None else None) or validate_act(command)
                if reason:
                    return Outcome(result=StepResult(False, 0, "", auth_expired=self._expired, error=reason))
            return await (self._execute_shared(command) if self._shared else self._execute_local(command))
        except ValueError as exc:
            return Outcome(error=str(exc))
        except (Error, OSError, sqlite3.Error):
            return Outcome(error=CONNECTION_ERROR)
