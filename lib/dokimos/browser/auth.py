"""Private, exclusive browser profiles for personal sign-in and testing."""

from __future__ import annotations

import fcntl
import os
import re
import stat
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import msgspec

from dokimos.core.config import App, WorkspaceConfig

if TYPE_CHECKING:
    from playwright.async_api import BrowserContext, Page

LOGIN_TIMEOUT = 600
LOGIN = "Run /dokimos:setup for personal auth login, then call browser_reset(reload_auth=true)."


def _check(path: Path, mode: int) -> None:
    info = path.lstat()
    if info.st_uid != os.getuid() or info.st_mode != mode:
        raise PermissionError(f"Unsafe ownership, type or permissions on {path.name}")


def private_dir() -> Path:
    home = Path.home()
    root = home / ".local/share/dokimos"
    if not home.is_absolute() or ".." in home.parts or root.is_relative_to(Path.cwd()):
        raise ValueError("Keep private Dokimos data outside the application.")
    for part in reversed(root.parents):
        if part.is_relative_to(home) and part != home:
            part.mkdir(mode=0o700, exist_ok=True)
        info = part.lstat()
        sticky = info.st_uid == 0 and info.st_mode & stat.S_ISVTX and part in home.parents
        unsafe = info.st_mode & 0o022 and not sticky
        if not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, os.getuid()) or unsafe:
            raise ValueError(f"Unsafe private directory component: {part.name}")
    root.mkdir(mode=0o700, exist_ok=True)
    _check(root, stat.S_IFDIR | 0o700)
    return root


def require_approval(identity: tuple[object, ...], description: str) -> None:
    key = sha256(msgspec.json.encode((str(Path.cwd()), identity))).hexdigest()
    path = private_dir() / "counted.allow"
    try:
        _check(path, stat.S_IFREG | 0o600)
        grants = path.read_text().splitlines()
    except FileNotFoundError:
        grants = []
    except PermissionError as exc:
        raise ValueError("Use an owner-only regular counted.allow file (chmod 0600).") from exc
    if any(not re.fullmatch("[a-f0-9]{64}", k) for k in grants):
        raise ValueError("Invalid counted.allow. Use one SHA-256 per line.")
    if key not in grants:
        raise ValueError(f"Personal approval required for {description}: {key}")


def profile_id(cfg: WorkspaceConfig) -> str:
    browser = cfg.browser
    exe = browser.executable_path
    origin = urlsplit(cfg.app.base_url)
    identity = (
        str(Path.cwd()),
        origin.scheme,
        origin.hostname,
        origin.port or (443 if origin.scheme == "https" else 80),
        browser.channel,
        str(Path(exe).expanduser().resolve()) if exe else None,
    )
    return sha256(msgspec.json.encode((*identity, "shared") if browser.shared else identity)).hexdigest()


@contextmanager
def profile(cfg: WorkspaceConfig, create: bool = False) -> Iterator[Path]:
    folder = private_dir() / "profiles"
    path = folder / profile_id(cfg)
    for part in (folder, path):
        if create:
            part.mkdir(mode=0o700, exist_ok=True)
        try:
            _check(part, stat.S_IFDIR | 0o700)
        except FileNotFoundError as exc:
            raise ValueError("MISSING. " + LOGIN) from exc
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("BUSY. Dokimos profile is in use. Ask its owner to release it.") from exc
        if os.path.lexists(path / "SingletonLock"):
            raise ValueError("LOCK_PRESENT. Owner unknown. Stop and use /dokimos:setup.")
        yield path
    finally:
        os.close(fd)


async def initial_page(
    context: BrowserContext, interactive: bool, notify: Callable[[str], None] | None = None
) -> Page:
    import asyncio

    if not context.pages:
        return await context.new_page()
    if len(context.pages) != 1 or context.pages[0].url != "about:blank":
        if not interactive:
            raise ValueError("Unexpected restored tabs. Run auth login to recover.")
        message = "Close restored tabs and confirm by leaving only one about:blank tab."
        if notify:
            notify(message)
        else:
            print(message, flush=True)
        while len(context.pages) != 1 or context.pages[0].url != "about:blank":
            if not context.pages:
                raise ValueError("Login cancelled.")
            await asyncio.sleep(0.25)
    return context.pages[0]


@asynccontextmanager
async def browser_page(
    cfg: WorkspaceConfig, path: Path | str, headless: bool, interactive: bool = False
) -> AsyncIterator[Page]:
    from playwright.async_api import Error, async_playwright

    browser = cfg.browser
    exe = browser.executable_path
    try:
        async with async_playwright() as pw:
            async with await pw.chromium.launch_persistent_context(
                path,
                executable_path=os.path.expanduser(exe) if exe else None,
                channel=None if exe else browser.channel,
                headless=headless,
                viewport={"width": browser.viewport.width, "height": browser.viewport.height},
            ) as context:
                yield await initial_page(context, interactive)
    except Error as exc:
        if "SingletonLock" in str(exc) or "Opening in existing browser session" in str(exc):
            raise ValueError("BUSY. Browser reported a launch conflict. Check /dokimos:setup.") from exc
        raise ValueError("Browser unavailable or timed out.") from exc


def _eligible(url: str, app: App) -> bool:
    return app.allowed(url) and not re.search(r"/(?:log[-_]?out|sign[-_]?out|login|sign[-_]?in)\b", url, re.I)


async def _verify(page: Page, app: App) -> str:
    from dokimos.browser.monitors import Monitor

    monitor = Monitor(page, app)
    response = await page.goto(app.base_url, wait_until="domcontentloaded")
    await monitor.settle()
    if not _eligible(page.url, app) or monitor.expired:
        return "EXPIRED"
    if not response or not response.ok:
        raise ValueError("Unable to verify login")
    previous = response.request.redirected_from
    while previous:
        if not _eligible(previous.url, app):
            return "EXPIRED"
        previous = previous.redirected_from
    return "VALID"


async def _online(cfg: WorkspaceConfig, path: Path, login: bool) -> str:
    import asyncio

    if login:
        async with asyncio.timeout(LOGIN_TIMEOUT), browser_page(cfg, path, False, True) as page:
            response = await page.goto(cfg.app.base_url, wait_until="domcontentloaded")
            if not response or not response.ok:
                raise ValueError("Could not open the application.")
            while not page.is_closed():
                await asyncio.sleep(0.25)
            if not _eligible(page.url, cfg.app):
                raise ValueError("Finish sign-in before closing the browser.")
    async with browser_page(cfg, path, True) as page:
        return await _verify(page, cfg.app)


def auth_command(cfg: WorkspaceConfig, action: str, live: bool) -> int:
    login = action == "login"
    if cfg.browser.shared and (login or live):
        raise ValueError("Use the shared browser owner for live checks.")
    try:
        with profile(cfg, login) as path:
            if login:
                print("Sign in personally and close the browser when ready. You have 10 minutes.", flush=True)
            status = "UNCHECKED"
            if login or live:
                import asyncio

                status = asyncio.run(_online(cfg, path, login))
    except (ValueError, PermissionError) as exc:
        status = str(exc)
    except TimeoutError:
        status = "Login timed out."
    print(status)
    return int(status != "VALID")
