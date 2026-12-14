"""Exercise the installed MCP command with an isolated offline browser."""

import asyncio
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import msgspec

from synthetic_app import serve, system_browser


class Client:
    def __init__(self, proc: asyncio.subprocess.Process):
        self.proc = proc
        assert proc.stdin and proc.stdout
        self.writer = proc.stdin
        self.reader = proc.stdout
        self.received = 0
        self.calls: list[str] = []

    def send(self, **frame: Any) -> None:
        self.writer.write(msgspec.json.encode({"jsonrpc": "2.0", **frame}) + b"\n")

    async def request(self, method: str, ident: int | str = 0, **params: Any) -> dict[str, Any]:
        self.send(id=ident, method=method, params=params)
        line = await asyncio.wait_for(self.reader.readline(), 6)
        self.received += len(line)
        reply: dict[str, Any] = msgspec.json.decode(line)
        assert reply["jsonrpc"] == "2.0" and reply["id"] == ident
        return reply

    async def tool(self, name: str, *, error: bool = False, **args: Any) -> str:
        self.calls.append(name)
        response = await self.request("tools/call", "task", name=name, arguments=args)
        result = response["result"]
        assert result["isError"] == error, result
        text: str = result["content"][0]["text"]
        return text


@asynccontextmanager
async def launch(workspace: Path) -> AsyncIterator[Client]:
    async with serve() as base:
        work = workspace / ".dokimos"
        work.mkdir(mode=0o700, exist_ok=True)
        settings = work / "config.toml"
        config = settings.read_text() if settings.exists() else f'[app]\nbase_url="{base}"\n'
        config = config.replace("https://app.example.test", base)
        settings.write_text(config + f'[browser]\nexecutable_path="{system_browser()}"\n')
        manifest = Path(__file__).resolve().parents[1] / ".mcp.json"
        spec = msgspec.json.decode(manifest.read_bytes())["mcpServers"]["dokimos"]
        assert spec == {
            "command": "dokimos",
            "args": ["mcp"],
            "env": {"PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD": "1"},
        }
        proc = await asyncio.create_subprocess_exec(
            Path(sys.executable).with_name("dokimos"),
            "mcp",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=workspace,
            env={**os.environ, **spec["env"], "HOME": str(workspace)},
        )
        client = Client(proc)
        try:
            yield client
        finally:
            client.writer.close()
            await asyncio.wait_for(proc.wait(), 3)
            assert proc.stderr
            assert not await proc.stderr.read()
            assert not await client.reader.read()
            assert proc.returncode == 0
