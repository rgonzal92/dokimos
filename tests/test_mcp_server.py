"""TEST-009. Talk to the installed command over real pipes, with a temporary home."""

import asyncio
import signal
import time
from pathlib import Path

import msgspec
import pytest

from mcp_client import launch

pytestmark = pytest.mark.asyncio


def descendants(pid: int) -> set[int]:
    children: set[int] = set()
    for path in Path(f"/proc/{pid}/task").glob("*/children"):
        try:
            children.update(map(int, path.read_text().split()))
        except FileNotFoundError:
            pass
    return children.union(*(descendants(child) for child in children))


async def test_conversation(tmp_path: Path) -> None:
    async with launch(tmp_path) as client:
        init = await client.request("initialize", protocolVersion="2024-11-05", capabilities={})
        assert init["result"]["protocolVersion"] == "2024-11-05"
        assert init["result"]["serverInfo"] == {"name": "dokimos", "version": "0.1.1"}
        assert init["result"]["capabilities"] == {"tools": {}}
        client.send(method="notifications/initialized")
        assert (await client.request("ping", "alive"))["result"] == {}
        tools = (await client.request("tools/list", 1))["result"]["tools"]
        assert [t["name"] for t in tools] == ["browser_act", "browser_snapshot", "browser_reset"]
        schema = tools[1]["inputSchema"]
        assert schema == {
            "type": "object",
            "properties": {
                "scope": {"type": "string"},
                "cursor": {"type": "string"},
                "max_lines": {"type": "integer"},
            },
        }
        assert len(msgspec.json.encode(tools)) < 1200
        assert not descendants(client.proc.pid)
        assert not (tmp_path / ".dokimos/state.db").exists()
        assert "MISSING" in await client.tool("browser_reset", error=True)
        assert not descendants(client.proc.pid)
        await client.tool("browser_reset", reload_auth=False)
        steps = [
            {"op": "goto", "target": "/items/1"},
            {"op": "fill", "target": "css:#note", "value": "warm"},
            {"op": "click", "target": "text:Open"},
        ]
        act = msgspec.json.decode(await client.tool("browser_act", steps=steps))
        assert act["ok"] and act["steps_completed"] == 3
        assert act["evidence"] and not any(act["evidence"].values())
        snapshot = await client.tool("browser_snapshot")
        assert "dialog" in snapshot and "Inside" in snapshot and "Submit" in snapshot
        assert "hidden" not in snapshot and "warm" not in snapshot
        read = [{"op": "eval", "value": "note.value"}]
        result = msgspec.json.decode(await client.tool("browser_act", steps=read))
        assert "warm" in result["eval_results"][0]
        from dokimos.surface import build_info

        reset = await client.tool("browser_reset", reload_auth=False)
        assert "selection" in reset and build_info() in reset
        advertised = reset.splitlines()[0].split("snapshot=")[1].split(",")
        assert set(advertised) == set(schema["properties"])
        assert "Inside" not in await client.tool("browser_snapshot")
        await client.tool("browser_act", steps=steps[:1])
        assert "warm" not in await client.tool("browser_act", steps=read)
        events = [{"op": "click", "target": "role:button:Check"}]
        evidence = msgspec.json.decode(await client.tool("browser_act", steps=events))["evidence"]
        assert evidence == dict(
            console=1, page=1, http=3, graphql_checked=1, graphql_errors=1, graphql_incomplete=0
        )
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
        await client.tool("browser_reset", reload_auth=False)
        blocked = [{"op": "goto", "target": "https://example.test/?token=hidden"}]
        failure = await client.tool("browser_act", steps=blocked, error=True)
        assert "hidden" not in failure and not msgspec.json.decode(failure)["ok"]
        assert (await client.request("ping"))["result"] == {}


@pytest.mark.parametrize("sig", [None, signal.SIGTERM, signal.SIGINT])
async def test_interrupted_call(tmp_path: Path, sig: signal.Signals | None) -> None:
    async with launch(tmp_path) as client:
        await client.tool("browser_reset", reload_auth=False)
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


async def test_more(tmp_path: Path) -> None:
    async with launch(tmp_path) as client:
        await client.tool("browser_reset", reload_auth=False)
        await client.tool("browser_act", steps=[{"op": "goto", "target": "/long"}])
        tree = await client.tool("browser_snapshot", max_lines=1)
        cursor = tree.split("next=")[1].split()[0]
        assert "Choice 1" in await client.tool("browser_snapshot", cursor=cursor)
        await client.tool("browser_reset", reload_auth=False)
        await client.tool("browser_snapshot", cursor=cursor, error=True)


async def test_profile_handoff(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from dokimos.browser import auth
    from dokimos.core.config import load_config
    from mcp_client import plugin_command

    async with launch(tmp_path) as client:
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("HOME", str(tmp_path.with_name(tmp_path.name + "-home")))
        settings = load_config()
        old = Path(".dokimos/auth/state.enc")
        old.parent.mkdir()
        old.write_text("preserved")
        with auth.profile(settings, True):
            pass

        async def status(expected: str) -> None:
            proc = await asyncio.create_subprocess_exec(
                *plugin_command(tmp_path)[:-1],
                "auth",
                "status",
                "--live",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            out, err = await asyncio.wait_for(proc.communicate(), 8)
            assert not err and out.decode().startswith(expected)
            assert proc.returncode == int(expected != "VALID")

        assert "selection" in await client.tool("browser_reset")
        await status("BUSY")
        await client.tool("browser_reset", reload_auth=False)
        await status("VALID")
        await status("VALID")
        await client.tool("browser_reset")
        await client.tool("browser_act", steps=[{"op": "goto", "target": "/"}])
        assert "Sample" in await client.tool("browser_snapshot")
        assert old.read_text() == "preserved"
        local = Path(".dokimos/config.toml")
        original = local.read_text()
        local.write_text("invalid settings")
        assert "config.toml" in await client.tool("browser_reset", error=True)
        assert "config.toml" in await client.tool("browser_snapshot", error=True)
        local.write_text(original.replace(settings.app.base_url, "https://other.test"))
        assert "MISSING" in await client.tool("browser_reset", error=True)
        local.write_text(original)
        await client.tool("browser_reset")
    with auth.profile(settings):
        pass
