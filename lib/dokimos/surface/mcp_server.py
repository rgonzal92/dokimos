"""Newline-delimited MCP over the parent process's pipes."""

import asyncio
import re
import signal
import sys
from contextlib import redirect_stdout
from pathlib import Path
from time import monotonic_ns
from typing import Any, get_args

import msgspec

from dokimos import __version__
from dokimos.browser.session import Browser, BrowserPort
from dokimos.core.models import Act, Command, MacroStep, Reset, Snapshot
from dokimos.surface import build_info

ARGUMENTS: dict[str, type[Act] | type[Snapshot] | type[Reset]] = {
    "browser_act": Act,
    "browser_snapshot": Snapshot,
    "browser_reset": Reset,
}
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
    tool("browser_act", steps=STEPS, run_id=STRING, screenshot=BOOL),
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
    def __init__(self, database: Path, *, browser: BrowserPort | None = None):
        self.build = build_info()
        self.database = database
        self.browser: BrowserPort = browser if browser is not None else Browser(database, self.build)

    async def call(self, args: Command) -> dict[str, Any]:
        start = monotonic_ns()
        outcome = await self.browser.execute(args)
        if outcome.error:
            return content(outcome.error, True)
        if outcome.result is None:
            return _measured(outcome.text, start)
        result = outcome.result
        body = {k: v for k, v in msgspec.structs.asdict(result).items() if v is not msgspec.UNSET}
        raw = msgspec.json.encode(body)
        body["usage"] = (len(raw), (monotonic_ns() - start) // 1_000_000)
        return content(msgspec.json.encode(body).decode(), not result.ok)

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
        closing = False

        def feed_eof(self) -> None:
            super().feed_eof()
            # Interrupt a pending navigation if the client disappears mid-call.
            if not self.closing and self.timer is None:
                self.timer = loop.call_later(0.5, cancel)

    reader = Input(limit=1024 * 1024)
    pipe, _ = await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin.buffer)
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, cancel)
    output = sys.stdout.buffer
    try:
        with redirect_stdout(sys.stderr):
            while True:
                try:
                    line = await reader.readline()
                except ValueError:
                    response: dict[str, Any] | None = {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32600, "message": "Request exceeds size limit"},
                    }
                else:
                    if not line:
                        break
                    response = await server.reply(line)
                if response is not None:
                    output.write(msgspec.json.encode(response) + b"\n")
                    output.flush()
    except (asyncio.CancelledError, BrokenPipeError):
        pass
    finally:
        reader.closing = True
        if reader.timer:
            reader.timer.cancel()
        pipe.close()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.remove_signal_handler(sig)
        await server.browser.close()


def run(database: Path) -> int:
    asyncio.run(_serve(Server(database)))
    return 0
