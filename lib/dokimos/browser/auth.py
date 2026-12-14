"""Human sign-in and per-workspace, encrypted browser state."""

from __future__ import annotations

import os
import re
import stat
import sys
import tempfile
import time
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING

import msgspec
from cryptography.fernet import Fernet, InvalidToken

from dokimos.core.config import App, WorkspaceConfig

if TYPE_CHECKING:
    from playwright.async_api import Browser, BrowserContext, Frame, Page, Playwright, StorageState

STATE = Path(".dokimos/auth/state.enc")
LOGIN_TIMEOUT = 600


def _check(path: Path, mode: int) -> None:
    info = path.lstat()
    if info.st_uid != os.getuid() or info.st_mode != mode:
        raise PermissionError(f"Unsafe ownership, type or permissions on {path.name}")


def private_dir() -> Path:
    home = Path.home()
    root = home / ".local/share/dokimos"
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


def _cipher(*, create: bool) -> Fernet:
    key = private_dir() / "master.key"
    if create and not key.exists():
        with os.fdopen(os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
            stream.write(Fernet.generate_key())
    _check(key, stat.S_IFREG | 0o600)
    return Fernet(key.read_bytes())


def load_storage_state() -> StorageState | None:
    try:
        _check(STATE.parent, stat.S_IFDIR | 0o700)
        _check(STATE, stat.S_IFREG | 0o600)
    except FileNotFoundError:
        return None
    state: StorageState = msgspec.json.decode(_cipher(create=False).decrypt(STATE.read_bytes()))
    return state


def auth_status(state: StorageState | None) -> str:
    if not state:
        return "MISSING"
    cookies = state.get("cookies", [])
    now = time.time()
    if any(c["expires"] == -1 or c["expires"] > now for c in cookies):
        return "VALID"
    if any(o.get("localStorage") or o.get("indexedDB") for o in state.get("origins", [])):
        return "VALID"
    return "EXPIRED" if cookies else "MISSING"


def save_storage_state(state: StorageState) -> None:
    if auth_status(state) != "VALID":
        raise ValueError("Sign-in did not produce a usable session")
    STATE.parent.mkdir(mode=0o700, exist_ok=True)
    _check(STATE.parent, stat.S_IFDIR | 0o700)
    if STATE.exists() or STATE.is_symlink():
        _check(STATE, stat.S_IFREG | 0o600)
    encrypted = _cipher(create=True).encrypt(msgspec.json.encode(state))
    with tempfile.NamedTemporaryFile(dir=STATE.parent, delete_on_close=False) as stream:
        stream.write(encrypted)
        stream.close()
        os.replace(stream.name, STATE)


async def launch(pw: Playwright, cfg: WorkspaceConfig, *, headless: bool) -> Browser:
    os.environ["PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD"] = "1"
    exe = cfg.browser.executable_path
    return await pw.chromium.launch(
        executable_path=os.path.expanduser(exe) if exe else None,
        channel=None if exe else cfg.browser.channel,
        headless=headless,
    )


async def new_context(browser: Browser, cfg: WorkspaceConfig, state: StorageState | None) -> BrowserContext:
    size = cfg.browser.viewport
    return await browser.new_context(
        storage_state=state, viewport={"width": size.width, "height": size.height}
    )


def _eligible(url: str, app: App) -> bool:
    return app.allowed(url) and not re.search(r"/(?:log[-_]?out|sign[-_]?out|login|sign[-_]?in)\b", url, re.I)


async def login_interactive(page: Page, app: App) -> StorageState:
    import asyncio

    latest: StorageState = {}

    def invalidate(frame: Frame) -> None:
        nonlocal latest
        if frame == page.main_frame:
            latest = {}

    page.on("framenavigated", invalidate)

    async with asyncio.timeout(LOGIN_TIMEOUT):
        response = await page.goto(app.base_url, wait_until="domcontentloaded")
        if not response or not response.ok:
            raise ValueError("Could not open the application")
        # Closing the last window can discard session cookies before the final export.
        while not page.is_closed():
            latest = {"cookies": [*await page.context.cookies()]} if _eligible(page.url, app) else {}
            await asyncio.sleep(0.5)
        if not _eligible(page.url, app):
            raise ValueError("Finish sign-in before closing the browser")
        final = await page.context.storage_state(indexed_db=True)
        candidate = final if final.get("cookies") or final.get("origins") else latest
        if auth_status(candidate) != "VALID":
            raise ValueError("No usable sign-in")
        return candidate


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


async def _online(cfg: WorkspaceConfig, login: bool, state: StorageState | None) -> str:
    from playwright.async_api import Error, async_playwright

    try:
        async with async_playwright() as pw:
            if login:
                browser = await launch(pw, cfg, headless=False)
                try:
                    context = await new_context(browser, cfg, None)
                    state = await login_interactive(await context.new_page(), cfg.app)
                finally:
                    await browser.close()
            browser = await launch(pw, cfg, headless=True)
            try:
                context = await new_context(browser, cfg, state)
                status = await _verify(await context.new_page(), cfg.app)
            finally:
                await browser.close()
            if login and state and status == "VALID":
                save_storage_state(state)
            return status
    except (Error, TimeoutError) as exc:
        raise ValueError("Browser unavailable or timed out") from exc


def auth_command(cfg: WorkspaceConfig, action: str, live: bool) -> int:
    try:
        login = action == "login"
        state = None if login else load_storage_state()
        status = auth_status(state)
        if login or (live and status == "VALID"):
            import asyncio

            if login:
                print("Sign in and close the window after the app loads. You have 10 minutes.", flush=True)
            status = asyncio.run(_online(cfg, login, state))
        print(status)
        return int(status != "VALID")
    except (InvalidToken, OSError, ValueError):
        print(
            "Could not verify sign-in. Check the browser and private file permissions, then retry "
            "/dokimos:setup or 'dokimos auth login'.",
            file=sys.stderr,
        )
        return 1
