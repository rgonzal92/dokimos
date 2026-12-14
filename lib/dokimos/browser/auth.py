"""Human sign-in and per-workspace, encrypted browser state."""

from __future__ import annotations

import os
import stat
import sys
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import msgspec
from cryptography.fernet import Fernet, InvalidToken

from dokimos.core.config import App, WorkspaceConfig

if TYPE_CHECKING:
    from playwright.async_api import Browser, BrowserContext, Page, Playwright, StorageState

STATE = Path(".dokimos/auth/state.enc")
LOGIN_TIMEOUT = 600


def _check(path: Path, mode: int) -> None:
    info = path.lstat()
    if info.st_uid != os.getuid() or info.st_mode != mode:
        raise PermissionError(f"Unsafe ownership, type or permissions on {path.name}")


def _cipher(*, create: bool) -> Fernet:
    key = Path.home() / ".local/share/dokimos/master.key"
    if create:
        key.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    _check(key.parent, stat.S_IFDIR | 0o700)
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


def _matches(url: str, hosts: tuple[str, ...]) -> bool:
    parsed = urlsplit(url)
    return any(host.lower() in (parsed.hostname, parsed.netloc.lower()) for host in hosts)


def signing_in(app: App, url: str) -> bool:
    return _matches(url, app.auth_hosts)


def allowed(app: App, url: str) -> bool:
    if "\\" in url or any(ord(ch) <= 32 for ch in url):
        return False
    try:
        target, base = urlsplit(url), urlsplit(app.base_url)
        if target.scheme not in ("http", "https") or not target.hostname or "@" in target.netloc:
            return False
        same = (target.scheme, target.hostname, target.port) == (base.scheme, base.hostname, base.port)
        return not signing_in(app, url) and (same or _matches(url, app.allowed_hosts))
    except ValueError:
        return False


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


async def login_interactive(page: Page, app: App) -> StorageState:
    import asyncio

    from playwright.async_api import Error

    latest = None
    async with asyncio.timeout(LOGIN_TIMEOUT):
        response = await page.goto(app.base_url, wait_until="domcontentloaded")
        if not response or not response.ok:
            raise ValueError("Could not open the application")
        # Closing the last window can discard session cookies before the final export.
        while not page.is_closed():
            if allowed(app, page.url):
                try:
                    latest = await page.context.storage_state(indexed_db=True)
                except Error:
                    if not page.is_closed():
                        raise
            else:
                latest = None
            await asyncio.sleep(0.5)
    if not allowed(app, page.url):
        raise ValueError("Finish sign-in before closing the browser")
    try:
        final = await page.context.storage_state(indexed_db=True)
        if final.get("cookies") or not latest:
            return final
    except Error:
        if not latest:
            raise
    return latest


async def _online(cfg: WorkspaceConfig, login: bool, state: StorageState | None) -> str:
    from playwright.async_api import Error, async_playwright

    try:
        async with async_playwright() as pw:
            browser = await launch(pw, cfg, headless=not login)
            try:
                context = await new_context(browser, cfg, None if login else state)
                page = await context.new_page()
                if login:
                    state = await login_interactive(page, cfg.app)
                    save_storage_state(state)
                    for host in sorted({c["domain"] for c in state.get("cookies", [])}):
                        expiry = min(c["expires"] for c in state["cookies"] if c["domain"] == host)
                        print(host, "session" if expiry < 0 else time.ctime(expiry))
                    return auth_status(state)
                response = await page.goto(cfg.app.base_url, wait_until="domcontentloaded")
                if signing_in(cfg.app, page.url) or (response and response.status == 401):
                    return "EXPIRED"
                if not response or not response.ok or not allowed(cfg.app, page.url):
                    raise ValueError("Unable to verify login")
                return "VALID"
            finally:
                await browser.close()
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
            "dokimos auth login.",
            file=sys.stderr,
        )
        return 1
