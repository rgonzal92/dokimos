"""Keep one browser session per connection and route commands cleanly across local or shared modes."""

from __future__ import annotations

import asyncio
import os
import sqlite3
from collections import Counter
from collections.abc import Callable
from contextlib import AsyncExitStack
from itertools import count
from pathlib import Path
from secrets import randbits, token_hex
from typing import Literal, NamedTuple, Protocol

from playwright.async_api import Error, Page

from dokimos.browser import auth
from dokimos.browser._act import rejection, validate_act
from dokimos.browser._diagnostics import activity_summary
from dokimos.browser._health import SAVED_EXPIRY, TAB_STOP
from dokimos.browser.monitors import Monitor
from dokimos.browser.session import LivePage, PageOptions, Settle
from dokimos.browser.shared import Client, Reply, Request
from dokimos.core.config import WorkspaceConfig, load_config
from dokimos.core.models import Act, Command, Outcome, Reset, Snapshot
from dokimos.core.report import AttemptFailure, AttemptOutcome, AttemptRequest, execute_batch
from dokimos.store import db

RESET_FAILED = "Reset failed. Get approval before retrying browser_reset."
TEMP_EXPIRY = "Temporary browser. Check saved sign-in."
CONNECTION_ERROR = "Run /dokimos:setup to check the browser connection."

PageState = Literal["none", "blank", "open", "unknown"]


class BrowserInfo(NamedTuple):
    page: PageState
    config: WorkspaceConfig | None
    owned: bool = False
    changed: bool = False


class _Blocked(NamedTuple):
    """Why a connection refuses browser work until a reset succeeds.

    A failed reset or setup is returned as a plain error and lifts once a later reset gets past setup.
    A stopped tab or expired sign-in is returned as an act result until reset or a new local page.
    """

    reason: str
    cause: Literal["reset", "tab", "sign_in"] = "reset"


class BrowserPort(Protocol):
    async def execute(self, command: Command) -> Outcome: ...

    def info(self) -> BrowserInfo: ...

    async def close(self) -> None: ...


class SharedTransport(Protocol):
    lost: bool

    async def call(self, request: Request) -> Reply: ...

    def close(self) -> None: ...


class Browser:
    """Unified BrowserPort managing local browser lifecycle and shared-owner routing."""

    def __init__(
        self,
        database: Path,
        build: str = "",
        *,
        load_cfg: Callable[[], WorkspaceConfig] = load_config,
        make_shared: Callable[[WorkspaceConfig, str], SharedTransport] = Client,
        driver: auth.BrowserDriver = auth.DEFAULT_DRIVER,
        settle: Settle = Monitor.settle,
    ) -> None:
        self.database, self.build = database, build
        self._load_cfg, self._make_shared, self._driver = load_cfg, make_shared, driver
        self._settle = settle
        self._generations = count(randbits(40) + 1)
        self._conn: sqlite3.Connection | None = None
        self._cfg: WorkspaceConfig | None = None
        self._resources = AsyncExitStack()
        self._profile: os.stat_result | None = None
        self._live: LivePage | None = None
        self._shared: SharedTransport | None = None
        self._reload_auth, self._acted, self._crashed = True, False, False
        self._blocked: _Blocked | None = None
        self._pending_unassigned: Counter[str] = Counter()

    def info(self) -> BrowserInfo:
        """Inspect current settings and connection state without launching or accessing the page."""
        try:
            cfg = self._load_cfg()
        except (OSError, ValueError):
            cfg = None
        if self._live:
            blank = not self._acted and not self._crashed and self._live.clean_blank()
            owned = cfg is not None and auth.matches_profile(cfg, self._profile)
            changed = self._cfg != cfg or (self._reload_auth and not owned)
            return BrowserInfo("blank" if blank else "open", cfg, owned, changed)
        shared = bool(cfg and cfg.browser.shared)
        if self._shared:
            return BrowserInfo("unknown", cfg, changed=not shared)
        return BrowserInfo("unknown" if shared or not cfg else "none", cfg)

    async def _retire_page(self, *, keep_unassigned: bool) -> None:
        if self._live:
            taken = self._live.drain_background()
            if keep_unassigned:
                self._pending_unassigned.update(taken)
            live, self._live = self._live, None
            await live.close()

    async def _close_live(self, *, keep_unassigned: bool = False) -> None:
        try:
            await self._retire_page(keep_unassigned=keep_unassigned)
        finally:
            self._profile = None
            await self._resources.aclose()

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

    def _refresh_temporary_settings(self) -> None:
        if self._cfg and not self._live and not self._reload_auth:
            cfg = self._load_cfg()
            if cfg.browser.shared != self._cfg.browser.shared:
                raise ValueError(RESET_FAILED)
            self._cfg = cfg

    async def _prepare(self, command: Command) -> None:
        if not isinstance(command, Reset) and (self._cfg is not None or self._shared is not None):
            self._refresh_temporary_settings()
            return
        cfg = self._load_cfg()
        if self._live:
            if isinstance(command, Reset) and command.reload_auth and self._can_swap(cfg, self._live):
                return
            self._blocked = _Blocked(RESET_FAILED)
            await self._close_live(keep_unassigned=True)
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

    def _can_swap(self, cfg: WorkspaceConfig, live: LivePage) -> bool:
        return (
            auth.matches_profile(cfg, self._profile)
            and not self._crashed
            and self._cfg == cfg
            and not live.health_error()
            and live.page.context.pages == [live.page]
        )

    async def _swap(self, live: LivePage) -> Page:
        context = live.page.context
        with live.suspend_tab_watch():
            try:
                page = await context.new_page()
                if self._crashed or live.health_error() or context.pages != [live.page, page]:
                    raise ValueError(RESET_FAILED)
                await live.page.close()
            finally:
                await self._retire_page(keep_unassigned=True)
            if context.pages != [page] or page.url != "about:blank":
                raise ValueError(RESET_FAILED)
            return page

    def _mark_used(self, _: object) -> None:
        self._acted = True

    def _mark_crashed(self, _: Page) -> None:
        self._crashed = True

    async def _open_local(self) -> None:
        assert self._cfg is not None and self._conn is not None  # noqa: S101 - established by _prepare
        self._blocked = _Blocked(RESET_FAILED)
        async with self._resources as stack:
            if self._live:
                async with asyncio.timeout(5):
                    page = await self._swap(self._live)
            else:
                self._profile = None
                path: Path | str = ""
                if self._reload_auth:
                    path = stack.enter_context(auth.profile(self._cfg))
                    self._profile = os.stat(path, follow_symlinks=False)
                ctx = auth.browser_page(self._cfg, path, self._cfg.browser.headless, driver=self._driver)
                page = await stack.enter_async_context(ctx)
            hint = SAVED_EXPIRY if self._reload_auth else TEMP_EXPIRY
            options = PageOptions(expiry_hint=hint, load_cfg=self._load_cfg, settle=self._settle)
            live = LivePage(self._cfg, self._conn, page, self._generations, options)
            page.once("framenavigated", self._mark_used)
            page.once("crash", self._mark_crashed)
            self._live, self._resources = live, stack.pop_all()
            self._acted = self._crashed = False
        self._blocked = None

    def _reset_summary(self) -> str:
        if not self._pending_unassigned:
            return ""
        pending = f"\nreset_id={token_hex(8)}\n{activity_summary(self._pending_unassigned)}"
        self._pending_unassigned.clear()
        return pending

    async def _execute_shared(self, command: Command) -> Outcome:
        assert self._shared is not None  # noqa: S101 - established by _prepare
        if isinstance(command, Reset):
            self._blocked = _Blocked("Shared reset failed. Ask before retrying browser_reset.")
        reply = await self._shared.call(Request.tool(command))
        if reply.error:
            return Outcome(error=reply.error)
        self._blocked = None
        if isinstance(command, (Reset, Snapshot)):
            text = f"{self.build}\n{reply.text}" if isinstance(command, Reset) and self.build else reply.text
            return Outcome(text=text)
        return Outcome(error=auth.SETUP) if reply.result is None else Outcome(result=reply.result)

    async def _finish_live_call(self) -> None:
        if self._live and (self._crashed or self._live.expired or self._live.page.is_closed()):
            if self._live.expired:
                self._blocked = _Blocked(self._live.expiry_hint, "sign_in")
            elif self._live.health_error(check_url=False) == TAB_STOP:
                self._blocked = _Blocked(TAB_STOP, "tab")
            await self._close_live()

    async def _execute_local(self, command: Command) -> Outcome:
        assert self._cfg is not None  # noqa: S101 - established by _prepare
        if isinstance(command, Reset):
            swapped = self._live is not None
            self._reload_auth = command.reload_auth
            mode = "Temporary browser without saved sign-in"
            if command.reload_auth or self._cfg.browser.shared:
                await self._open_local()
                mode = "Saved profile opened" if command.reload_auth else f"{mode} opened"
            else:
                self._blocked = None
                mode += " opens on first use"
            head = "Replaced managed tabs." if swapped else "Closed any prior session on this connection."
            if self._cfg.browser.shared:
                head = "Detached from shared mode."
            text = (
                f"{head} {mode}. Verify sign-in and Agency selection before protected actions."
                f"{self._reset_summary()}"
            )
            return Outcome(text=f"{self.build}\n{text}" if self.build else text)
        if self._live and self._crashed:
            await self._finish_live_call()
            return Outcome(error="Window crashed. Call browser_reset.")
        if isinstance(command, Snapshot):
            if self._blocked:
                return Outcome(error=self._blocked.reason)
            if self._live and self._live.health_error(check_url=False) == TAB_STOP:
                return Outcome(error=TAB_STOP)
        if not self._live:
            await self._open_local()
        assert self._live is not None  # noqa: S101 - opened above
        self._acted |= isinstance(command, Act)
        try:
            return await self._live.execute(command)
        finally:
            await self._finish_live_call()

    async def execute(self, command: Command) -> Outcome:
        if self._blocked and self._blocked.cause == "reset" and not isinstance(command, Reset):
            return Outcome(error=self._blocked.reason)
        try:
            await self._prepare(command)
        except (OSError, sqlite3.Error, ValueError):
            if self._cfg is not None or self._shared is not None or self._pending_unassigned:
                self._blocked = _Blocked(auth.SETUP)
                await self._close_live(keep_unassigned=True)
            return Outcome(error=auth.SETUP)
        try:
            if isinstance(command, Act) and self._live is None:
                blocked = self._blocked if self._shared is None else None
                reason = (blocked.reason if blocked else None) or validate_act(command)
                if not reason and not self._shared and command.steps[0].op == "field_state":
                    reason = "Field state needs a current snapshot."
                if reason:

                    async def reject(request: AttemptRequest) -> AttemptOutcome:
                        expired = blocked is not None and blocked.cause == "sign_in"
                        failure = None if blocked else AttemptFailure.PREFLIGHT
                        invalid = None if blocked else validate_act(request.cmd)
                        return rejection(invalid or reason, failure, expired=expired)

                    return await execute_batch(command, reject, validate=validate_act, admit=reject)
            return await (self._execute_shared(command) if self._shared else self._execute_local(command))
        except ValueError as exc:
            return Outcome(error=str(exc))
        except (Error, OSError, sqlite3.Error):
            return Outcome(error=CONNECTION_ERROR)
