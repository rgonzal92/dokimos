"""Detached owner of a single native Linux browser. Not a public command."""

import asyncio
import os
import secrets
import signal
import socket
import sqlite3
import sys
from collections import Counter
from collections.abc import Callable
from contextlib import ExitStack, closing, suppress
from itertools import count
from pathlib import Path
from typing import Any, Protocol

import msgspec
from playwright.async_api import BrowserContext, CDPSession, Error, Page, Playwright, async_playwright

from dokimos.browser import auth
from dokimos.browser.registry import (
    BLOCKED,
    BUSY,
    MISMATCH,
    PROTOCOL,
    Identity,
    Process,
    Record,
    Registry,
    peer,
    require_native,
)
from dokimos.browser.session import SAVED_EXPIRY, TAB_STOP, LivePage
from dokimos.browser.shared import LIMIT, LOST, SETUP, STARTUP, Hello, Reply, Request, send
from dokimos.core.config import WorkspaceConfig, load_config
from dokimos.core.models import Act, Snapshot
from dokimos.store import db

UNRESOLVED = "Shared browser cleanup unresolved. Do not remove locks. Use /dokimos:setup."
RESET = "Shared page stopped. Ask before browser_reset closes all managed tabs and discards drafts."
LOGIN = "Shared sign-in unverified. Request personal login or release via /dokimos:setup."
PRIOR = "Prior activity (not part of this case): "
DATABASE = Path(".dokimos/state.db")


def pin_browser(pid: int, profile: Path) -> tuple[Process, int]:
    """Pin the browser returned by the private driver, not a PID from a stale record."""
    before = Process.read(pid)
    handle = os.pidfd_open(pid)
    try:
        parent = before.parent
        while parent != os.getpid():
            if parent <= 1:
                raise ValueError(BLOCKED)
            parent = Process.read(parent).parent
        args = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        if (
            b"--user-data-dir=" + os.fsencode(profile) not in args
            or b"--no-sandbox" in args
            or any(arg.startswith((b"--type=", b"--remote-debugging-port")) for arg in args)
            or before != Process.read(pid)
        ):
            raise ValueError(BLOCKED)
        return before, handle
    except BaseException:
        os.close(handle)
        raise


class ChromePort(Protocol):
    @property
    def attempted(self) -> bool: ...

    async def launch(
        self,
        cfg: WorkspaceConfig,
        profile: Path,
        profile_info: os.stat_result,
        *,
        stop: asyncio.Event,
        on_pinned: Callable[[Process], None],
        on_exit: Callable[[], None],
        on_disconnect: Callable[[], None],
    ) -> BrowserContext: ...

    async def close(self, *, on_unresolved: Callable[[], None]) -> bool: ...


class PlaywrightChrome:
    """Default ChromePort launching native Linux Chrome via Playwright + pidfd pinning."""

    def __init__(self) -> None:
        self._attempted = False
        self._pw: Playwright | None = None
        self._cdp: CDPSession | None = None
        self._context_open = False
        self._pinned = False
        self._exited = asyncio.Event()
        self._disconnected = asyncio.Event()
        self._handle: int | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    @property
    def attempted(self) -> bool:
        return self._attempted

    async def launch(
        self,
        cfg: WorkspaceConfig,
        profile: Path,
        profile_info: os.stat_result,
        *,
        stop: asyncio.Event,
        on_pinned: Callable[[Process], None],
        on_exit: Callable[[], None],
        on_disconnect: Callable[[], None],
    ) -> BrowserContext:
        def mark_exit() -> None:
            self._exited.set()
            on_exit()

        def mark_disconnect(_: object) -> None:
            self._disconnected.set()
            on_disconnect()

        self._pw = await async_playwright().start()
        browser = cfg.browser
        exe = browser.executable_path
        if (
            stop.is_set()
            or not os.path.samestat(profile_info, profile.lstat())
            or os.path.lexists(profile / "SingletonLock")
        ):
            raise ValueError(BLOCKED)
        self._attempted = True
        context = await self._pw.chromium.launch_persistent_context(
            profile,
            headless=False,
            chromium_sandbox=True,
            executable_path=os.path.expanduser(exe) if exe else None,
            channel=None if exe else browser.channel,
            viewport={"width": browser.viewport.width, "height": browser.viewport.height},
            handle_sigint=False,
            handle_sighup=False,
            handle_sigterm=False,
        )
        self._context_open = True
        chrome = context.browser
        if not chrome:
            context.on("close", mark_disconnect)
            raise ValueError(BLOCKED)
        chrome.on("disconnected", mark_disconnect)
        self._cdp = await chrome.new_browser_cdp_session()
        processes = await self._cdp.send("SystemInfo.getProcessInfo")
        (pid,) = [p["id"] for p in processes["processInfo"] if p["type"] == "browser"]
        identity, handle = pin_browser(pid, profile)
        loop = asyncio.get_running_loop()
        self._loop = loop
        self._handle = handle
        loop.add_reader(handle, mark_exit)
        self._pinned = True
        on_pinned(identity)
        return context

    async def close(self, *, on_unresolved: Callable[[], None]) -> bool:
        if self._cdp and not self._exited.is_set() and not self._disconnected.is_set():
            with suppress(Error, TimeoutError):
                async with asyncio.timeout(5):
                    await self._cdp.send("Browser.close")
        if self._pinned:
            try:
                await asyncio.wait_for(self._exited.wait(), 15)
            except TimeoutError:
                on_unresolved()
                await self._exited.wait()
        elif self._context_open and not self._disconnected.is_set():
            on_unresolved()
            await self._disconnected.wait()
        if self._handle is not None:
            if self._loop is not None:
                with suppress(Exception):
                    self._loop.remove_reader(self._handle)
            os.close(self._handle)
            self._handle = None
        if self._pw:
            await self._pw.stop()
            self._pw = None
        return self._exited.is_set()


class _Guard(ExitStack):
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


class Owner:
    def __init__(
        self,
        reg: Registry,
        cfg: WorkspaceConfig,
        hello: Hello,
        starter: int,
        *,
        chrome: ChromePort | None = None,
    ):
        if hello.identity is None:
            raise ValueError(BLOCKED)
        self.reg = reg
        self.cfg = cfg
        self.record = Record(hello.identity, Process.read(os.getpid()))
        self.challenge = hello.challenge
        self.starter = starter
        self._chrome: ChromePort = chrome or PlaywrightChrome()
        self._generations = count(secrets.randbits(40) + 1)
        self.attached: asyncio.StreamWriter | None = None
        self.releasing: asyncio.StreamWriter | None = None
        self.connections: set[asyncio.StreamWriter] = set()
        self.stop = asyncio.Event()
        self.idle = asyncio.Event()
        self.idle.set()
        self.resources = ExitStack()
        self._conn: sqlite3.Connection | None = None
        self._context: BrowserContext | None = None
        self._live: LivePage | None = None
        self._prior: Counter[str] = Counter()
        self._login_required = False
        self._verified_reset = False
        self._reset_error: str | None = None
        self._profile: Path
        self._profile_info: os.stat_result

    @property
    def live(self) -> LivePage | None:
        return self._live

    def _pinned(self, identity: Process) -> None:
        self.record = msgspec.structs.replace(self.record, chrome=identity)
        self.reg.publish(self.record)

    def _boundary(self) -> None:
        if self._live:
            self._prior.update(self._live.checkpoint("client or operation changed"))

    def stopped(self) -> str | None:
        if self._login_required:
            return LOGIN
        if self._verified_reset:
            return RESET
        if self._live is None:
            return self._reset_error or RESET
        if self._live.check_expiry():
            return SAVED_EXPIRY
        if self._live.stopped:
            return TAB_STOP
        if self._live.is_closed or self._live.outside_app:
            self._reset_error = RESET
        return self._reset_error

    async def start_page(self, login: bool, notice: Callable[[str], None]) -> None:
        if DATABASE.is_symlink() or DATABASE.parent.is_symlink():
            raise ValueError(SETUP)
        self._profile = self.resources.enter_context(auth.profile(self.cfg, login))
        self._profile_info = self._profile.lstat()
        self._conn = self.resources.enter_context(closing(db.connect(DATABASE)))
        # Never cancel Chrome halfway through launch: establish ownership before unwinding.
        opening = asyncio.create_task(
            self._chrome.launch(
                self.cfg,
                self._profile,
                self._profile_info,
                stop=self.stop,
                on_pinned=self._pinned,
                on_exit=self.stop.set,
                on_disconnect=self.stop.set,
            )
        )
        try:
            context = await asyncio.shield(opening)
        except asyncio.CancelledError:
            self.stop.set()
            await opening
            raise
        self._context = context
        page = await auth.initial_page(context, login, notice)
        self._live = LivePage(self.cfg, self._conn, page, self._generations)

    async def swap(self, cfg: WorkspaceConfig) -> None:
        assert self._context is not None and self._live is not None and self._conn is not None  # noqa: S101
        reason = self.stopped()
        if self._login_required or (self._live.expired and not self._verified_reset):
            raise ValueError(reason or SAVED_EXPIRY)
        self._reset_error = RESET
        self._boundary()
        old_live = self._live
        old = self._context.pages
        async with asyncio.timeout(30):
            with _Guard(self._context, swapping=True) as guard:
                with old_live.paused():
                    new = await self._context.new_page()
                    guard.check(new, [*old, new])
                    await old_live.close()
                    guard.check(new, [*old, new])
                    for page in old:
                        await page.close()
                        guard.check(new, [p for p in old if not p.is_closed()] + [new])
                    self._prior.update(old_live.checkpoint("client or operation changed"))
                    if new.url != "about:blank" or not await new.evaluate("!opener && history.length === 1"):
                        raise ValueError(RESET)
                    self.cfg = cfg
                    self._live = LivePage(cfg, self._conn, new, self._generations)
                    guard.check(new, [new])
        self._reset_error = None
        self._verified_reset = False

    async def _personal_login(self, guard: _Guard, notice: Callable[[str], None]) -> None:
        assert self._context is not None and self._live is not None  # noqa: S101
        tab = await self._context.new_page()
        try:
            guard.check(tab, [self._live.page, tab])
            notice("Sign in personally in the new tab, then close that tab when ready. Do not close Chrome.")
            response = await tab.goto(self.cfg.app.base_url, wait_until="domcontentloaded")
            if not response or not response.ok:
                raise ValueError(LOGIN)
            while not tab.is_closed():
                if guard.unexpected:
                    raise ValueError(LOGIN)
                await asyncio.sleep(0.1)
            if self._context.pages != [self._live.page]:
                notice("Close the extra tabs to finish sign-in.")
            while self._context.pages != [self._live.page]:
                if guard.unexpected:
                    raise ValueError(LOGIN)
                await asyncio.sleep(0.1)
        finally:
            if not tab.is_closed():
                await tab.close()

    async def verify(self, login: bool, notice: Callable[[str], None]) -> str:
        assert self._context is not None and self._live is not None  # noqa: S101
        if self._login_required and not login:
            raise ValueError(LOGIN)
        if self._context.pages != [self._live.page]:
            raise ValueError(TAB_STOP)
        self._boundary()
        self._login_required = True
        with _Guard(self._context, swapping=False) as guard:
            with self._live.paused():
                try:
                    if login:
                        await self._personal_login(guard, notice)
                        guard.created.clear()
                    tab = await self._context.new_page()
                    try:
                        guard.check(tab, [self._live.page, tab])
                        status = await auth.verify_page(tab, self.cfg.app)
                        guard.check(tab, [self._live.page, tab])
                    finally:
                        await tab.close()
                    guard.check(tab, [self._live.page])
                finally:
                    self._boundary()
        if status == "VALID":
            self._login_required = False
            if login or self.stopped() == SAVED_EXPIRY:
                self._verified_reset = True
        return status

    async def _tool(self, request: Request, cfg: WorkspaceConfig) -> Reply:
        assert self._live is not None  # noqa: S101
        if request.action == "reset":
            await self.swap(cfg)
            reply = Reply("Shared browser. Replaced managed tabs. Verify sign-in and workspace selection.")
        elif reason := self.stopped():
            self._live.clear_snapshot()
            return Reply(error=reason, detach=self._live.expired)
        elif request.action == "snapshot":
            args = msgspec.convert(request.args, type=Snapshot)
            reply = Reply(await self._live.snapshot(args))
            if reason := self.stopped():
                self._live.clear_snapshot()
                return Reply(error=reason, detach=self._live.expired)
        elif request.action == "act":
            act = msgspec.convert(request.args, type=Act)
            result = await self._live.act(act)
            if reason := self.stopped():
                self._live.clear_snapshot()
                result = msgspec.structs.replace(
                    result, ok=False, error=reason, auth_expired=self._live.expired
                )
            reply = Reply(result=result, detach=self._live.expired)
        else:
            raise ValueError(RESET)
        if self._prior:
            summary = PRIOR + " ".join(f"{k}={v}" for k, v in sorted(self._prior.items()))
            if reply.result:
                reply.result = msgspec.structs.replace(reply.result, prior_activity=summary)
            else:
                reply.text += "\n" + summary
        return reply

    def settings(self, request: Request, attached: bool) -> WorkspaceConfig:
        try:
            cfg = load_config()
        except (OSError, ValueError) as exc:
            if attached and request.action in ("snapshot", "act"):
                return self.cfg
            raise ValueError(SETUP) from exc
        if Identity.current(cfg, self.record.identity.build) != self.record.identity:
            raise ValueError(MISMATCH)
        require_native(cfg)
        return cfg

    async def perform(self, request: Request, writer: asyncio.StreamWriter) -> Reply:
        def notice(text: str) -> None:
            send(writer, Reply(text, notice=True))

        login = request.action == "login"
        control = request.action in ("status", "login")
        try:
            cfg = self.settings(request, self.attached is writer)
            async with asyncio.timeout(auth.LOGIN_TIMEOUT if login else auth.LOGIN_TIMEOUT + 30):
                if not self._live:
                    await self.start_page(login, notice)
                if not self._live or self.stop.is_set():
                    raise ValueError(LOST)
                if not os.path.samestat(self._profile_info, self._profile.lstat()):
                    raise ValueError(BLOCKED)
                if control:
                    notice("Shared browser. The current page stays open.")
                    return Reply(await self.verify(login, notice))
                if self.attached is None:
                    self._boundary()
                    self.attached = writer
                return await self._tool(request, cfg)
        except (TimeoutError, Error, OSError, sqlite3.Error) as exc:
            if self._live:
                self._reset_error = RESET
            if login and isinstance(exc, TimeoutError):
                return Reply(error="Login timed out.")
            return Reply(error=LOGIN if control else RESET)
        except msgspec.ValidationError:
            return Reply(error=SETUP)
        except ValueError as exc:
            return Reply(error=str(exc))
        finally:
            if not self._live:
                self.stop.set()

    def authenticate(self, pid: int, hello: Hello) -> None:
        if hello.project != self.reg.project or hello.protocol != PROTOCOL:
            raise ValueError(BLOCKED)
        if hello.identity is not None and hello.identity != self.record.identity:
            raise ValueError(MISMATCH)
        if self.challenge:
            if pid != self.starter or not secrets.compare_digest(hello.challenge, self.challenge):
                raise ValueError(BUSY)
            if hello.identity is None:
                raise ValueError(BLOCKED)
            self.challenge = ""
        elif hello.challenge:
            raise ValueError(BLOCKED)

    async def dispatch(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, request: Request
    ) -> bool:
        tool = request.action in ("act", "snapshot", "reset")
        if self.stop.is_set() or not self.idle.is_set() or (tool and self.attached not in (None, writer)):
            send(writer, Reply(error=BUSY, detach=self.attached is not writer))
            return self.attached is writer
        if request.action == "release":
            self.releasing = writer
            self.stop.set()
            return False
        self.idle.clear()
        operation = asyncio.create_task(self.perform(request, writer))
        eof = asyncio.create_task(reader.read(1))
        stopping = asyncio.create_task(self.stop.wait())
        try:
            finished, _ = await asyncio.wait((operation, eof, stopping), return_when=asyncio.FIRST_COMPLETED)
            if operation not in finished or eof in finished:
                operation.cancel()
                with suppress(asyncio.CancelledError):
                    await operation
                if self._live:
                    self._reset_error = RESET
                    self._boundary()
                return False
            reply = operation.result()
            if self.attached is not writer:
                reply.detach = True
            send(writer, reply)
            async with asyncio.timeout(STARTUP):
                await writer.drain()
            if self._live and tool and not reply.error:
                self._prior.clear()
            return not reply.detach
        finally:
            eof.cancel()
            stopping.cancel()
            await asyncio.gather(eof, stopping, return_exceptions=True)
            self.idle.set()

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        first = False
        self.connections.add(writer)
        try:
            if self.stop.is_set():
                return
            async with asyncio.timeout(STARTUP):
                pid = peer(writer.get_extra_info("socket"))
                hello = msgspec.json.decode(await reader.readuntil(), type=Hello)
                first = bool(self.challenge)
                self.authenticate(pid, hello)
                send(writer, Reply("ready"))
                line = await reader.readuntil()
            while True:
                request = msgspec.json.decode(line, type=Request)
                if (request.action == "release") != (hello.identity is None) or (
                    request.args and request.action not in ("snapshot", "act")
                ):
                    raise ValueError(BLOCKED)
                if not self._live and not first:
                    raise ValueError(BUSY)
                first = False
                if not await self.dispatch(reader, writer, request):
                    break
                line = await reader.readuntil()
        except (OSError, EOFError, asyncio.LimitOverrunError, msgspec.DecodeError):
            pass
        except ValueError as exc:
            send(writer, Reply(error=str(exc), detach=True))
        finally:
            self.connections.discard(writer)
            if first and not self.challenge and not self._live and self.idle.is_set():
                self.stop.set()
            if writer is self.attached:
                self.attached = None
                if self._live:
                    self._boundary()
            if writer is not self.releasing:
                writer.close()

    def finish_release(self, error: str = "") -> None:
        if self.releasing:
            with suppress(OSError):
                send(self.releasing, Reply("Shared browser closed.", error=error))
            self.releasing.close()
            self.releasing = None

    async def shutdown(self) -> None:
        await self.idle.wait()
        if self._live:
            with suppress(Error):
                await self._live.close()
        exited = await self._chrome.close(on_unresolved=lambda: self.finish_release(UNRESOLVED))
        if self._chrome.attempted:
            if not exited or not os.path.samestat(self._profile_info, self._profile.lstat()):
                raise ValueError(UNRESOLVED)
            if os.path.lexists(self._profile / "SingletonLock"):
                self.reg.publish(msgspec.structs.replace(self.record, chrome_exit_observed=True))
                raise ValueError(UNRESOLVED)
        self.reg.forget()

    async def run(self, listener: socket.socket, starter: socket.socket) -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            loop.add_signal_handler(sig, self.stop.set)
        options: dict[str, Any] = {"cleanup_socket": False} if sys.version_info >= (3, 13) else {}
        self.reg.publish(self.record)
        with self.resources:
            async with await asyncio.start_unix_server(
                self.handle, sock=listener, limit=LIMIT, **options
            ) as server:
                startup = loop.call_later(STARTUP, lambda: self.stop.set() if self.challenge else None)
                try:
                    starter.sendall(b"1")
                    starter.close()
                    await self.stop.wait()
                finally:
                    startup.cancel()
                    server.close()
                    await self.idle.wait()
                    for writer in self.connections:
                        if writer is not self.releasing:
                            writer.close()
                    try:
                        await self.shutdown()
                        self.finish_release()
                    finally:
                        self.finish_release(UNRESOLVED)


def bootstrap(lock: int, channel: int, build: str) -> int:
    reg = Registry()
    with socket.socket(fileno=channel) as starter:
        starter.settimeout(STARTUP)
        pid = peer(starter)
        hello = msgspec.json.decode(starter.recv(65537, socket.MSG_WAITALL), type=Hello)
        cfg = load_config()
        require_native(cfg)
        reg.check_start(lock)
        if (
            hello.identity != Identity.current(cfg, build)
            or hello.project != reg.project
            or hello.protocol != PROTOCOL
            or len(hello.challenge) != 64
        ):
            raise ValueError(MISMATCH)
        if os.fork():
            return 0
        try:
            with reg.listen() as listener:
                owner = Owner(reg, cfg, hello, pid)
                asyncio.run(owner.run(listener, starter))
        finally:
            os.close(lock)
    return 0
