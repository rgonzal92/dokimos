"""Newline-delimited MCP over the parent process's pipes."""

import asyncio
import re
import signal
import sys
from collections.abc import Callable, Sequence
from contextlib import redirect_stdout
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic_ns
from typing import Any, get_args

import msgspec

from dokimos import __version__
from dokimos.browser.connection import Browser, BrowserPort
from dokimos.core.build import PLUGIN_ROOT
from dokimos.core.models import Act, Command, MacroStep, MapQuery, Reset, Snapshot, StepResult
from dokimos.surface import browser_settings, build_info
from dokimos.surface.map_lookup import lookup

ARGUMENTS: dict[str, type[Act] | type[Snapshot] | type[Reset] | type[MapQuery]] = {
    "browser_act": Act,
    "browser_snapshot": Snapshot,
    "browser_reset": Reset,
    "map_query": MapQuery,
}
STRING = {"type": "string"}
INT = {"type": "integer"}
BOOL = {"type": "boolean"}
OPERATIONS = get_args(msgspec.structs.fields(MacroStep)[0].type)
STEP = {
    "op": {"enum": OPERATIONS},
    "target": STRING | {"description": "URL or locator"},
    **{name: STRING.copy() for name in ("value", "scope", "save_as")},
}
STEPS = {
    "type": "array",
    "minItems": 1,
    "maxItems": 20,
    "items": {"type": "object", "properties": STEP, "required": ["op"]},
}
MAP_MODES = {"enum": get_args(msgspec.structs.fields(MapQuery)[0].type)}


ASK = "Per user /dokimos:test or /dokimos:bug-hunt."
ASK_FIRST = ASK + " Record prerequisites."


_TYPES = {
    "steps": STEPS,
    "mode": MAP_MODES,
    **dict.fromkeys(("max_lines", "page", "top", "source", "max_nodes"), INT),
    "timeout": {"type": "number"},
    **dict.fromkeys(
        ("burst", "screenshot", "snapshot", "info_only", "reload_auth", "files", "details"), BOOL
    ),
}


def tool(name: str, description: str, fields: str, *required: str) -> dict[str, Any]:
    properties = {field: _TYPES.get(field, STRING) for field in fields.split()}
    needed = {"required": list(required)} if required else {}
    schema = {"type": "object", **needed, "properties": properties}
    return {"name": name, "description": description, "inputSchema": schema}


TOOLS = [
    tool("browser_act", ASK_FIRST, "steps run_id burst screenshot snapshot snapshot_id scope find", "steps"),
    tool("browser_snapshot", ASK_FIRST, "scope cursor max_lines find info_only snapshot_id"),
    # The setup skill explains what reset closes and asks first.
    tool("browser_reset", ASK, "reload_auth"),
    tool(
        "map_query",
        ASK_FIRST,
        "mode target focus gaps setting criterion cite page top source files details reason after "
        "timeout max_nodes",
        "mode",
    ),
]


def _one_of(names: Sequence[str]) -> str:
    return ", ".join(names[:-1]) + " or " + names[-1]


def _argument_error(name: str, exc: msgspec.ValidationError) -> str:
    # Only return field names from our schema. Exception messages can contain scripts and arbitrary keys.
    match = re.search(r" - at `\$\.(steps\[\d+\]\.?)?(\w*)`$", str(exc))
    if match and match[1]:
        if match[2] in STEP and match[2] != "op":
            return f"Expected steps[i].{match[2]} (string)."
        fields = [name for name in STEP if name != "op"]
        ops = _one_of(OPERATIONS)
        return f"Required steps[i].op must be one of {ops}. Other fields: {_one_of(fields)}."
    properties = next(t["inputSchema"]["properties"] for t in TOOLS if t["name"] == name)
    if match and match[2] in properties and match[2] != "steps":
        if match[2] == "mode":
            return f"Expected mode from {_one_of(MAP_MODES['enum'])}."
        return f"Expected {match[2]} ({properties[match[2]]['type']})."
    if name == "browser_act":
        return "Expected steps (1–20 objects with op). Use steps[i].scope."
    return "Expected only the listed tool fields in an object."


# Fields left out at their default; all others stay (test_act_reply_leaves_out_empty_fields).
_OPTIONAL = ("matched_route", "healed_locators", "screenshot_path", "auth_expired", "error", "eval_results")
_DEFAULTS = {f.name: f.default for f in msgspec.structs.fields(StepResult) if f.name in _OPTIONAL}


def _error(code: int, message: str) -> dict[str, Any]:
    return {"error": {"code": code, "message": message}}


def content(text: str, failed: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": failed}


def _measured(
    text: str, start: int, *, failed: bool = False, track: Callable[[int, int], None] | None = None
) -> dict[str, Any]:
    size = len(text.encode())
    ms = (monotonic_ns() - start) // 1_000_000
    if track:
        track(size, ms)
    return content(f"{text}\nusage bytes={size} ms={ms}", failed)


def _local_time() -> datetime:
    return datetime.now(UTC).astimezone()


class Server:
    def __init__(
        self,
        database: Path,
        *,
        browser: BrowserPort | None = None,
        plugin: Path | None = None,
        clock: Callable[[], datetime] = _local_time,
    ):
        self.clock = clock
        self.plugin = plugin or PLUGIN_ROOT
        self.build = build_info(plugin)
        self.database = database
        self.browser: BrowserPort = browser if browser is not None else Browser(database, self.build)

    def _map(self, query: MapQuery) -> dict[str, Any]:
        from dokimos.store.usage import record_usage

        start = monotonic_ns()
        answer = lookup(self.database, query)

        return _measured(
            answer.text,
            start,
            failed=answer.outcome != "ok",
            track=lambda size, ms: record_usage(
                self.database, "mcp", query.mode, answer.usage_outcome, size, ms
            ),
        )

    async def call(self, args: Command | MapQuery) -> dict[str, Any]:
        if isinstance(args, MapQuery):
            return await asyncio.to_thread(self._map, args)
        start = monotonic_ns()
        outcome = await self.browser.execute(args)
        if outcome.error:
            return content(outcome.error, True)
        if outcome.result is None:
            return _measured(outcome.text, start)
        result = outcome.result
        body = {
            k: v
            for k, v in msgspec.structs.asdict(result).items()
            if k != "query_keys" and v is not msgspec.UNSET and (k not in _DEFAULTS or v != _DEFAULTS[k])
        }
        if result.query_keys is not msgspec.UNSET:
            body["query_keys"] = result.query_keys
        raw = msgspec.json.encode(body)
        body["usage"] = (len(raw), (monotonic_ns() - start) // 1_000_000)
        return content(msgspec.json.encode(body).decode(), not result.ok or bool(result.unattempted))

    def _info(self) -> str:
        info = self.browser.info()
        settings = browser_settings(info.config)
        if info.config and not info.config.browser.shared:
            settings += f" headless={'true' if info.config.browser.headless else 'false'}"
        try:
            settings += " installed=match" if self.build == build_info(self.plugin) else " installed=changed"
        except FileNotFoundError:
            settings += " installed=changed"
        except OSError:
            settings += " installed=unknown"
        if info.changed:
            settings += " settings=changed"
        if info.owned:
            settings += " profile=owned"
        now = self.clock().isoformat(timespec="milliseconds")
        return f"{self.build}\n{settings}\nnow={now}\npage={info.page}"

    async def _dispatch(self, params: dict[str, Any]) -> dict[str, Any]:
        name = params.get("name")
        if not isinstance(name, str) or name not in ARGUMENTS:
            return _error(-32602, "Unknown tool")
        arguments = params.get("arguments", {})
        start = monotonic_ns()
        try:
            if name == "browser_snapshot" and isinstance(arguments, dict) and "info_only" in arguments:
                if len(arguments) != 1 or arguments["info_only"] is not True:
                    return _error(-32602, "Use info_only=true alone.")
                return {"result": _measured(self._info(), start)}
            args = msgspec.convert(arguments, type=ARGUMENTS[name])
        except msgspec.ValidationError as exc:
            error = _argument_error(name, exc)
            if name == "map_query":
                from dokimos.store.usage import record_usage

                ms = (monotonic_ns() - start) // 1_000_000
                mode = arguments.get("mode") if isinstance(arguments, dict) else None
                await asyncio.to_thread(
                    record_usage,
                    self.database,
                    "mcp",
                    mode if isinstance(mode, str) else "unknown",
                    "invalid",
                    len(error.encode()),
                    ms,
                )
            return _error(-32602, error)
        return {"result": await self.call(args)}

    async def reply(self, line: bytes) -> dict[str, Any] | None:
        response: dict[str, Any] = {"jsonrpc": "2.0", "id": None}

        try:
            request = msgspec.json.decode(line)
        except msgspec.DecodeError:
            return response | _error(-32700, "Parse error")
        method = request.get("method") if isinstance(request, dict) else None
        if not isinstance(method, str) or request.get("jsonrpc") != "2.0":
            return response | _error(-32600, "Invalid request")
        if "id" not in request:
            return None  # Includes notifications/initialized.
        if type(request["id"]) not in (int, str):
            return response | _error(-32600, "Invalid id")
        response["id"] = request["id"]
        params = request.get("params", {})
        if not isinstance(params, dict):
            return response | _error(-32602, "Invalid params")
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
            return response | await self._dispatch(params)
        else:
            return response | _error(-32601, "Method not found")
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
                        **_error(-32600, "Request exceeds size limit"),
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
