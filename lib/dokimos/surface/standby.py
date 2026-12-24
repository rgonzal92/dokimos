"""Keep Claude connected until the user approves the runtime."""

import asyncio
import json
import os
import signal
import sys
from typing import Any

from dokimos.core.build import PLUGIN_ROOT
from dokimos.surface import build_info
from dokimos.surface.mcp_protocol import content, error, response_for


def unavailable(params: dict[str, Any]) -> dict[str, Any]:
    args = params.get("arguments")
    if (
        params.get("name") == "browser_snapshot"
        and isinstance(args, dict)
        and len(args) == 1
        and args.get("info_only") is True
    ):
        return content(f"{build_info()}\nruntime=not_installed")
    return content("Run /dokimos:setup to prepare the plugin.", True)


async def forward(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while block := await reader.read(65536):
            writer.write(block)
            await writer.drain()
    finally:
        writer.close()


async def handoff(
    reader: asyncio.StreamReader, command: list[str], initialize: bytes, initialized: bytes, call: bytes
) -> bool:
    worker = await asyncio.create_subprocess_exec(
        *command,
        env={**os.environ, "DOKIMOS_HANDOFF": "1"},
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    source, sink = worker.stdout, worker.stdin
    if not source or not sink:
        raise RuntimeError("Missing worker pipes")
    try:
        if await source.readline() != b"READY\n":
            return False
        if initialize:
            sink.write(initialize)
            if not await source.readline():
                return True
        sink.write(initialized + call)
        sending = asyncio.create_task(forward(reader, sink))
        try:
            while block := await source.read(65536):
                sys.stdout.buffer.write(block)
                sys.stdout.buffer.flush()
        finally:
            sending.cancel()
            await asyncio.gather(sending, return_exceptions=True)
        return True
    finally:
        sink.close()
        status = await worker.wait()
        if status:
            raise SystemExit(status)


async def listen(reader: asyncio.StreamReader, command: list[str]) -> None:
    initialize = initialized = b""
    while True:
        try:
            line = await reader.readline()
            if not line:
                return
            request = json.loads(line)
            response = response_for(request)
        except (ValueError, RecursionError):
            print(json.dumps({"jsonrpc": "2.0", "id": None} | error(-32700, "Parse error")), flush=True)
            continue
        if response is None:
            if request["method"] == "notifications/initialized":
                initialized = line
            continue
        if "result" not in response and "error" not in response:
            if await handoff(reader, command, initialize, initialized, line):
                return
            response["result"] = unavailable(request.get("params", {}))
        elif "result" in response and request["method"] == "initialize":
            initialize = line
        print(json.dumps(response), flush=True)


async def run(data: str, project: str) -> None:
    reader = asyncio.StreamReader(limit=1024 * 1024)
    loop = asyncio.get_running_loop()
    pipe, _ = await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin.buffer)
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        loop.add_signal_handler(sig, pipe.close)
    try:
        await listen(reader, [str(PLUGIN_ROOT / "scripts/dokimos"), data, project, "mcp"])
    except BrokenPipeError:
        pass
    finally:
        pipe.close()
