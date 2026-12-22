"""Typed, local-only protocol used by MCP and the Shared Browser controls."""

import asyncio
import os
import secrets
import socket
import sys
from collections.abc import Awaitable, Callable
from contextlib import closing
from pathlib import Path
from typing import Literal

import msgspec

from dokimos.browser import auth
from dokimos.browser.shared import registry
from dokimos.core.config import WorkspaceConfig
from dokimos.core.models import Act, Command, Reset, Snapshot, StepResult

STARTUP = 8
LIMIT = 2 * 1024 * 1024
LOST = "Shared connection lost. Outcome unknown. Never replay. Check /dokimos:setup."
ENVIRONMENT = (
    "HOME PATH LANG LC_ALL LC_CTYPE DISPLAY XAUTHORITY WAYLAND_DISPLAY"
    " XDG_RUNTIME_DIR DBUS_SESSION_BUS_ADDRESS TMPDIR"
).split()


class Hello(msgspec.Struct, forbid_unknown_fields=True):
    project: str
    identity: registry.Identity | None
    challenge: str = ""
    protocol: int = registry.PROTOCOL


class Request(msgspec.Struct, forbid_unknown_fields=True, omit_defaults=True):
    action: Literal["act", "snapshot", "reset", "status", "login", "release"]
    act: Act | None = None
    snapshot: Snapshot | None = None

    @classmethod
    def tool(cls, args: Command) -> "Request":
        if isinstance(args, Reset):
            if not args.reload_auth:
                raise ValueError(auth.SETUP)
            return cls("reset")
        if isinstance(args, Act):
            return cls("act", act=args)
        return cls("snapshot", snapshot=args)


class Reply(msgspec.Struct, forbid_unknown_fields=True, omit_defaults=True):
    text: str = ""
    result: StepResult | None = None
    error: str = ""
    notice: bool = False
    detach: bool = False


def send(writer: asyncio.StreamWriter, message: Hello | Request | Reply) -> None:
    data = msgspec.json.encode(message)
    if len(data) > LIMIT:
        raise ValueError(LOST)
    writer.write(data + b"\n")


async def receive[T](reader: asyncio.StreamReader, kind: type[T]) -> T:
    return msgspec.json.decode(await reader.readuntil(b"\n"), type=kind)


async def _start(lock: int, hello: Hello, root: Path) -> None:
    env = {key: os.environ[key] for key in ENVIRONMENT if key in os.environ}
    env["PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD"] = "1"
    starter, child = socket.socketpair()
    with starter, child:
        starter.setblocking(False)
        loop = asyncio.get_running_loop()
        cmd = [sys.executable, "-IB", str(root), "--shared-owner", str(lock), str(child.fileno())]
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True,
            pass_fds=(lock, child.fileno()),
            umask=0o077,
        )
        child.close()
        await loop.sock_sendall(starter, msgspec.json.encode(hello))
        starter.shutdown(socket.SHUT_WR)
        if await proc.wait() or await loop.sock_recv(starter, 1) != b"1":
            raise ValueError("Could not start the Shared Browser owner. Check /dokimos:setup.")


class HostPort(msgspec.Struct, frozen=True):
    start_owner: Callable[[int, Hello, Path], Awaitable[None]] = _start
    startup_timeout: float = STARTUP
    check_host: Callable[[WorkspaceConfig], None] = auth.require_native
    on_notice: Callable[[str], None] | None = None


DEFAULT_HOST = HostPort()


class Client:
    """Only an established browser client keeps this connection between calls."""

    def __init__(
        self,
        cfg: WorkspaceConfig | None,
        build: str = "",
        *,
        plugin_root: Path | None = None,
        host: HostPort = DEFAULT_HOST,
    ):
        self.cfg, self.build, self._host = cfg, build, host
        self._root = plugin_root or Path(__file__).resolve().parents[3]
        self.reader: asyncio.StreamReader
        self.writer: asyncio.StreamWriter | None = None
        self.lost = False

    def close(self) -> None:
        if self.writer:
            self.writer.close()
            self.writer = None

    async def _connect(self, reg: registry.Registry, request: Request) -> bool:
        identity = registry.Identity.current(self.cfg, self.build) if self.cfg else None
        hello = Hello(reg.project, identity)
        with reg.gate() as lock:
            if lock is not None:
                if identity is None:
                    return False
                if self.cfg and request.action != "login":
                    with auth.profile(self.cfg):
                        pass
                hello.challenge = secrets.token_hex(32)
                await self._host.start_owner(lock, hello, self._root)
            try:
                info = reg.check_socket()
                record = reg.read()
            except FileNotFoundError as exc:
                raise ValueError(registry.BUSY) from exc
            if identity and record.identity != identity:
                raise ValueError(registry.MISMATCH)
            with reg.address() as address:
                self.reader, self.writer = await asyncio.open_unix_connection(address, limit=LIMIT)
            pid = registry.peer(self.writer.get_extra_info("socket"))
            if (
                pid != record.owner.pid
                or registry.Process.read(pid).start != record.owner.start
                or not os.path.samestat(info, reg.check_socket())
            ):
                raise ValueError(registry.BLOCKED)
            send(self.writer, hello)
            ack = await receive(self.reader, Reply)
            if ack.error or ack.text != "ready":
                raise ValueError(ack.error or registry.BLOCKED)
        return True

    async def _wait_released(self, reg: registry.Registry) -> None:
        async with asyncio.timeout(self._host.startup_timeout):
            while True:
                with reg.gate() as fd:
                    if fd is not None:
                        return
                await asyncio.sleep(0.03)

    async def _read_reply(self, reg: registry.Registry, request: Request) -> Reply:
        async with asyncio.timeout(auth.LOGIN_TIMEOUT + 45):
            while (reply := await receive(self.reader, Reply)).notice:
                if self._host.on_notice:
                    self._host.on_notice(reply.text)
        if reply.detach or request.action in ("login", "status", "release"):
            self.close()
        if request.action == "release" and not reply.error:
            await self._wait_released(reg)
        return reply

    async def call(self, request: Request) -> Reply:
        if self.lost:
            raise ValueError(LOST)
        if self.cfg:
            self._host.check_host(self.cfg)
        elif request.action != "release":
            raise ValueError(registry.BLOCKED)
        reg = registry.Registry()
        try:
            if not self.writer:
                async with asyncio.timeout(self._host.startup_timeout):
                    if not await self._connect(reg, request):
                        return Reply("No registered shared owner. Profile safety unchecked.")
            if self.writer is None:
                raise ValueError(LOST)
            send(self.writer, request)
            return await self._read_reply(reg, request)
        except (OSError, EOFError, asyncio.LimitOverrunError, msgspec.DecodeError) as exc:
            self.lost = True
            self.close()
            raise ValueError(LOST) from exc
        except BaseException:
            self.close()
            raise


def control(
    action: str,
    cfg: WorkspaceConfig | None = None,
    build: str = "",
    *,
    on_notice: Callable[[str], None] | None = None,
) -> auth.ControlResult:
    async def run() -> Reply:
        with closing(Client(cfg, build, host=HostPort(on_notice=on_notice))) as client:
            return await client.call(msgspec.convert({"action": action}, type=Request))

    try:
        reply = asyncio.run(run())
    except (ValueError, OSError) as exc:
        return auth.ControlResult(str(exc) if isinstance(exc, ValueError) else registry.BLOCKED, False)
    text = reply.error or reply.text
    return auth.ControlResult(text, not reply.error and (action == "release" or reply.text == "VALID"))
