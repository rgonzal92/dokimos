"""A shared page outlives its client's references, not its safety stops."""

import asyncio
import sqlite3
from collections import Counter
from collections.abc import Callable
from contextlib import AsyncExitStack, ExitStack
from typing import Any

import msgspec
from playwright.async_api import BrowserContext, Page

from dokimos.browser import auth
from dokimos.browser.session import SAVED_EXPIRY, TAB_STOP, BrowserSession
from dokimos.browser.shared import Act, Reply, Request, Snapshot
from dokimos.core.config import WorkspaceConfig

RESET = "Shared page stopped. Ask before browser_reset closes all managed tabs and discards drafts."
LOGIN = "Shared sign-in unverified. Request personal login or release via /dokimos:setup."
PRIOR = "Prior activity (not part of this case): "


class Guard(ExitStack):
    """Cover gaps in the normal monitor while opening or replacing tabs."""

    def __init__(self, context: BrowserContext, *, swapping: bool):
        super().__init__()
        self.context = context
        self.swapping = swapping
        self.unexpected = False
        self.created: list[Page] = []
        self._on(context, "page", self._created)
        self._on(context, "dialog", self._stop)
        for page in context.pages:
            self._watch(page, True)

    def _on(self, source: Any, name: str, callback: Callable[..., None]) -> None:
        source.on(name, callback)
        self.callback(source.remove_listener, name, callback)

    def _watch(self, page: Page, original: bool) -> None:
        self._on(page, "download", self._stop)
        self._on(page, "crash", self._stop)
        if original or self.swapping:
            self._on(page, "framenavigated", self._stop)
        if original and not self.swapping:
            self._on(page, "close", self._stop)

    def _created(self, page: Page) -> None:
        self.created.append(page)
        self._watch(page, False)

    def _stop(self, _: Any) -> None:
        self.unexpected = True

    def check(self, expected: Page, pages: list[Page]) -> None:
        if self.unexpected or self.created != [expected] or self.context.pages != pages:
            raise ValueError(RESET if self.swapping else LOGIN)


class SharedPage(BrowserSession):
    def __init__(self, cfg: WorkspaceConfig, conn: sqlite3.Connection, page: Page):
        super().__init__(cfg, conn)
        self.context = page.context
        self.prior: Counter[str] = Counter()
        self.login_required = False
        self.verified_reset = False
        self.bind(AsyncExitStack(), page)

    def boundary(self) -> None:
        self.view.clear("client or operation changed")
        monitor = self.monitor
        pending = len(monitor.pending | monitor.reading)
        _, counts = monitor.drain()
        self.prior.update({k: v for k, v in counts.items() if v})
        if pending:
            self.prior["incomplete_requests"] += pending

    async def close(self) -> None:
        # BrowserSession closes on expiry. Here only a verified release closes Chrome.
        self.view.clear()
        self.reset_error = RESET

    async def dispose(self) -> None:
        await super().close()

    def stopped(self) -> str | None:
        if self.login_required:
            return LOGIN
        if self.verified_reset:
            return RESET
        if self.monitor.expired or self.cfg.app.signing_in(self.page.url):
            self.expired = True
        if self.expired:
            return SAVED_EXPIRY
        if self.monitor.stopped:
            return TAB_STOP
        if self.page.is_closed() or (
            self.page.url != "about:blank" and not self.cfg.app.allowed(self.page.url)
        ):
            self.reset_error = RESET
        return self.reset_error

    async def swap(self, cfg: WorkspaceConfig) -> None:
        reason = self.stopped()
        if self.login_required or (self.expired and not self.verified_reset):
            raise ValueError(reason or SAVED_EXPIRY)
        self.reset_error = RESET
        self.boundary()
        old = self.context.pages
        async with asyncio.timeout(30):
            with Guard(self.context, swapping=True) as guard:
                self.monitor.close()
                new = await self.context.new_page()
                guard.check(new, [*old, new])
                await self.dispose()
                guard.check(new, [*old, new])
                for page in old:
                    await page.close()
                    guard.check(new, [p for p in old if not p.is_closed()] + [new])
                self.boundary()
                if new.url != "about:blank" or not await new.evaluate("!opener && history.length === 1"):
                    raise ValueError(RESET)
                self.cfg = cfg
                self.bind(AsyncExitStack(), new)
                guard.check(new, [new])
        self.reset_error = None
        self.verified_reset = False

    async def _personal_login(self, guard: Guard, notice: Callable[[str], None]) -> None:
        tab = await self.context.new_page()
        try:
            guard.check(tab, [self.page, tab])
            notice("Sign in personally in the new tab, then close that tab when ready. Do not close Chrome.")
            response = await tab.goto(self.cfg.app.base_url, wait_until="domcontentloaded")
            if not response or not response.ok:
                raise ValueError(LOGIN)
            while not tab.is_closed():
                if guard.unexpected:
                    raise ValueError(LOGIN)
                await asyncio.sleep(0.1)
            if self.context.pages != [self.page]:
                notice("Close the extra tabs to finish sign-in.")
            while self.context.pages != [self.page]:
                if guard.unexpected:
                    raise ValueError(LOGIN)
                await asyncio.sleep(0.1)
        finally:
            if not tab.is_closed():
                await tab.close()

    async def verify(self, login: bool, notice: Callable[[str], None]) -> str:
        if self.login_required and not login:
            raise ValueError(LOGIN)
        if self.context.pages != [self.page]:
            raise ValueError(TAB_STOP)
        self.boundary()
        self.login_required = True
        with Guard(self.context, swapping=False) as guard:
            self.monitor.close()
            try:
                if login:
                    await self._personal_login(guard, notice)
                    guard.created.clear()
                tab = await self.context.new_page()
                try:
                    guard.check(tab, [self.page, tab])
                    status = await auth._verify(tab, self.cfg.app)
                    guard.check(tab, [self.page, tab])
                finally:
                    await tab.close()
                guard.check(tab, [self.page])
            finally:
                self.monitor.listen()
                self.boundary()
        if status == "VALID":
            self.login_required = False
            if login or self.stopped() == SAVED_EXPIRY:
                self.verified_reset = True
        return status

    async def tool(self, request: Request, cfg: WorkspaceConfig) -> Reply:
        if request.action == "reset":
            await self.swap(cfg)
            reply = Reply("Shared browser. Replaced managed tabs. Verify sign-in and workspace selection.")
        elif reason := self.stopped():
            self.view.clear()
            return Reply(error=reason, detach=self.expired)
        elif request.action == "snapshot":
            args = msgspec.convert(request.args, type=Snapshot)
            reply = Reply(await self.snapshot(**msgspec.structs.asdict(args)))
            if reason := self.stopped():
                self.view.clear()
                return Reply(error=reason, detach=self.expired)
        elif request.action == "act":
            act = msgspec.convert(request.args, type=Act)
            result = await self.act(**msgspec.structs.asdict(act))
            if reason := self.stopped():
                self.view.clear()
                result = msgspec.structs.replace(result, ok=False, error=reason, auth_expired=self.expired)
            reply = Reply(result=result, detach=self.expired)
        else:
            raise ValueError(RESET)
        if self.prior:
            summary = PRIOR + " ".join(f"{k}={v}" for k, v in sorted(self.prior.items()))
            if reply.result:
                reply.result = msgspec.structs.replace(reply.result, prior_activity=summary)
            else:
                reply.text += "\n" + summary
        return reply
