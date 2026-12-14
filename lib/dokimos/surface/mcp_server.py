"""Newline-delimited MCP over the parent process's pipes."""

import asyncio
import signal
import sqlite3
import sys
from contextlib import redirect_stdout
from pathlib import Path
from typing import Annotated, Any, get_args

import msgspec
from cryptography.fernet import InvalidToken
from playwright.async_api import Error

from dokimos import __version__
from dokimos.browser.session import LOGIN, BrowserSession
from dokimos.core.config import load_config
from dokimos.core.models import MacroStep
from dokimos.store import db


class Act(msgspec.Struct, forbid_unknown_fields=True):
    steps: Annotated[list[MacroStep], msgspec.Meta(min_length=1, max_length=20)]
    run_id: str = "local"
    screenshot: bool = False
    save_macro: str | None = None


class Snapshot(msgspec.Struct, forbid_unknown_fields=True):
    scope: str | None = None
    max_lines: int = 55
    cursor: str | None = None


class Reset(msgspec.Struct, forbid_unknown_fields=True):
    reload_auth: bool = True


ARGUMENTS = {"browser_act": Act, "browser_snapshot": Snapshot, "browser_reset": Reset}
STRING = {"type": "string"}
BOOL = {"type": "boolean"}
STEP = {
    "op": {"enum": get_args(msgspec.structs.fields(MacroStep)[0].type)},
    "target": STRING,
    "value": STRING,
    "scope": STRING,
    "save_as": STRING,
}
TOOLS = [
    {
        "name": "browser_act",
        "inputSchema": {
            "type": "object",
            "required": ["steps"],
            "properties": {
                "steps": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 20,
                    "items": {"type": "object", "properties": STEP, "required": ["op"]},
                },
                "run_id": STRING,
                "screenshot": BOOL,
                "save_macro": STRING,
            },
        },
    },
    {
        "name": "browser_snapshot",
        "inputSchema": {
            "type": "object",
            "properties": {"scope": STRING, "cursor": STRING, "max_lines": {"type": "integer"}},
        },
    },
    {
        "name": "browser_reset",
        "inputSchema": {"type": "object", "properties": {"reload_auth": BOOL}},
    },
]


def content(text: str, failed: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": failed}


class Server:
    def __init__(self, database: Path):
        self.database = database
        self.session: BrowserSession | None = None

    async def call(self, args: Act | Snapshot | Reset) -> dict[str, Any]:
        if self.session is None:
            try:
                self.session = BrowserSession(load_config(), db.connect(self.database))
            except (OSError, sqlite3.Error, ValueError):
                return content("Run /dokimos:setup and check .dokimos/config.toml.", True)
        try:
            if isinstance(args, Reset):
                await self.session.reset(args.reload_auth)
                return content("Browser reset. Verify the active selection before continuing.")
            if isinstance(args, Snapshot):
                return content(await self.session.snapshot(args.scope, args.max_lines, args.cursor))
            result = await self.session.act(**msgspec.structs.asdict(args))
            return content(msgspec.json.encode(result).decode(), not result.ok)
        except (InvalidToken, PermissionError):
            return content(LOGIN, True)
        except ValueError as exc:
            return content(str(exc), True)
        except (Error, OSError, sqlite3.Error):
            return content("Run /dokimos:setup to check the browser connection.", True)

    async def reply(self, line: bytes) -> dict[str, Any] | None:
        response: dict[str, Any] = {"jsonrpc": "2.0", "id": None}

        def error(code: int, message: str) -> dict[str, Any]:
            return {**response, "error": {"code": code, "message": message}}

        try:
            request = msgspec.json.decode(line)
        except msgspec.DecodeError:
            return error(-32700, "Parse error")
        if not isinstance(request, dict) or request.get("jsonrpc") != "2.0":
            return error(-32600, "Invalid request")
        method = request.get("method")
        if not isinstance(method, str):
            return error(-32600, "Invalid request")
        if "id" not in request:
            return None  # Includes notifications/initialized.
        if type(request["id"]) not in (int, str):
            return error(-32600, "Invalid id")
        response["id"] = request["id"]
        params = request.get("params", {})
        if not isinstance(params, dict):
            return error(-32602, "Invalid params")
        if method == "initialize":
            response["result"] = {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "dokimos", "version": __version__},
            }
        elif method == "ping":
            response["result"] = {}
        elif method == "tools/list":
            response["result"] = {"tools": TOOLS}
        elif method == "tools/call":
            name = params.get("name")
            if not isinstance(name, str) or name not in ARGUMENTS:
                return error(-32602, "Unknown tool")
            try:
                args = msgspec.convert(params.get("arguments", {}), type=ARGUMENTS[name])
            except msgspec.ValidationError:
                return error(-32602, "Invalid tool arguments")
            response["result"] = await self.call(args)
        else:
            return error(-32601, "Method not found")
        return response


async def _serve(server: Server) -> None:
    loop = asyncio.get_running_loop()
    main = asyncio.current_task()
    if main is None:
        raise RuntimeError("Missing server task")
    cancel = main.cancel

    class Input(asyncio.StreamReader):
        timer: asyncio.TimerHandle | None = None

        def feed_eof(self) -> None:
            super().feed_eof()
            # Interrupt a pending navigation if the client disappears mid-call.
            self.timer = loop.call_later(0.5, cancel)

    reader = Input(limit=1024 * 1024)
    pipe, _ = await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin.buffer)
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, cancel)
    output = sys.stdout.buffer
    try:
        with redirect_stdout(sys.stderr):
            while line := await reader.readline():
                response = await server.reply(line)
                if response is not None:
                    output.write(msgspec.json.encode(response) + b"\n")
                    output.flush()
    except (asyncio.CancelledError, BrokenPipeError):
        pass
    finally:
        if reader.timer:
            reader.timer.cancel()
        pipe.close()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.remove_signal_handler(sig)
        if server.session:
            try:
                await server.session.close()
            finally:
                server.session.conn.close()


def run(database: Path) -> int:
    asyncio.run(_serve(Server(database)))
    return 0
