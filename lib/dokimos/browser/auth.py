"""Private, exclusive browser profiles for personal sign-in and testing."""

from __future__ import annotations

import fcntl
import os
import re
import shutil
import socket
import stat
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import (
    AbstractAsyncContextManager,
    AsyncExitStack,
    asynccontextmanager,
    contextmanager,
    suppress,
)
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NamedTuple
from urllib.parse import urlsplit

import msgspec

from dokimos.core.config import App, WorkspaceConfig
from dokimos.core.files import personal_storage

if TYPE_CHECKING:
    from playwright.async_api import BrowserContext, CDPSession, Page, Response

type ContextOpener = Callable[
    [WorkspaceConfig, Path | str, bool], AbstractAsyncContextManager[BrowserContext]
]
type Sleeper = Callable[[float], Awaitable[None]]

LOGIN_TIMEOUT = 600
LOGIN = "Run /dokimos:setup for personal auth login, then call browser_reset(reload_auth=true)."
SETUP = "Run /dokimos:setup and check .dokimos/config.toml."
UNAVAILABLE = "Cannot verify native Linux. Use default mode."
WSL = "Shared Browser not available on WSL. Use default mode."
DISPLAY = "Shared Browser requires a display and headless=false. Check /dokimos:setup."
SAVED_WRITE_QUIET = 0.1
SAVED_WRITE_DRAIN = 8.0
SAVED_WRITE_GRACE = 0.3


class _ProfileBlocked(ValueError):
    """Normal offline states that prevent using the profile."""


class ControlResult(NamedTuple):
    text: str
    ok: bool


class BrowserDriver(msgspec.Struct, frozen=True):
    open_context: ContextOpener | None = None
    sleep: Sleeper | None = None
    timeout: float = LOGIN_TIMEOUT
    on_notice: Callable[[str], None] | None = None


DEFAULT_DRIVER = BrowserDriver()


def profile_id(cfg: WorkspaceConfig) -> str:
    browser, exe, origin = cfg.browser, cfg.browser.executable_path, urlsplit(cfg.app.base_url)
    identity = (
        str(Path.cwd()),
        origin.scheme,
        origin.hostname,
        origin.port or (443 if origin.scheme == "https" else 80),
        browser.channel,
        str(Path(exe).expanduser().resolve()) if exe else None,
    )
    return sha256(msgspec.json.encode((*identity, "shared") if browser.shared else identity)).hexdigest()


def _profile_path(cfg: WorkspaceConfig, storage: Path, *, create: bool = False) -> Path:
    folder = storage / "profiles"
    path = folder / profile_id(cfg)
    for part in (folder, path):
        if create:
            part.mkdir(mode=0o700, exist_ok=True)
        info = part.lstat()
        if info.st_uid != os.getuid() or info.st_mode != stat.S_IFDIR | 0o700:
            raise PermissionError(f"Unsafe ownership, type or permissions on {part.name}")
    return path


def matches_profile(cfg: WorkspaceConfig, saved: os.stat_result | None) -> bool:
    try:
        return saved is not None and os.path.samestat(saved, _profile_path(cfg, personal_storage()).lstat())
    except (OSError, ValueError):
        return False


def _lock_reason(path: Path) -> str | None:
    """Say why Chrome's lock must stop us. None means no lock or a dead owner, whose lock Chrome replaces.

    Any live process blocks. Chrome can kill another Chrome that reused the number in a stale lock.
    """
    unknown = "Owner unknown. The lock names another computer or cannot be read, so no process was checked."
    try:
        host, _, pid = os.readlink(path / "SingletonLock").rpartition("-")
    except FileNotFoundError:
        return None
    except OSError:
        return unknown
    if host != socket.gethostname() or not re.fullmatch("[1-9][0-9]{0,8}", pid):
        return unknown
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return None
    except PermissionError:
        pass
    return "A process with the lock's number is running, so the browser may still be open."


@contextmanager
def profile(cfg: WorkspaceConfig, create: bool = False) -> Iterator[Path]:
    """Hold the Saved Profile. Shared Browser never infers from a lock that its owner died (ADR-0002)."""
    try:
        path = _profile_path(cfg, personal_storage(create=True), create=create)
    except FileNotFoundError as exc:
        raise _ProfileBlocked("MISSING. " + LOGIN) from exc
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise _ProfileBlocked(
                "BUSY. Dokimos profile is in use. If this session's Info-only Check shows profile=owned, "
                "this session holds it. Otherwise ask its owner to release it."
            ) from exc
        if cfg.browser.shared:
            locked = os.path.lexists(path / "SingletonLock")
            reason = "Owner unknown. Shared Browser does not check it." if locked else None
        else:
            reason = _lock_reason(path)
        if reason:
            raise _ProfileBlocked(f"LOCK_PRESENT. {reason} Stop and use /dokimos:setup.")
        yield path
    finally:
        os.close(fd)


async def initial_page(
    context: BrowserContext,
    interactive: bool,
    notify: Callable[[str], None] | None = None,
    *,
    sleep: Sleeper | None = None,
) -> Page:
    import asyncio

    wait = sleep or asyncio.sleep
    if not context.pages:
        return await context.new_page()
    if len(context.pages) != 1 or context.pages[0].url != "about:blank":
        if not interactive:
            raise ValueError("Unexpected restored tabs. Run auth login to recover.")
        if notify:
            notify("Close restored tabs and confirm by leaving only one about:blank tab.")
        while len(context.pages) != 1 or context.pages[0].url != "about:blank":
            if not context.pages:
                raise ValueError("Login cancelled.")
            await wait(0.25)
    return context.pages[0]


def browser_available(channel: str, executable: str | None) -> bool:
    if executable:
        return shutil.which(os.path.expanduser(executable)) is not None
    candidates = {
        "chrome": ("google-chrome", "google-chrome-stable", "/opt/google/chrome/chrome"),
        "msedge": ("microsoft-edge", "microsoft-edge-stable", "/opt/microsoft/msedge/msedge"),
    }
    return any(shutil.which(name) for name in candidates[channel])


@lru_cache(maxsize=1)
def _check_kernel(read_proc: Callable[[str], str] | None) -> None:
    read_text = read_proc or (lambda path: Path(path).read_text())
    kernel = read_text("/proc/sys/kernel/osrelease") + read_text("/proc/version")
    boot = read_text("/proc/cmdline")
    if re.search(r"microsoft|wsl", kernel + boot, re.I):
        raise ValueError(WSL)
    roots = [s for s in boot.split() if s.startswith("root=")]
    if len(roots) != 1 or not re.fullmatch("root=(/dev/|UUID=|PARTUUID=|LABEL=).+", roots[0]):
        raise ValueError(UNAVAILABLE)


def require_native(cfg: WorkspaceConfig, *, read_proc: Callable[[str], str] | None = None) -> None:
    if not cfg.browser.shared or cfg.browser.headless:
        raise ValueError(DISPLAY if cfg.browser.shared else UNAVAILABLE)
    _native(read_proc)


def connection_question(read_proc: Callable[[str], str] | None = None) -> str:
    try:
        _native(read_proc)
    except ValueError:
        return "Use the default browser connection."
    return "Use the default connection or opt into Shared Browser?"


def _native(read_proc: Callable[[str], str] | None) -> None:
    if sys.platform != "linux":
        raise ValueError(UNAVAILABLE)
    if any(key in os.environ for key in ("WSL_INTEROP", "WSL_DISTRO_NAME", "WSLENV")):
        raise ValueError(WSL)
    try:
        _check_kernel(read_proc)
        if any(os.path.lexists(p) for p in ("/run/WSL", "/proc/sys/fs/binfmt_misc/WSLInterop", "/mnt/wslg")):
            raise ValueError(WSL)
        os.close(os.pidfd_open(os.getpid()))
    except (OSError, AttributeError, UnicodeError) as exc:
        raise ValueError(UNAVAILABLE) from exc
    if not (os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY")):
        raise ValueError(DISPLAY)


def launch_options(cfg: WorkspaceConfig, *, headless: bool) -> dict[str, Any]:
    exe, vp = cfg.browser.executable_path, cfg.browser.viewport
    return {
        "executable_path": os.path.expanduser(exe) if exe else None,
        "channel": None if exe else cfg.browser.channel,
        "headless": headless,
        "viewport": {"width": vp.width, "height": vp.height},
    }


async def flush_saved_writes(context: BrowserContext, *, sleep: Sleeper | None = None) -> None:
    import asyncio

    from playwright.async_api import Error

    wait = sleep or asyncio.sleep

    async def drain(tabs: list[Page]) -> None:
        # localStorage writes stream to Chromium after JS returns; wait until DOMStorage goes quiet.
        sessions: list[CDPSession] = []
        last = time.monotonic()

        def touch(_: object) -> None:
            nonlocal last
            last = time.monotonic()

        try:
            for tab in tabs:
                for frame in () if tab.is_closed() else tab.frames:
                    if not frame.url.startswith(("http://", "https://")):
                        continue
                    with suppress(Error):
                        cdp = await context.new_cdp_session(frame)
                        sessions.append(cdp)
                        for event in ("ItemAdded", "ItemUpdated", "ItemRemoved", "ItemsCleared"):
                            cdp.on("DOMStorage.domStorage" + event, touch)
                        await cdp.send("DOMStorage.enable")
            if sessions:
                last = time.monotonic()
                while (gap := SAVED_WRITE_QUIET - (time.monotonic() - last)) > 0:
                    await wait(gap)
        finally:
            with suppress(Error, TimeoutError):
                async with asyncio.timeout(1):
                    for cdp in sessions:
                        with suppress(Error):
                            await cdp.detach()

    tabs = list(context.pages)
    if tabs:
        with suppress(Error, TimeoutError):
            async with asyncio.timeout(SAVED_WRITE_DRAIN):
                await drain(tabs)
        # Closing the last tab for an origin requests a commit. Keep Chrome alive for it.
        with suppress(Error, TimeoutError):
            async with asyncio.timeout(3):
                await context.new_page()
                for tab in tabs:
                    await tab.close()
    # shortcut: Chrome gives no disk-commit signal, use a flush if one becomes available.
    await wait(SAVED_WRITE_GRACE)


@asynccontextmanager
async def browser_page(
    cfg: WorkspaceConfig,
    path: Path | str,
    headless: bool,
    interactive: bool = False,
    *,
    driver: BrowserDriver = DEFAULT_DRIVER,
) -> AsyncIterator[Page]:
    from playwright.async_api import Error, async_playwright

    try:
        async with AsyncExitStack() as stack:
            if driver.open_context:
                context = await stack.enter_async_context(driver.open_context(cfg, path, headless))
            else:
                pw = await stack.enter_async_context(async_playwright())
                opts = launch_options(cfg, headless=headless)
                context = await stack.enter_async_context(
                    await pw.chromium.launch_persistent_context(path, **opts)
                )
            page = await initial_page(context, interactive, driver.on_notice, sleep=driver.sleep)
            try:
                yield page
            finally:
                if path:
                    await flush_saved_writes(context, sleep=driver.sleep)
    except Error as exc:
        if "SingletonLock" in str(exc) or "Opening in existing browser session" in str(exc):
            raise ValueError("BUSY. Browser reported a launch conflict. Check /dokimos:setup.") from exc
        raise ValueError("Browser unavailable or timed out.") from exc


def _eligible(url: str, app: App, *, base_only: bool = True) -> bool:
    return app.allowed(url, base_only=base_only) and not app.sign_in_url(url)


def unsafe_redirect(response: Response, app: App, *, base_only: bool) -> bool:
    previous = response.request.redirected_from
    while previous:
        if not _eligible(previous.url, app, base_only=base_only):
            return True
        previous = previous.redirected_from
    return False


async def verify_page(page: Page, app: App) -> str:
    from dokimos.browser.monitors import Monitor

    monitor = Monitor(page, app)
    try:
        response = await page.goto(app.base_url, wait_until="domcontentloaded")
        await monitor.settle()
        if not _eligible(page.url, app) or monitor.expired:
            return "EXPIRED"
        if not response or not response.ok:
            status = f"HTTP {response.status}" if response else "no response"
            raise ValueError(f"Application returned {status}. Cannot verify sign-in.")
        return "EXPIRED" if unsafe_redirect(response, app, base_only=True) else "VALID"
    finally:
        monitor.close()


async def check_session(
    cfg: WorkspaceConfig,
    path: Path,
    *,
    login: bool = False,
    verify: bool = True,
    driver: BrowserDriver = DEFAULT_DRIVER,
) -> str:
    import asyncio

    wait = driver.sleep or asyncio.sleep
    if login:
        async with (
            asyncio.timeout(driver.timeout),
            browser_page(cfg, path, False, True, driver=driver) as page,
        ):
            response = await page.goto(cfg.app.base_url, wait_until="domcontentloaded")
            if not response or not response.ok:
                raise ValueError("Could not open the application.")
            while not page.is_closed():
                await wait(0.25)
            if not _eligible(page.url, cfg.app):
                raise ValueError("Finish sign-in before closing the browser.")
        if not verify:
            return "UNCHECKED"
    async with browser_page(cfg, path, True, driver=driver) as page:
        return await verify_page(page, cfg.app)


def offline_status(cfg: WorkspaceConfig) -> str:
    try:
        with profile(cfg) as path:
            if os.path.lexists(path / "SingletonLock"):
                return "UNCHECKED. A closed browser left a stale lock. Chrome replaces it on the next start."
            return "UNCHECKED"
    except _ProfileBlocked as exc:
        return str(exc)


def control(
    action: Literal["login", "status"],
    cfg: WorkspaceConfig,
    *,
    live: bool = False,
    verify: bool = True,
    driver: BrowserDriver = DEFAULT_DRIVER,
) -> ControlResult:
    login = action == "login"
    try:
        if not login and not live:
            return ControlResult(offline_status(cfg), False)
        with profile(cfg, login) as path:
            if login and driver.on_notice:
                driver.on_notice("Sign in personally and close the browser when ready. You have 10 minutes.")
            import asyncio

            status = asyncio.run(check_session(cfg, path, login=login, verify=verify, driver=driver))
    except (ValueError, PermissionError) as exc:
        status = str(exc)
    except TimeoutError:
        status = "Login timed out."
    return ControlResult(status, status in ("VALID", "UNCHECKED"))
