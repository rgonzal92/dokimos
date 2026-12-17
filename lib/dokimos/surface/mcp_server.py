"""Newline-delimited MCP over the parent process's pipes."""

import asyncio
import re
import signal
import sqlite3
import sys
import time
from contextlib import redirect_stdout
from pathlib import Path
from time import monotonic_ns
from typing import Any, get_args

import msgspec

from dokimos import __version__
from dokimos.browser.session import Browser, BrowserPort
from dokimos.core.models import Act, Command, MacroStep, MapQuery, Reset, Snapshot, StepResult
from dokimos.surface import build_info

ARGUMENTS: dict[str, type[Act] | type[Snapshot] | type[Reset] | type[MapQuery]] = {
    "browser_act": Act,
    "browser_snapshot": Snapshot,
    "browser_reset": Reset,
    "map_query": MapQuery,
}
STRING = {"type": "string"}
INT = {"type": "integer"}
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
MAP_MODES = {"enum": get_args(msgspec.structs.fields(MapQuery)[0].type)}


ASK = "Ask user to run /dokimos:test or /dokimos:bug-hunt."
ASK_FIRST = ASK + " Record prerequisites first."


def tool(name: str, description: str, **properties: Any) -> dict[str, Any]:
    required = (
        {"required": ["steps"]}
        if "steps" in properties
        else {"required": ["mode"]}
        if "mode" in properties
        else {}
    )
    schema = {"type": "object", **required, "properties": properties}
    return {"name": name, "description": description, "inputSchema": schema}


TOOLS = [
    tool(
        "browser_act",
        ASK_FIRST,
        steps=STEPS,
        run_id=STRING,
        screenshot=BOOL,
        snapshot=BOOL,
        snapshot_id=STRING,
    ),
    tool(
        "browser_snapshot",
        ASK_FIRST + " Literal role/label find. Use cursor or info_only=true alone.",
        scope=STRING,
        cursor=STRING,
        max_lines=INT,
        find=STRING,
        info_only=BOOL,
        snapshot_id=STRING,
    ),
    # The setup skill explains what reset closes and asks first.
    tool("browser_reset", ASK, reload_auth=BOOL),
    tool(
        "map_query",
        ASK_FIRST,
        mode=MAP_MODES,
        target=STRING,
        focus=STRING,
        gaps=STRING,
        setting=STRING,
        criterion=STRING,
        cite=STRING,
        page=INT,
        top=INT,
        source=INT,
        files=BOOL,
        details=BOOL,
        reason=STRING,
        after=STRING,
    ),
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
        if match[2] == "mode":
            return "Expected mode from find, trace, impact or unresolved."
        return f"Expected {match[2]} ({properties[match[2]]['type']})."
    if name == "browser_act":
        return "Expected steps (1–20 objects with op). Use steps[i].scope."
    return "Expected only the listed tool fields in an object."


def _validate_map_query(query: MapQuery, repo_count: int) -> str | None:
    from dokimos.store.codemap_store import REASONS

    if query.mode == "find":
        if (
            not query.target
            or any(
                v is not None
                for v in (
                    query.focus,
                    query.setting,
                    query.criterion,
                    query.cite,
                    query.page,
                    query.source,
                    query.reason,
                    query.after,
                )
            )
            or query.files
            or query.details
            or query.top != 10
        ):
            return "Expected target and optional gaps for mode=find."
        return None
    if query.mode == "trace":
        if (
            sum(bool(v) for v in (query.target, query.setting, query.criterion, query.cite)) != 1
            or (query.focus is not None and (not query.target or not query.focus))
            or (query.gaps is not None and bool(query.cite))
            or (query.page is not None and (not query.cite or query.page < 1))
            or any(v is not None for v in (query.source, query.reason, query.after))
            or query.files
            or query.details
            or query.top != 10
        ):
            return "Select one trace target. Use focus with a route or page with cite."
        return None
    if query.mode == "impact":
        if (
            not query.target
            or query.top < 1
            or any(
                v is not None
                for v in (
                    query.focus,
                    query.gaps,
                    query.setting,
                    query.criterion,
                    query.cite,
                    query.page,
                    query.source,
                    query.reason,
                    query.after,
                )
            )
            or query.files
            or query.details
        ):
            return "Expected target and positive top for mode=impact."
        return None
    if (
        query.source is None
        or not 1 <= query.source <= repo_count
        or (not query.files and (query.details or query.reason is not None or query.after is not None))
        or (query.reason is not None and query.reason not in REASONS)
        or any(
            v is not None
            for v in (
                query.target,
                query.focus,
                query.gaps,
                query.setting,
                query.criterion,
                query.cite,
                query.page,
            )
        )
        or query.top != 10
    ):
        return (
            "Expected valid source (1..N) and optional files, details, reason or after for mode=unresolved."
        )
    return None


def _run_map_query(database: Path, query: MapQuery) -> tuple[str, bool]:
    started = time.monotonic()
    work = database.parent
    config_path = work / "config.toml"
    if work.is_symlink() or database.is_symlink() or config_path.is_symlink():
        return "Use a local workspace without symbolic links.", True
    if not config_path.is_file():
        return "Run /dokimos:setup or use the launcher with 'init' first.", True
    if not database.is_file():
        return "No saved map. Run /dokimos:map first.", True

    from dokimos.codemap.trace import Budget, explain, proof
    from dokimos.core import SettingsError
    from dokimos.core.config import load_config
    from dokimos.store import db
    from dokimos.store.codemap_store import MapRefreshRequired
    from dokimos.surface.map_report import impact_report, unresolved_report

    try:
        cfg = load_config(config_path)
        if not cfg.repos:
            return "Configure source repositories before using the map.", True
        if invalid := _validate_map_query(query, len(cfg.repos)):
            return invalid, True
        if query.mode == "impact":
            with db.snapshot(database, seconds=1.0) as conn:
                return impact_report(conn, cfg, query.target or "", query.top), False
        if query.mode == "unresolved":
            with db.snapshot(database) as conn:
                return (
                    unresolved_report(
                        conn,
                        cfg,
                        query.source or 1,
                        query.files,
                        query.reason,
                        query.after,
                        query.details,
                    ),
                    False,
                )
        budget = Budget(started=started)
        with db.snapshot(database, seconds=1.0 if query.gaps else 0.25) as conn:
            if query.mode == "find":
                return explain(
                    conn, cfg, query.target or "", kind="phrase", cursor=query.gaps, budget=budget
                ), False
            if query.cite:
                return proof(conn, cfg, query.cite, page=query.page or 1, budget=budget), False
            if query.setting or query.criterion:
                return (
                    explain(
                        conn,
                        cfg,
                        query.criterion or query.setting or "",
                        kind="criterion" if query.criterion else "setting",
                        cursor=query.gaps,
                        budget=budget,
                    ),
                    False,
                )
            return explain(
                conn, cfg, query.target or "", focus=query.focus, cursor=query.gaps, budget=budget
            ), False
    except SettingsError as exc:
        return str(exc), True
    except MapRefreshRequired:
        return "Map extraction changed. Run /dokimos:map (map sync) before lookup.", True
    except (OSError, sqlite3.Error, ValueError) as exc:
        if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT:
            return "Map query timed out. No results returned.", True
        return (
            "Check map inputs, permissions and citations. Refresh with /dokimos:map (map sync).",
            True,
        )


# Act reply fields left out while they hold their own default. All others always stay.
_OPTIONAL = ("matched_route", "healed_locators", "screenshot_path", "auth_expired", "error", "eval_results")
_DEFAULTS = {f.name: f.default for f in msgspec.structs.fields(StepResult) if f.name in _OPTIONAL}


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

    async def call(self, args: Command | MapQuery) -> dict[str, Any]:
        if isinstance(args, MapQuery):
            text, failed = await asyncio.to_thread(_run_map_query, self.database, args)
            return content(text, failed)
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
            if v is not msgspec.UNSET and (k not in _DEFAULTS or v != _DEFAULTS[k])
        }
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
                    text = f"{self.build}\npage={self.browser.page_state()}"
                    return response | {"result": _measured(text, start)}
                args = msgspec.convert(arguments, type=ARGUMENTS[name])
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
