"""TEST-009. Talk to the installed command over real pipes, with a temporary home."""

import asyncio
import os
import signal
import sys
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import msgspec
import pytest

from synthetic_app import serve, system_browser

pytestmark = pytest.mark.asyncio


def descendants(pid: int) -> set[int]:
    children: set[int] = set()
    for path in Path(f"/proc/{pid}/task").glob("*/children"):
        try:
            children.update(map(int, path.read_text().split()))
        except FileNotFoundError:
            pass
    return children.union(*(descendants(child) for child in children))


class Client:
    def __init__(self, proc: asyncio.subprocess.Process):
        self.proc = proc
        assert proc.stdin and proc.stdout
        self.writer = proc.stdin
        self.reader = proc.stdout

    def send(self, **frame: Any) -> None:
        self.writer.write(msgspec.json.encode({"jsonrpc": "2.0", **frame}) + b"\n")

    async def request(self, method: str, ident: int | str = 0, **params: Any) -> dict[str, Any]:
        self.send(id=ident, method=method, params=params)
        line = await asyncio.wait_for(self.reader.readline(), 6)
        reply: dict[str, Any] = msgspec.json.decode(line)
        assert reply["jsonrpc"] == "2.0" and reply["id"] == ident
        return reply

    async def tool(self, name: str, *, error: bool = False, **args: Any) -> str:
        response = await self.request("tools/call", "task", name=name, arguments=args)
        result = response["result"]
        assert result["isError"] == error, result
        text: str = result["content"][0]["text"]
        return text


@asynccontextmanager
async def launch(workspace: Path) -> AsyncIterator[Client]:
    async with serve() as base:
        work = workspace / ".dokimos"
        work.mkdir(mode=0o700)
        config = f'[app]\nbase_url="{base}"\n[browser]\nexecutable_path="{system_browser()}"\n'
        (work / "config.toml").write_text(config)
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


async def test_conversation(tmp_path: Path) -> None:
    async with launch(tmp_path) as client:
        init = await client.request("initialize", protocolVersion="2024-11-05", capabilities={})
        assert init["result"]["protocolVersion"] == "2024-11-05"
        assert init["result"]["capabilities"] == {"tools": {}}
        client.send(method="notifications/initialized")
        assert (await client.request("ping", "alive"))["result"] == {}
        tools = (await client.request("tools/list", 1))["result"]["tools"]
        assert [t["name"] for t in tools] == ["browser_act", "browser_snapshot", "browser_reset"]
        assert len(msgspec.json.encode(tools)) < 1200
        assert not descendants(client.proc.pid)
        assert not (tmp_path / ".dokimos/state.db").exists()
        steps = [
            {"op": "goto", "target": "/items/1"},
            {"op": "fill", "target": "css:#note", "value": "warm"},
            {"op": "click", "target": "text:Open"},
        ]
        act = msgspec.json.decode(await client.tool("browser_act", steps=steps))
        assert act["ok"] and act["steps_completed"] == 3
        snapshot = await client.tool("browser_snapshot")
        assert "dialog" in snapshot and "Inside" in snapshot and "Submit" in snapshot
        assert "hidden" not in snapshot and "warm" not in snapshot
        read = [{"op": "eval", "value": "note.value"}]
        result = msgspec.json.decode(await client.tool("browser_act", steps=read))
        assert "warm" in result["eval_results"][0]
        assert await client.tool("browser_reset", reload_auth=False)
        assert "Inside" not in await client.tool("browser_snapshot")
        await client.tool("browser_act", steps=steps[:1])
        assert "warm" not in await client.tool("browser_act", steps=read)
        children = descendants(client.proc.pid)
        if Path("/proc/self/task").exists():
            assert len(children) >= 2
        start = time.monotonic()
    assert time.monotonic() - start < 2
    assert not any(Path(f"/proc/{pid}").exists() for pid in children)


async def test_bad_messages_and_recovery(tmp_path: Path) -> None:
    async with launch(tmp_path) as client:
        client.writer.write(b"not json\n[]\n")
        for code in (-32700, -32600):
            reply = msgspec.json.decode(await asyncio.wait_for(client.reader.readline(), 2))
            assert reply["error"]["code"] == code and reply["id"] is None
        assert (await client.request("missing"))["error"]["code"] == -32601
        for name, args in (
            ("missing", {}),
            ("browser_act", {"steps": []}),
            ("browser_act", {"steps": [{"op": "click"}] * 21}),
            ("browser_act", {"steps": [{"op": "unknown"}]}),
            ("browser_act", {"steps": [{"op": "click", "extra": True}]}),
            ("browser_snapshot", {"max_lines": True}),
            ("browser_reset", {"reload_auth": "false"}),
        ):
            response = await client.request("tools/call", name=name, arguments=args)
            assert response["error"]["code"] == -32602
        assert not descendants(client.proc.pid)
        assert await client.tool(
            "browser_act", steps=[{"op": "goto", "target": "/"}], run_id="..", error=True
        )
        blocked = [{"op": "goto", "target": "https://example.test/?token=hidden"}]
        failure = await client.tool("browser_act", steps=blocked, error=True)
        assert "hidden" not in failure and not msgspec.json.decode(failure)["ok"]
        assert (await client.request("ping"))["result"] == {}


@pytest.mark.parametrize("sig", [None, signal.SIGTERM, signal.SIGINT])
async def test_interrupted_call(tmp_path: Path, sig: signal.Signals | None) -> None:
    async with launch(tmp_path) as client:
        await client.tool("browser_act", steps=[{"op": "goto", "target": "/items/1"}])
        wait = {"op": "wait", "target": "text:Absent"}
        client.send(id=7, method="tools/call", params={"name": "browser_act", "arguments": {"steps": [wait]}})
        await asyncio.sleep(0.05)
        children = descendants(client.proc.pid)
        start = time.monotonic()
        if sig:
            client.proc.send_signal(sig)
    assert time.monotonic() - start < 2
    assert not any(Path(f"/proc/{pid}").exists() for pid in children)
