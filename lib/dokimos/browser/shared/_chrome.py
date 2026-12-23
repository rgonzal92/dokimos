"""Launch and close Chrome for the Shared Browser owner."""

import asyncio
import os
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any, Protocol

from playwright.async_api import BrowserContext, CDPSession, Error, Playwright, async_playwright

from dokimos.browser import auth
from dokimos.browser.shared import registry
from dokimos.core.config import WorkspaceConfig


class ChromePort(Protocol):
    @property
    def attempted(self) -> bool: ...

    async def launch(
        self,
        cfg: WorkspaceConfig,
        profile: Path,
        *,
        on_pinned: Callable[[registry.Process], None],
        on_stop: Callable[[], None],
    ) -> BrowserContext: ...

    async def close(self, *, on_unresolved: Callable[[], None]) -> bool: ...


class PlaywrightChrome:
    """Default ChromePort launching native Linux Chrome via Playwright + pidfd pinning."""

    def __init__(
        self,
        *,
        start_playwright: Callable[[], Any] = async_playwright,
        can_launch: Callable[[], bool] | None = None,
    ) -> None:
        self._start_playwright, self._can_launch = start_playwright, can_launch
        self._attempted = False
        self._pw: Playwright | None = None
        self._context: BrowserContext | None = None
        self._cdp: CDPSession | None = None
        self._exited, self._disconnected = asyncio.Event(), asyncio.Event()
        self._handle: int | None = None
        self._pidfd_loop: asyncio.AbstractEventLoop | None = None

    @property
    def attempted(self) -> bool:
        return self._attempted

    async def launch(
        self,
        cfg: WorkspaceConfig,
        profile: Path,
        *,
        on_pinned: Callable[[registry.Process], None],
        on_stop: Callable[[], None],
    ) -> BrowserContext:
        def mark_exit() -> None:
            self._exited.set()
            on_stop()

        def mark_disconnect(_: object) -> None:
            self._disconnected.set()
            on_stop()

        profile_info = profile.lstat()  # noqa: ASYNC240 - one lstat; a thread hop would widen the race this check closes
        pw: Playwright = await self._start_playwright().start()
        self._pw = pw
        if (
            (self._can_launch is not None and not self._can_launch())
            or not os.path.samestat(profile_info, profile.lstat())  # noqa: ASYNC240 - one lstat; a thread hop would widen the race this check closes
            or os.path.lexists(profile / "SingletonLock")  # noqa: ASYNC240 - one lstat; a thread hop would widen the race this check closes
        ):
            raise ValueError(registry.BLOCKED)
        self._attempted = True
        opts = auth.launch_options(cfg, headless=False)
        opts.update(chromium_sandbox=True, handle_sigint=False, handle_sighup=False, handle_sigterm=False)
        self._context = await pw.chromium.launch_persistent_context(profile, **opts)
        chrome = self._context.browser
        if not chrome:
            self._context.on("close", mark_disconnect)
            raise ValueError(registry.BLOCKED)
        chrome.on("disconnected", mark_disconnect)
        self._cdp = await chrome.new_browser_cdp_session()
        processes = await self._cdp.send("SystemInfo.getProcessInfo")
        (pid,) = [p["id"] for p in processes["processInfo"] if p["type"] == "browser"]
        identity, handle = registry.pin_browser(pid, profile)
        self._pidfd_loop, self._handle = asyncio.get_running_loop(), handle
        self._pidfd_loop.add_reader(handle, mark_exit)
        on_pinned(identity)
        return self._context

    async def close(self, *, on_unresolved: Callable[[], None]) -> bool:
        if self._cdp and not self._exited.is_set() and not self._disconnected.is_set():
            if self._context:
                await auth.flush_saved_writes(self._context)
            with suppress(Error, TimeoutError):
                async with asyncio.timeout(5):
                    await self._cdp.send("Browser.close")
        if self._pidfd_loop is not None:
            try:
                await asyncio.wait_for(self._exited.wait(), 15)
            except TimeoutError:
                on_unresolved()
                await self._exited.wait()
            if self._handle is not None:
                with suppress(Exception):
                    self._pidfd_loop.remove_reader(self._handle)
                os.close(self._handle)
                self._handle = None
        elif self._context is not None and not self._disconnected.is_set():
            on_unresolved()
            await self._disconnected.wait()
        if self._pw:
            await self._pw.stop()
            self._pw = None
        return self._exited.is_set()
