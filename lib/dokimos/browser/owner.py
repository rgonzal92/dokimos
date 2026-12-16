"""Detached owner of a single native Linux browser. Not a public command."""

import asyncio
import os
import secrets
import signal
import socket
import sqlite3
import sys
from collections.abc import Callable
from contextlib import ExitStack, closing, suppress
from pathlib import Path
from typing import Any

import msgspec
from playwright.async_api import BrowserContext, CDPSession, Error, Playwright, async_playwright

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
from dokimos.browser.shared import LIMIT, LOST, SETUP, STARTUP, Hello, Reply, Request, send
from dokimos.browser.shared_page import LOGIN, RESET, SharedPage
from dokimos.core.config import WorkspaceConfig, load_config
from dokimos.store import db

UNRESOLVED = "Shared browser cleanup unresolved. Do not remove locks. Use /dokimos:setup."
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


class Owner:
    def __init__(self, reg: Registry, cfg: WorkspaceConfig, hello: Hello, starter: int):
        if hello.identity is None:
            raise ValueError(BLOCKED)
        self.reg = reg
        self.cfg = cfg
        self.record = Record(hello.identity, Process.read(os.getpid()))
        self.challenge = hello.challenge
        self.starter = starter
        self.attached: asyncio.StreamWriter | None = None
        self.releasing: asyncio.StreamWriter | None = None
        self.connections: set[asyncio.StreamWriter] = set()
        self.stop = asyncio.Event()
        self.exited = asyncio.Event()
        self.disconnected = asyncio.Event()
        self.idle = asyncio.Event()
        self.idle.set()
        self.resources = ExitStack()
        self.session: SharedPage | None = None
        self.pw: Playwright | None = None
        self.cdp: CDPSession | None = None
        self.context_open = False
        self.attempted = False
        self.profile: Path
        self.profile_info: os.stat_result

    def _exit(self) -> None:
        self.exited.set()
        self.stop.set()

    def _lost(self, _: object) -> None:
        self.disconnected.set()
        self.stop.set()

    async def launch(self) -> BrowserContext:
        self.pw = await async_playwright().start()
        browser = self.cfg.browser
        exe = browser.executable_path
        if (
            self.stop.is_set()
            or not os.path.samestat(self.profile_info, self.profile.lstat())
            or os.path.lexists(self.profile / "SingletonLock")
        ):
            raise ValueError(BLOCKED)
        self.attempted = True
        context = await self.pw.chromium.launch_persistent_context(
            self.profile,
            headless=False,
            chromium_sandbox=True,
            executable_path=os.path.expanduser(exe) if exe else None,
            channel=None if exe else browser.channel,
            viewport={"width": browser.viewport.width, "height": browser.viewport.height},
            handle_sigint=False,
            handle_sighup=False,
            handle_sigterm=False,
        )
        self.context_open = True
        chrome = context.browser
        if not chrome:
            context.on("close", self._lost)
            raise ValueError(BLOCKED)
        chrome.on("disconnected", self._lost)
        self.cdp = await chrome.new_browser_cdp_session()
        processes = await self.cdp.send("SystemInfo.getProcessInfo")
        (pid,) = [p["id"] for p in processes["processInfo"] if p["type"] == "browser"]
        identity, handle = pin_browser(pid, self.profile)
        loop = asyncio.get_running_loop()
        self.resources.callback(os.close, handle)
        loop.add_reader(handle, self._exit)
        self.resources.callback(loop.remove_reader, handle)
        self.record = msgspec.structs.replace(self.record, chrome=identity)
        self.reg.publish(self.record)
        return context

    async def start_page(self, login: bool, notice: Callable[[str], None]) -> None:
        if DATABASE.is_symlink() or DATABASE.parent.is_symlink():
            raise ValueError(SETUP)
        self.profile = self.resources.enter_context(auth.profile(self.cfg, login))
        self.profile_info = self.profile.lstat()
        conn = self.resources.enter_context(closing(db.connect(DATABASE)))
        # Never cancel Chrome halfway through launch: establish ownership before unwinding.
        opening = asyncio.create_task(self.launch())
        try:
            context = await asyncio.shield(opening)
        except asyncio.CancelledError:
            self.stop.set()
            await opening
            raise
        page = await auth.initial_page(context, login, notice)
        self.session = SharedPage(self.cfg, conn, page)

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
                if not self.session:
                    await self.start_page(login, notice)
                page = self.session
                if not page or self.stop.is_set():
                    raise ValueError(LOST)
                if not os.path.samestat(self.profile_info, self.profile.lstat()):
                    raise ValueError(BLOCKED)
                if control:
                    notice("Shared browser. The current page stays open.")
                    status = await page.verify(login, notice)
                    return Reply(status)
                if self.attached is None:
                    page.boundary()
                    self.attached = writer
                return await page.tool(request, cfg)
        except (TimeoutError, Error, OSError, sqlite3.Error) as exc:
            if self.session:
                self.session.reset_error = RESET
            if login and isinstance(exc, TimeoutError):
                return Reply(error="Login timed out.")
            return Reply(error=LOGIN if control else RESET)
        except msgspec.ValidationError:
            return Reply(error=SETUP)
        except ValueError as exc:
            return Reply(error=str(exc))
        finally:
            if not self.session:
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
                if self.session:
                    self.session.reset_error = RESET
                    self.session.boundary()
                return False
            reply = operation.result()
            if self.attached is not writer:
                reply.detach = True
            send(writer, reply)
            async with asyncio.timeout(STARTUP):
                await writer.drain()
            if self.session and tool and not reply.error:
                self.session.prior.clear()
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
                if not self.session and not first:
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
            if first and not self.challenge and not self.session and self.idle.is_set():
                self.stop.set()
            if writer is self.attached:
                self.attached = None
                if self.session:
                    self.session.boundary()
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
        if self.session:
            with suppress(Error):
                await self.session.dispose()
        if self.cdp and not self.exited.is_set() and not self.disconnected.is_set():
            with suppress(Error, TimeoutError):
                async with asyncio.timeout(5):
                    await self.cdp.send("Browser.close")
        if self.record.chrome:
            try:
                await asyncio.wait_for(self.exited.wait(), 15)
            except TimeoutError:
                self.finish_release(UNRESOLVED)
                await self.exited.wait()
        elif self.context_open and not self.disconnected.is_set():
            self.finish_release(UNRESOLVED)
            await self.disconnected.wait()
        if self.pw:
            await self.pw.stop()
        if self.attempted:
            if not self.exited.is_set() or not os.path.samestat(self.profile_info, self.profile.lstat()):
                raise ValueError(UNRESOLVED)
            if os.path.lexists(self.profile / "SingletonLock"):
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
