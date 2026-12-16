"""Newline-delimited MCP over the parent process's pipes."""

import asyncio
import re
import signal
import sqlite3
import sys
from contextlib import redirect_stdout
from pathlib import Path
from time import monotonic_ns
from typing import Any, get_args

import msgspec
from playwright.async_api import Error

from dokimos import __version__
from dokimos.browser.session import BrowserSession
from dokimos.browser.shared import SETUP, Client, Request
from dokimos.browser.shared import Act as Act
from dokimos.browser.shared import Reset as Reset
from dokimos.browser.shared import Snapshot as Snapshot
from dokimos.core.config import load_config
from dokimos.core.models import MacroStep
from dokimos.store import db
from dokimos.surface import build_info

ARGUMENTS = {"browser_act": Act, "browser_snapshot": Snapshot, "browser_reset": Reset}
STRING = {"type": "string"}
BOOL = {"type": "boolean"}
STEP = {
    "op": {"enum": get_args(msgspec.structs.fields(MacroStep)[0].type)},
    **{name: STRING.copy() for name in ("target", "value", "scope", "save_as")},
}
STEPS = {
    "type": "array",
    "minItems": 1,
    "maxItems": 20,
    "items": {"type": "object", "properties": STEP, "required": ["op"]},
}


def tool(name: str, **properties: Any) -> dict[str, Any]:
    required = {"required": ["steps"]} if "steps" in properties else {}
    schema = {"type": "object", **required, "properties": properties}
    hint = "Ask user to run /dokimos:test or /dokimos:explore. Record prerequisites first."
    if name == "browser_snapshot":
        hint += " Literal role/label find. Use cursor or info_only=true alone."
    return {"name": name, "description": hint, "inputSchema": schema}


TOOLS = [
    tool("browser_act", steps=STEPS, run_id=STRING, screenshot=BOOL, save_macro=STRING),
    tool(
        "browser_snapshot",
        scope=STRING,
        cursor=STRING,
        max_lines={"type": "integer"},
        find=STRING,
        info_only=BOOL,
    ),
    tool("browser_reset", reload_auth=BOOL),
]


def _argument_error(name: str, args: object, exc: msgspec.ValidationError) -> str:
    if name == "browser_act" and isinstance(args, dict) and "scope" in args:
        return "Move scope to steps[i].scope (string)."
    # Only return field names from our schema. Exception messages can contain scripts and arbitrary keys.
    match = re.search(r" - at `\$\.(steps\[\d+\]\.?)?(\w*)`$", str(exc))
    if match and match[1]:
        if match[2] in STEP and match[2] != "op":
            return f"Expected steps[i].{match[2]} (string)."
        return "Expected steps[i].op from the listed operations. Use target, value, scope or save_as."
    properties = next(t["inputSchema"]["properties"] for t in TOOLS if t["name"] == name)
    if match and match[2] in properties and match[2] != "steps":
        return f"Expected {match[2]} ({properties[match[2]]['type']})."
    if name == "browser_act":
        return "Expected steps (1–20 objects with op). Use steps[i].scope."
    return "Expected only the listed tool fields in an object."


def content(text: str, failed: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": failed}


def _measured(text: str, start: int) -> dict[str, Any]:
    size = len(text.encode())
    ms = (monotonic_ns() - start) // 1_000_000
    return content(f"{text}\nusage bytes={size} ms={ms}")


class Server:
    def __init__(self, database: Path):
        self.build = build_info()
        self.database = database
        self.session: BrowserSession | None = None
        self.shared: Client | None = None
        self.reset_error = ""

    async def prepare(self, args: Act | Snapshot | Reset) -> None:
        if not isinstance(args, Reset) and (self.session or self.shared):
            return
        if self.session:
            await self.session.close()
        cfg = load_config()
        if cfg.browser.shared and (not isinstance(args, Reset) or args.reload_auth):
            if self.session:
                self.session.conn.close()
                self.session = None
            if not self.shared or self.shared.lost:
                self.shared = Client(cfg, self.build)
        else:
            if self.shared:
                self.shared.close()
                self.shared = None
            if self.session:
                self.session.cfg = cfg
            else:
                self.session = BrowserSession(cfg, db.connect(self.database))

    async def call(self, args: Act | Snapshot | Reset) -> dict[str, Any]:
        start = monotonic_ns()

        def usage(body: bytes) -> tuple[int, int]:
            return len(body), (monotonic_ns() - start) // 1_000_000

        def measured(text: str) -> dict[str, Any]:
            return _measured(text, start)

        if self.reset_error and not isinstance(args, Reset):
            return content(self.reset_error, True)
        try:
            await self.prepare(args)
        except (OSError, sqlite3.Error, ValueError):
            if self.session:
                # Preserve the stopped session and its pending events until an explicit reset succeeds.
                self.session.reset_error = SETUP
            if self.shared:
                self.reset_error = SETUP
            return content(SETUP, True)
        try:
            self.reset_error = ""
            if self.shared:
                if isinstance(args, Reset):
                    self.reset_error = "Shared reset failed. Ask before retrying browser_reset."
                reply = await self.shared.call(Request.tool(args))
                if reply.error:
                    return content(reply.error, True)
                self.reset_error = ""
                if isinstance(args, Reset):
                    return measured(f"{self.build}\n{reply.text}")
                if isinstance(args, Snapshot):
                    return measured(reply.text)
                if reply.result is None:
                    return content(SETUP, True)
                result = reply.result
            elif not self.session:
                return content(SETUP, True)
            elif isinstance(args, Reset):
                pending = await self.session.reset(args.reload_auth)
                mode = "Saved profile" if args.reload_auth else "Temporary browser without saved sign-in"
                reset = (
                    f"Detached from shared mode. {mode} opened."
                    if self.session.cfg.browser.shared
                    else f"Closed any prior session on this connection. {mode} opened."
                )
                check = "Verify sign-in and workspace selection before protected actions."
                return measured(f"{self.build}\n{reset} {check}{pending}")
            elif isinstance(args, Snapshot):
                return measured(await self.session.snapshot(**msgspec.structs.asdict(args)))
            else:
                result = await self.session.act(**msgspec.structs.asdict(args))
            body = {k: v for k, v in msgspec.structs.asdict(result).items() if v is not msgspec.UNSET}
            body["usage"] = usage(msgspec.json.encode(body))
            return content(msgspec.json.encode(body).decode(), not result.ok)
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
                arguments = params.get("arguments", {})
                if name == "browser_snapshot" and isinstance(arguments, dict) and "info_only" in arguments:
                    start = monotonic_ns()
                    if len(arguments) != 1 or arguments["info_only"] is not True:
                        return error(-32602, "Use info_only=true alone.")
                    return response | {"result": _measured(self.build, start)}
                args = msgspec.convert(arguments, type=ARGUMENTS[name])
                if isinstance(args, Act) and any(step.op == "field_state" for step in args.steps):
                    if len(args.steps) != 1 or set(arguments["steps"][0]) != {"op", "target"}:
                        return response | {
                            "result": content("Use field_state alone with one target ref.", True)
                        }
            except msgspec.ValidationError as exc:
                return error(-32602, _argument_error(name, arguments, exc))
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
        if server.shared:
            server.shared.close()
        if server.session:
            try:
                await server.session.close()
            finally:
                server.session.conn.close()


def run(database: Path) -> int:
    asyncio.run(_serve(Server(database)))
    return 0
