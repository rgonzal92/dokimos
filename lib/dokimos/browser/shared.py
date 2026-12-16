"""Typed, local-only protocol used by MCP and the shared browser controls."""

import asyncio
import os
import secrets
import socket
import sys
from pathlib import Path
from typing import Annotated, Any, Literal

import msgspec

from dokimos.browser import auth
from dokimos.browser.registry import (
    BLOCKED,
    BUSY,
    MISMATCH,
    PROTOCOL,
    Identity,
    Process,
    Registry,
    peer,
    require_native,
)
from dokimos.core.config import WorkspaceConfig
from dokimos.core.models import MacroStep, StepResult

STARTUP = 8
LIMIT = 2 * 1024 * 1024
LOST = "Shared connection lost. Outcome unknown. Never replay. Check /dokimos:setup."
SETUP = "Run /dokimos:setup and check .dokimos/config.toml."
ENVIRONMENT = (
    "HOME",
    "PATH",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "DISPLAY",
    "XAUTHORITY",
    "WAYLAND_DISPLAY",
    "XDG_RUNTIME_DIR",
    "DBUS_SESSION_BUS_ADDRESS",
    "TMPDIR",
)


class Act(msgspec.Struct, forbid_unknown_fields=True):
    steps: Annotated[list[MacroStep], msgspec.Meta(min_length=1, max_length=20)]
    run_id: str = "local"
    screenshot: bool = False
    save_macro: str | None = None


class Snapshot(msgspec.Struct, forbid_unknown_fields=True):
    scope: str | None = None
    max_lines: int = 55
    cursor: str | None = None
    find: str | None = None


class Reset(msgspec.Struct, forbid_unknown_fields=True):
    reload_auth: bool = True


class Hello(msgspec.Struct, forbid_unknown_fields=True):
    project: str
    identity: Identity | None
    challenge: str = ""
    protocol: int = PROTOCOL


class Request(msgspec.Struct, forbid_unknown_fields=True):
    action: Literal["act", "snapshot", "reset", "status", "login", "release"]
    args: dict[str, Any] = {}

    @classmethod
    def tool(cls, args: Act | Snapshot | Reset) -> "Request":
        if isinstance(args, Reset):
            if not args.reload_auth:
                raise ValueError(SETUP)
            return cls("reset")
        return cls("act" if isinstance(args, Act) else "snapshot", msgspec.structs.asdict(args))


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


async def receive(reader: asyncio.StreamReader) -> Reply:
    line = await reader.readuntil(b"\n")
    return msgspec.json.decode(line, type=Reply)


async def _start(lock: int, hello: Hello) -> None:
    env = {key: os.environ[key] for key in ENVIRONMENT if key in os.environ}
    env["PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD"] = "1"
    root = Path(__file__).resolve().parents[2]
    starter, child = socket.socketpair()
    with starter, child:
        starter.setblocking(False)
        loop = asyncio.get_running_loop()
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-IB",
            str(root),
            "--shared-owner",
            str(lock),
            str(child.fileno()),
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
            raise ValueError("Could not start the shared browser owner. Check /dokimos:setup.")


class Client:
    """Only an established browser client keeps this connection between calls."""

    def __init__(self, cfg: WorkspaceConfig | None, build: str = ""):
        self.cfg = cfg
        self.build = build
        self.reader: asyncio.StreamReader
        self.writer: asyncio.StreamWriter | None = None
        self.lost = False

    def close(self) -> None:
        if self.writer:
            self.writer.close()
            self.writer = None

    async def _connect(self, reg: Registry, request: Request) -> bool:
        identity = Identity.current(self.cfg, self.build) if self.cfg else None
        hello = Hello(reg.project, identity)
        with reg.gate() as lock:
            if lock is not None:
                if identity is None:
                    return False
                if self.cfg and request.action != "login":
                    with auth.profile(self.cfg):
                        pass
                hello.challenge = secrets.token_hex(32)
                await _start(lock, hello)
            try:
                info = reg.check_socket()
                record = reg.read()
            except FileNotFoundError as exc:
                raise ValueError(BUSY) from exc
            if identity and record.identity != identity:
                raise ValueError(MISMATCH)
            with reg.address() as address:
                self.reader, self.writer = await asyncio.open_unix_connection(address, limit=LIMIT)
            pid = peer(self.writer.get_extra_info("socket"))
            if (
                pid != record.owner.pid
                or Process.read(pid).start != record.owner.start
                or not os.path.samestat(info, reg.check_socket())
            ):
                raise ValueError(BLOCKED)
            send(self.writer, hello)
            ack = await receive(self.reader)
            if ack.error or ack.text != "ready":
                raise ValueError(ack.error or BLOCKED)
        return True

    async def call(self, request: Request) -> Reply:
        if self.lost:
            raise ValueError(LOST)
        if self.cfg:
            require_native(self.cfg)
        elif request.action != "release":
            raise ValueError(BLOCKED)
        reg = Registry()
        try:
            if not self.writer:
                async with asyncio.timeout(STARTUP):
                    if not await self._connect(reg, request):
                        return Reply("No registered shared owner. Profile safety unchecked.")
            if self.writer is None:
                raise ValueError(LOST)
            send(self.writer, request)
            async with asyncio.timeout(auth.LOGIN_TIMEOUT + 45):
                while (reply := await receive(self.reader)).notice:
                    print(reply.text, flush=True)
            if reply.detach or request.action in ("login", "status", "release"):
                self.close()
            if request.action == "release" and not reply.error:
                async with asyncio.timeout(STARTUP):
                    while True:
                        with reg.gate() as fd:
                            if fd is not None:
                                break
                        await asyncio.sleep(0.03)
            return reply
        except (OSError, EOFError, asyncio.LimitOverrunError, msgspec.DecodeError) as exc:
            self.lost = True
            self.close()
            raise ValueError(LOST) from exc
        except BaseException:
            self.close()
            raise


def control(action: str, cfg: WorkspaceConfig | None = None, build: str = "") -> int:
    async def run() -> Reply:
        client = Client(cfg, build)
        try:
            return await client.call(msgspec.convert({"action": action}, type=Request))
        finally:
            client.close()

    try:
        reply = asyncio.run(run())
    except (ValueError, OSError) as exc:
        print(str(exc) if isinstance(exc, ValueError) else BLOCKED)
        return 1
    print(reply.error or reply.text)
    return int(bool(reply.error) or (action != "release" and reply.text != "VALID"))
