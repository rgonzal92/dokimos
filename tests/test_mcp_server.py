"""TEST-009. Talk to the installed command over real pipes, with a temporary home."""

import asyncio
import os
import re
import signal
import time
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import msgspec
import pytest

from dokimos import __version__
from dokimos.browser.connection import Browser, BrowserInfo
from dokimos.core.models import Act, Command, MacroStep, Outcome, Snapshot, StepResult
from dokimos.surface import browser_settings, build_info, mcp_server
from mcp_client import ROOT, Client, connect, launch
from profile_lock import simulated_lock
from runtime_fixture import prepared_runtime
from synthetic_app import snapshot_id_of

pytestmark = pytest.mark.asyncio
# All tool definitions share one budget, so a new tool must fit beside the others.
TOOL_BUDGET = 1890


def check_usage(text: str) -> str:
    body, footer = text.rsplit("\n", 1)
    match = re.fullmatch(r"usage bytes=(\d+) ms=(\d+)", footer)
    assert match and int(match[1]) == len(body.encode())
    return body


async def test_usage_boundaries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tree = "<untrusted_evidence>\nもしもし\nusage bytes=3 ms=9\n</untrusted_evidence>"
    result = StepResult(False, 1, "", error='Example "é"\n', cache=((1, "stored", "sample"),))

    class FakeBrowser:
        async def execute(self, command: Command) -> Outcome:
            return Outcome(text=tree) if isinstance(command, Snapshot) else Outcome(result=result)

        def info(self) -> BrowserInfo:
            return BrowserInfo("none", None)

        async def close(self) -> None:
            pass

    server = mcp_server.Server(tmp_path / "unused.db", browser=FakeBrowser())
    clock = iter([10, 999_999, 20, 8_900_020])
    monkeypatch.setattr(mcp_server, "monotonic_ns", lambda: next(clock))
    snapshot = await server.call(Snapshot())
    text = snapshot["content"][0]["text"]
    assert check_usage(text) == tree and text.endswith(" ms=0")
    reply = await server.call(Act([MacroStep("click", "sample"), MacroStep("wait", "missing")]))
    assert reply["isError"]
    act = msgspec.json.decode(reply["content"][0]["text"])
    raw = msgspec.json.encode(
        dict(ok=False, steps_completed=1, current_url="", errors_observed=(), error='Example "é"\n')
        | dict(evidence=None, cache=result.cache)
    )
    assert act.pop("usage") == [len(raw), 8]
    assert act == msgspec.json.decode(raw)
    assert not (tmp_path / "unused.db").exists()


async def test_act_reply_leaves_out_empty_fields(tmp_path: Path) -> None:
    results: list[StepResult] = []

    class FakeBrowser:
        async def execute(self, command: Command) -> Outcome:
            return Outcome(result=results.pop())

        def info(self) -> BrowserInfo:
            return BrowserInfo("none", None)

        async def close(self) -> None:
            pass

    server = mcp_server.Server(tmp_path / "unused.db", browser=FakeBrowser())

    async def act(result: StepResult) -> dict[str, object]:
        results.append(result)
        reply = await server.call(Act([MacroStep("click", "sample")]))
        assert reply["isError"] is not result.ok
        body = msgspec.json.decode(reply["content"][0]["text"], type=dict[str, object])
        size, _ = msgspec.convert(body.pop("usage"), tuple[int, int])
        assert size == len(msgspec.json.encode(body))
        return body

    zero = {"console": 0, "http": 0}
    assert await act(StepResult(True, 2, "/items", evidence=zero)) == {
        "ok": True,
        "steps_completed": 2,
        "current_url": "/items",
        "errors_observed": [],
        "evidence": zero,
        "cache": [],
    }
    assert await act(StepResult(False, 0, "", auth_expired=True, error="Signed out")) == {
        "ok": False,
        "steps_completed": 0,
        "current_url": "",
        "errors_observed": [],
        "auth_expired": True,
        "error": "Signed out",
        "evidence": None,
        "cache": [],
    }
    full = StepResult(
        True,
        1,
        "/a",
        "/a",
        ("x",),
        ("e",),
        "s.png",
        False,
        None,
        ("1",),
        {},
        ((1, "reused", "sample"),),
        snapshot="t",
    )
    assert await act(full) == {
        "ok": True,
        "steps_completed": 1,
        "current_url": "/a",
        "matched_route": "/a",
        "healed_locators": ["x"],
        "errors_observed": ["e"],
        "screenshot_path": "s.png",
        "eval_results": ["1"],
        "evidence": {},
        "cache": [[1, "reused", "sample"]],
        "snapshot": "t",
    }


def descendants(pid: int) -> set[int]:
    children: set[int] = set()
    for path in Path(f"/proc/{pid}/task").glob("*/children"):
        try:
            children.update(map(int, path.read_text().split()))
        except FileNotFoundError:
            pass
    return children.union(*(descendants(child) for child in children))


@pytest.mark.parametrize("stop", ["eof", "signal", "crash"])
async def test_cold_connection(tmp_path: Path, stop: str) -> None:
    app, data = tmp_path / "app", tmp_path / "data"
    app.mkdir()
    proc = await asyncio.create_subprocess_exec(
        ROOT / "scripts/dokimos",
        data,
        app,
        "mcp",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    client = Client(proc)
    try:
        init = await client.request("initialize", "start", capabilities={})
        assert init["result"]["serverInfo"] == {"name": "dokimos", "version": __version__}
        client.send(method="notifications/initialized")
        assert (await client.request("ping"))["result"] == {}
        tools = (await client.request("tools/list"))["result"]["tools"]
        assert tools == msgspec.json.decode(msgspec.json.encode(mcp_server.TOOLS))
        info = await client.tool("browser_snapshot", info_only=True)
        assert build_info() in info and "runtime=not_installed" in info
        for name in ("browser_snapshot", "browser_reset", "browser_act", "map_query"):
            assert "/dokimos:setup" in await client.tool(name, error=True)
        assert not data.exists() and not any(app.iterdir())
        prepared_runtime(data, ROOT)
        (receipt,) = data.glob("verified-*")
        receipt.chmod(0o644)
        assert "/dokimos:setup" in await client.tool("browser_reset", error=True)
        receipt.chmod(0o600)
        assert "installed=match" in await client.tool("browser_snapshot", info_only=True)
        (worker,) = descendants(proc.pid)
        if stop == "crash":
            os.kill(worker, signal.SIGKILL)
        elif stop == "signal":
            proc.terminate()
        else:
            client.writer.close()
        status = await asyncio.wait_for(proc.wait(), 5)
        assert (status != 0) == (stop == "crash")
        assert not Path(f"/proc/{worker}").exists()
        assert not await client.reader.read()
    finally:
        client.writer.close()
        await asyncio.wait_for(proc.wait(), 5)


async def test_conversation(tmp_path: Path) -> None:
    fields = [mcp_server.STEP[key] for key in ("target", "value", "scope", "save_as")]
    assert fields[0] == {"type": "string", "description": "URL or locator"}
    assert all(field == {"type": "string"} for field in fields[1:])
    assert len({id(field) for field in fields}) == len(fields)
    async with launch(tmp_path) as client:
        init = await client.request("initialize", protocolVersion="2024-11-05", capabilities={})
        argv = Path(f"/proc/{client.proc.pid}/cmdline").read_bytes().split(b"\0")
        assert argv[1:] == [b"-IB", os.fsencode(ROOT / "lib"), b"mcp", b""]
        assert init["result"]["protocolVersion"] == "2024-11-05"
        assert init["result"]["serverInfo"] == {"name": "dokimos", "version": __version__}
        assert init["result"]["capabilities"] == {"tools": {}}
        client.send(method="notifications/initialized")
        assert (await client.request("ping", "alive"))["result"] == {}
        tools = (await client.request("tools/list", 1))["result"]["tools"]
        assert [t["name"] for t in tools] == ["browser_act", "browser_snapshot", "browser_reset", "map_query"]
        for tool in tools:
            assert all(term in tool["description"] for term in ("user", "/dokimos:test", "/dokimos:bug-hunt"))
            # The setup skill covers what reset closes, which keeps the browser tools within budget.
            assert ("prerequisites" in tool["description"]) == (tool["name"] != "browser_reset")
        assert tools[0]["inputSchema"]["required"] == ["steps"]
        assert "required" not in tools[2]["inputSchema"]
        assert tools[3]["inputSchema"]["required"] == ["mode"]
        schema = tools[1]["inputSchema"]
        assert schema == {
            "type": "object",
            "properties": {
                "scope": {"type": "string"},
                "cursor": {"type": "string"},
                "max_lines": {"type": "integer"},
                "find": {"type": "string"},
                "info_only": {"type": "boolean"},
                "snapshot_id": {"type": "string"},
            },
        }
        act_properties = tools[0]["inputSchema"]["properties"]
        for key in ("snapshot_id", "scope", "find"):
            assert act_properties[key] == {"type": "string"}
        assert {"check", "hover", "back", "reload"} <= set(
            act_properties["steps"]["items"]["properties"]["op"]["enum"]
        )
        assert act_properties["burst"] == {"type": "boolean"}
        assert len(msgspec.json.encode(tools)) < TOOL_BUDGET
        info = check_usage(await client.tool("browser_snapshot", info_only=True))
        assert "info_only" in info and info.endswith("\npage=none")
        assert "mode=default approval=none" in info and "profile=owned" not in info
        assert "installed=match" in info
        now = datetime.fromisoformat(info.split("\nnow=")[1].splitlines()[0])
        assert now.utcoffset() == now.astimezone().utcoffset()
        assert abs(datetime.now(now.tzinfo) - now) < timedelta(minutes=1)
        assert not descendants(client.proc.pid)
        assert not (tmp_path / ".dokimos/state.db").exists()
        assert "MISSING" in await client.tool("browser_reset", error=True)
        assert not descendants(client.proc.pid)
        check_usage(await client.tool("browser_reset", reload_auth=False))
        assert check_usage(await client.tool("browser_snapshot", info_only=True)).endswith("\npage=none")
        assert not descendants(client.proc.pid)
        steps = [
            {"op": "goto", "target": "/items/1"},
            {"op": "fill", "target": "css:#note", "value": "warm"},
            {"op": "click", "target": "text:Open"},
        ]
        act = msgspec.json.decode(await client.tool("browser_act", steps=steps))
        size, elapsed = act.pop("usage")
        assert size == len(msgspec.json.encode(act)) and elapsed >= 0
        assert act["ok"] and act["steps_completed"] == 3
        assert act["evidence"] and not any(act["evidence"].values())
        info = check_usage(await client.tool("browser_snapshot", info_only=True))
        assert "build=" in info and info.endswith("\npage=open")
        snapshot = check_usage(await client.tool("browser_snapshot"))
        assert "dialog" in snapshot and "Inside" in snapshot and "Submit" in snapshot
        assert "hidden" not in snapshot and "warm" not in snapshot
        read = [{"op": "eval", "value": "note.value"}]
        result = msgspec.json.decode(await client.tool("browser_act", steps=read))
        assert "warm" in result["eval_results"][0]
        from dokimos.surface import build_info

        reset = await client.tool("browser_reset", reload_auth=False)
        assert "selection" in reset and build_info() in reset
        advertised = reset.splitlines()[0].split(" snapshot=")[1].split(",")
        expected = ["scope", "cursor", "max_lines", "find", "info_only", "snapshot_id"]
        assert advertised == list(schema["properties"]) == expected
        assert (
            "act=field_state,check,scroll,snapshot,snapshot_id,scope,find,hover,back,reload,burst " in reset
        )
        assert "Inside" not in await client.tool("browser_snapshot")
        await client.tool("browser_act", steps=steps[:1])
        assert "warm" not in await client.tool("browser_act", steps=read)
        events = [{"op": "click", "target": "role:button:Check"}]
        evidence = msgspec.json.decode(await client.tool("browser_act", steps=events))["evidence"]
        assert evidence == dict(
            console=1, page=1, http=3, graphql_checked=1, graphql_errors=1, graphql_incomplete=0
        )
        burst = msgspec.json.decode(
            await client.tool("browser_act", steps=[{"op": "goto", "target": "/burst"}])
        )
        assert burst["evidence"] == dict(
            console=0,
            page=0,
            http=0,
            graphql_checked=1,
            graphql_errors=1,
            graphql_incomplete=3,
            incomplete_unexpected_shape=1,
            incomplete_unsupported_content=1,
            incomplete_unreadable_json=1,
        )
        size, _ = burst.pop("usage")
        assert len(msgspec.json.encode(burst)) == size
        quiet = await client.tool("browser_act", steps=[{"op": "wait", "target": "text:Loaded"}])
        counts = msgspec.json.decode(quiet)["evidence"]
        assert len(counts) == 6 and not any(counts.values())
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
        click = {"op": "click", "target": "text:Open"}
        for name, args in (
            ("missing", {}),
            ("browser_act", {"steps": []}),
            ("browser_act", {"steps": [{"op": "click"}] * 21}),
            ("browser_act", {"steps": [{"op": "unknown"}]}),
            ("browser_act", {"steps": [{"op": "click", "extra": True}]}),
            ("browser_act", {"steps": [click, {"op": "wait", "target": 100}]}),
            ("browser_act", {"steps": [click, {"op": "goto", "value": 100}]}),
            ("browser_act", {"steps": [click, {"op": "goto", "target": False}]}),
            ("browser_act", {"steps": [click, {"op": "eval", "expression": "private"}]}),
            ("browser_snapshot", {"max_lines": True}),
            ("browser_reset", {"reload_auth": "false"}),
            ("map_query", {"mode": "find", "target": "x", "timeout": True}),
            ("map_query", {"mode": "find", "target": "x", "timeout": "private"}),
            ("map_query", {"mode": "find", "target": "x", "max_nodes": True}),
            ("map_query", {"mode": "find", "target": "x", "max_nodes": 100.5}),
        ):
            response = await client.request("tools/call", name=name, arguments=args)
            assert response["error"]["code"] == -32602 and "private" not in str(response)
        for invalid in (
            {"op": "wait"},
            {"op": "wait", "target": " \t"},
            {"op": "wait", "value": "3000"},
            {"op": "press", "scope": "s0:f999", "value": "Tab"},
            {"op": "press", "scope": "", "target": " ", "value": "Tab"},
            {"op": "goto", "target": "/private", "scope": ""},
            {"op": "goto", "value": "/private"},
            {"op": "goto", "target": "/private", "value": "/other"},
            {"op": "goto", "target": None},
            {"op": "goto", "target": "   "},
        ):
            text = await client.tool("browser_act", steps=[click, invalid], error=True)
            result = msgspec.json.decode(text)
            assert result["ok"] is False and result["steps_completed"] == 0
            assert invalid["op"] in result["error"] and "private" not in text
            if invalid["op"] == "wait":
                assert "target" in result["error"] and "value" in result["error"]
            assert "screenshot_path" not in result
        assert not descendants(client.proc.pid)
        assert await client.tool(
            "browser_act", steps=[{"op": "goto", "target": "/"}], run_id="..", error=True
        )
        await client.tool("browser_reset", reload_auth=False)
        first = await client.tool(
            "browser_act", steps=[{"op": "goto", "target": "/", "value": None, "scope": None}]
        )
        absolute = msgspec.json.decode(first)["current_url"]
        assert absolute.startswith("http://127.0.0.1:")
        await client.tool("browser_act", steps=[{"op": "goto", "target": absolute}])
        blocked = [{"op": "goto", "target": "https://example.test/?token=hidden"}]
        failure = await client.tool("browser_act", steps=blocked, error=True)
        assert "hidden" not in failure and not msgspec.json.decode(failure)["ok"]
        assert (await client.request("ping"))["result"] == {}


async def test_oversized_line_recovers(tmp_path: Path) -> None:
    async with launch(tmp_path) as client:
        client.writer.write(b"x" * (1024 * 1024 + 50) + b"\n")
        reply = msgspec.json.decode(await asyncio.wait_for(client.reader.readline(), 2))
        assert reply["error"]["code"] == -32600 and reply["id"] is None
        assert (await client.request("ping"))["result"] == {}


async def test_argument_hints_do_not_echo_input(tmp_path: Path) -> None:
    called: list[Command] = []

    class RecordingBrowser:
        async def execute(self, command: Command) -> Outcome:
            called.append(command)
            return Outcome(text="unexpected")

        def info(self) -> BrowserInfo:
            return BrowserInfo("none", None)

        async def close(self) -> None:
            pass

    server = mcp_server.Server(tmp_path / "unused", browser=RecordingBrowser())
    for name, args, hint in (
        ("act", {"scope": ["private"], "steps": [{"op": "wait"}]}, "scope (string)"),
        ("act", {"find": ["private"], "steps": [{"op": "wait"}]}, "find (string)"),
        ("act", {"steps": [{"target": "private"}]}, "steps[i].op"),
        ("act", {"steps": [{"op": "private"}]}, "steps[i].op"),
        ("act", {"steps": [{"op": "wait", "scope": ["private"]}]}, "steps[i].scope (string)"),
        ("act", {"steps": [{"op": "eval", "private": "private"}]}, "value"),
        ("act", {"steps": []}, "1–20"),
        ("snapshot", {"private": "private"}, "listed tool fields"),
        ("snapshot", {"find": ["private"]}, "find (string)"),
        ("snapshot", {"max_lines": "private"}, "max_lines (integer)"),
        ("reset", {"reload_auth": "private"}, "reload_auth (boolean)"),
    ):
        params: dict[str, object] = {"name": "browser_" + name, "arguments": args}
        result = await server.reply(
            msgspec.json.encode(dict(jsonrpc="2.0", id=1, method="tools/call", params=params))
        )
        assert result and result["error"]["code"] == -32602 and hint in result["error"]["message"]
        assert "private" not in str(result) and not called
    assert await server.reply(b'{"jsonrpc":"2.0","id":2,"method":"ping"}') == {
        "jsonrpc": "2.0",
        "id": 2,
        "result": {},
    }


@pytest.mark.parametrize("sig", [None, signal.SIGTERM, signal.SIGINT])
async def test_interrupted_call(tmp_path: Path, sig: signal.Signals | None) -> None:
    async with launch(tmp_path) as client:
        await client.tool("browser_reset", reload_auth=False)
        await client.tool("browser_act", steps=[{"op": "goto", "target": "/items/1"}])
        wait = {"op": "wait", "target": "text:Absent"}
        client.send(id=7, method="tools/call", params={"name": "browser_act", "arguments": {"steps": [wait]}})
        client.send(id=8, method="ping")
        await asyncio.sleep(0.05)
        children = descendants(client.proc.pid)
        start = time.monotonic()
        if sig:
            client.proc.send_signal(sig)
    assert time.monotonic() - start < 2
    assert not any(Path(f"/proc/{pid}").exists() for pid in children)


async def test_pipe_arrival_order(tmp_path: Path) -> None:
    async with launch(tmp_path) as client:
        await client.tool("browser_reset", reload_auth=False)
        await client.tool("browser_act", steps=[{"op": "goto", "target": "/panel"}])
        actions = {
            1: {"op": "eval", "value": "new Promise(r=>setTimeout(()=>r(++searches),100))"},
            2: {"op": "eval", "value": "searches"},
            3: {"op": "goto", "value": "/panel"},
        }
        for sequence, expected in (((1, 2), (1, 1)), ((2, 1), (1, 2)), ((3, 2), (None, 2))):
            for ident in sequence:
                params = {"name": "browser_act", "arguments": {"steps": [actions[ident]]}}
                client.send(id=ident, method="tools/call", params=params)
            for ident, value in zip(sequence, expected, strict=True):
                reply = msgspec.json.decode(await asyncio.wait_for(client.reader.readline(), 5))
                assert reply["id"] == ident
                body = msgspec.json.decode(reply["result"]["content"][0]["text"])
                if value is None:
                    assert not body["ok"] and body["steps_completed"] == 0
                else:
                    assert body["ok"] and body["eval_results"][0].splitlines()[1] == str(value)


async def test_more(tmp_path: Path) -> None:
    async with launch(tmp_path) as client:
        await client.tool("browser_reset", reload_auth=False)
        await client.tool("browser_act", steps=[{"op": "goto", "target": "/long"}])
        assert "Choice 1" in await client.tool("browser_snapshot", find=" 1 ")
        tree = check_usage(await client.tool("browser_snapshot", max_lines=1))
        assert len(tree.splitlines()) == 4 and tree.startswith("snapshot=s")
        assert "main Choices" in tree and "pass scope=" not in tree
        cursor = tree.split("next=")[1].split()[0]
        assert "Choice 1" in await client.tool("browser_snapshot", cursor=cursor)
        await client.tool("browser_reset", reload_auth=False)
        await client.tool("browser_snapshot", cursor=cursor, error=True)


async def test_panel_after_two_pages(tmp_path: Path) -> None:
    async with launch(tmp_path) as client:
        await client.tool("browser_reset", reload_auth=False)
        await client.tool(
            "browser_act",
            steps=[
                {"op": "goto", "target": "/panel"},
                {"op": "wait", "target": "testid:send", "save_as": "preview"},
                {"op": "wait", "target": "testid:filter", "save_as": "search"},
            ],
        )
        tree = await client.tool("browser_snapshot")
        assert "Cached (effects unknown): preview, search" in tree and "Side result" not in tree
        await client.tool(
            "browser_act",
            steps=[
                {"op": "wait", "target": "text:Search"},
                {"op": "click", "target": "search"},
                {"op": "wait", "target": "text:Side result"},
            ],
        )
        before = client.received
        first = check_usage(await client.tool("browser_snapshot", max_lines=55))
        cursor = first.split("next=")[1].split()[0]
        second = check_usage(await client.tool("browser_snapshot", cursor=cursor, max_lines=55))
        assert "Side result" not in first + second and "next=" in second
        saved = client.received
        assert check_usage(await client.tool("browser_snapshot", cursor=cursor, max_lines=55)) == second
        before += client.received - saved
        third = check_usage(
            await client.tool("browser_snapshot", cursor=second.split("next=")[1].split()[0], max_lines=55)
        )
        assert "Side result" in third and "next=" not in third and "Painted only" not in third
        rows = re.findall(r"button Row (\d+)", first + second + third)
        assert list(map(int, rows)) == list(range(130))
        sid = cursor.split(":")[0]
        assert {page.splitlines()[0] for page in (first, second, third)} == {f"snapshot={sid}"}
        assert not re.search(r"(?m)^ *s\d+:", first + second + third)
        full = client.received - before
        (search,) = re.findall(r"(?m)^ *((?:f\d+)?e\d+) button Search", first)
        waited = await client.tool("browser_act", steps=[{"op": "wait", "target": search}], snapshot_id=sid)
        assert msgspec.json.decode(waited)["ok"]
        before = client.received
        focused = check_usage(await client.tool("browser_snapshot", find="  sIdE rEsUlT "))
        assert "Side result" in focused and "next=" not in focused and "Cached" not in focused
        assert client.received - before < full
        counts = await client.tool("browser_act", steps=[{"op": "eval", "value": "[searches,writes]"}])
        assert "[1,0]" in msgspec.json.decode(counts)["eval_results"][0]


async def test_scope_and_partial_grid_evidence(tmp_path: Path) -> None:
    async with launch(tmp_path) as client:
        await client.tool("browser_reset", reload_auth=False)
        await client.tool(
            "browser_act",
            steps=[
                {"op": "goto", "target": "/items/grid"},
                *(
                    {"op": "wait", "target": s}
                    for s in ("testid:check", "text:Check", "role:button:Check", "css:#events")
                ),
            ],
        )
        tree = await client.tool("browser_snapshot")
        (owner, shell), (_, inner) = re.findall(r"(?m)^ *((?:f\d+)?e\d+) (f\d+) iframe", tree)
        sid = snapshot_id_of(tree)
        rows = "() => Array.from(document.querySelectorAll('[data-row]'), el => el.textContent)"
        query = {"op": "eval", "value": rows}
        ready = {"op": "wait", "target": "text:Details", "scope": inner}
        missing = await client.request(
            "tools/call", name="browser_act", arguments={"steps": [{"scope": inner}]}
        )
        assert "steps[i].op" in missing["error"]["message"] and "scroll" in missing["error"]["message"]
        invalid = await client.tool("browser_act", steps=[{**ready, "scope": "css:#private"}], error=True)
        assert "Unsupported scope" in invalid and "private" not in invalid and "Stale" not in invalid
        invalid = await client.tool("browser_snapshot", scope="main", error=True)
        assert "Unsupported scope" in invalid
        assert (await client.request("tools/list"))["result"]["tools"]
        results = msgspec.json.decode(
            await client.tool(
                "browser_act",
                steps=[
                    {**query, "scope": owner},
                    {**query, "scope": shell},
                    ready,
                    {**query, "scope": inner},
                    *(
                        {"op": "eval", "scope": inner, "value": "() => " + expr}
                        for expr in ("null", "false", "0")
                    ),
                ],
                snapshot_id=sid,
            )
        )
        assert results["ok"]
        observed = [msgspec.json.decode(item.splitlines()[1]) for item in results["eval_results"]]
        assert observed[:3] == [[], [], ["Item 1", "Item 2"]]
        assert observed[3] is None and observed[4] is False and type(observed[5]) is int and observed[5] == 0
        filtered = msgspec.json.decode(
            await client.tool(
                "browser_act",
                steps=[
                    ready,
                    {"op": "click", "target": "text:Filter", "scope": inner},
                    ready,
                    {**query, "scope": inner},
                ],
                snapshot_id=sid,
            )
        )
        assert '["Item 50"]' in filtered["eval_results"][0]
        empty = msgspec.json.decode(
            await client.tool(
                "browser_act",
                steps=[
                    ready,
                    {"op": "click", "target": "text:Find missing", "scope": inner},
                    {**ready, "target": "text:No results"},
                    {**query, "scope": inner},
                ],
                snapshot_id=sid,
            )
        )
        assert empty["ok"] and empty["eval_results"][0].splitlines()[1] == "[]"
        await client.tool("browser_snapshot")
        failure = await client.tool(
            "browser_act", steps=[{**query, "scope": inner}], snapshot_id=sid, error=True
        )
        assert "Stale" in failure and "eval_results" not in msgspec.json.decode(failure)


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
        with auth.profile(settings, True) as path:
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

        await client.tool("browser_reset", reload_auth=False)
        with simulated_lock(path, "synthetic-99999999") as marker:
            await status("LOCK_PRESENT. Owner unknown.")
            error = await client.tool("browser_reset", error=True)
            assert error.startswith("LOCK_PRESENT. Owner unknown.")
            assert "synthetic" not in error and "BUSY" not in error
            assert str(marker.readlink()) == "synthetic-99999999"
        saved = await client.tool("browser_reset")
        assert "Saved profile" in saved and "Agency selection" in saved
        info = check_usage(await client.tool("browser_snapshot", info_only=True))
        assert "profile=owned" in info and info.endswith("\npage=blank")
        await status("BUSY. Dokimos")
        await client.tool(
            "browser_act",
            steps=[
                {"op": "goto", "target": "/"},
                {"op": "eval", "value": "localStorage.ready='yes'"},
            ],
        )
        protected = [{"op": "goto", "target": "/protected"}]
        for _ in range(2):
            temporary = await client.tool("browser_reset", reload_auth=False)
            assert "Temporary" in temporary and "without saved sign-in" in temporary
            assert "before protected" in temporary
            assert saved.splitlines()[0] == temporary.splitlines()[0]
            assert not descendants(client.proc.pid)
            await status("VALID")
            failed = msgspec.json.decode(await client.tool("browser_act", steps=protected, error=True))
            assert "auth_expired" not in failed and "Sign-in verified" in failed["error"]
            assert failed["screenshot_path"]
            assert "Protected" in await client.tool("browser_snapshot")
        await client.tool("browser_reset")
        await client.tool("browser_act", steps=protected)
        assert "Protected" in await client.tool("browser_snapshot")
        for target in ("/bounce", "/401", "/login"):
            failure = await client.tool(
                "browser_act",
                steps=[{"op": "goto", "target": target}],
                snapshot=True,
                screenshot=True,
                error=True,
            )
            expired = msgspec.json.decode(failure)
            assert expired["auth_expired"] and "auth status --live" in expired["error"]
            assert "snapshot" not in expired and "screenshot_path" not in expired
            assert auth.offline_status(settings) == "UNCHECKED"
            if target == "/login":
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


async def test_mode_change_requires_new_connection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from collections.abc import AsyncIterator
    from contextlib import asynccontextmanager
    from typing import Any

    from playwright.async_api import BrowserContext, async_playwright

    from dokimos.browser import auth
    from dokimos.browser.shared import Reply
    from dokimos.core.config import App, StandingApproval, WorkspaceConfig
    from dokimos.core.config import Browser as BrowserCfg
    from dokimos.surface import build_info
    from synthetic_app import system_browser

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.chdir(workspace)
    cfg = WorkspaceConfig(App("https://app.example.test"), BrowserCfg(executable_path=system_browser()))
    with auth.profile(cfg, True):
        pass
    opened: list[object] = []

    @asynccontextmanager
    async def tracking_context(
        c: WorkspaceConfig, path: Path | str, headless: bool
    ) -> AsyncIterator[BrowserContext]:
        async with async_playwright() as pw:
            async with await pw.chromium.launch_persistent_context(
                path, **auth.launch_options(c, headless=headless)
            ) as context:
                opened.append(context)
                yield context

    ok_reply = Reply("<untrusted_evidence>\nok\n</untrusted_evidence>")
    transport = Mock(lost=False, call=AsyncMock(return_value=ok_reply))
    make_shared = Mock(return_value=transport)
    driver = auth.BrowserDriver(open_context=tracking_context)
    browser = Browser(
        tmp_path / "state.db", build_info(), load_cfg=lambda: cfg, make_shared=make_shared, driver=driver
    )
    server = mcp_server.Server(tmp_path / "state.db", browser=browser)
    try:
        snapshot = await server.call(Snapshot())
        assert not snapshot["isError"] and len(opened) == 1
        context: Any = opened[0]
        assert len(context.pages) == 1 and context.pages[0].url == "about:blank"
        page = context.pages[0]
        await page.set_content('<input value="draft">')
        assert not (await server.call(Act([MacroStep("eval", value="1")])))["isError"]

        cfg = WorkspaceConfig(
            cfg.app,
            BrowserCfg(shared=True, headless=False),
            standing_approval=StandingApproval("North", ("edit",)),
        )
        params = {"name": "browser_snapshot", "arguments": {"info_only": True}}
        reply = await server.reply(
            msgspec.json.encode({"jsonrpc": "2.0", "method": "tools/call", "id": 1, "params": params})
        )
        assert reply and server.build in reply["result"]["content"][0]["text"]
        info_text = reply["result"]["content"][0]["text"]
        assert "\npage=open\n" in info_text
        assert "mode=shared approval=none" in info_text and "settings=changed" in info_text
        assert "North" not in info_text
        next_snap = await server.call(Snapshot())
        assert not next_snap["isError"]
        assert context.pages == [page] and await page.input_value("input") == "draft"
        make_shared.assert_not_called()
    finally:
        await browser.close()

    opened.clear()
    fresh_browser = Browser(
        server.database, server.build, load_cfg=lambda: cfg, make_shared=make_shared, driver=driver
    )
    fresh = mcp_server.Server(server.database, browser=fresh_browser)
    info = msgspec.json.encode({"jsonrpc": "2.0", "method": "tools/call", "id": 1, "params": params})
    try:
        for _ in range(2):
            reply = await fresh.reply(info)
            assert reply and "\npage=unknown\n" in reply["result"]["content"][0]["text"]
            assert not opened
            assert not (await fresh.call(Snapshot()))["isError"]
        assert make_shared.call_count == 1 and make_shared.call_args.args == (cfg, fresh.build)
        assert transport.call.await_count == 2
        assert not opened
    finally:
        await fresh_browser.close()


async def test_status_preserves_failed_connection(tmp_path: Path) -> None:
    calls: list[Command] = []

    class FailedBrowser:
        async def execute(self, command: Command) -> Outcome:
            calls.append(command)
            return Outcome(error="pending")

        def info(self) -> BrowserInfo:
            return BrowserInfo("none", None)

        async def close(self) -> None:
            pass

    server = mcp_server.Server(tmp_path / "absent.db", browser=FailedBrowser())
    cases: list[dict[str, object]] = [
        {"info_only": False},
        {"info_only": 1},
        {"info_only": "true"},
        {"info_only": True, "max_lines": 55},
        {"info_only": True},
    ]
    for args in cases:
        params = {"name": "browser_snapshot", "arguments": args}
        reply = await server.reply(
            msgspec.json.encode({"jsonrpc": "2.0", "method": "tools/call", "id": 1, "params": params})
        )
        assert reply and not calls and not server.database.exists()
        if args.get("info_only") is True and len(args) == 1:
            assert server.build in reply["result"]["content"][0]["text"]
        else:
            assert reply["error"]["code"] == -32602
    assert (await server.call(Snapshot())) == mcp_server.content("pending", True)
    assert len(calls) == 1 and not server.database.exists()


async def test_info_only_reads_the_clock_on_every_call(tmp_path: Path) -> None:
    class IdleBrowser:
        async def execute(self, command: Command) -> Outcome:
            raise AssertionError("The Info-only Check reached the page")

        def info(self) -> BrowserInfo:
            return BrowserInfo("open", None)

        async def close(self) -> None:
            pass

    zone = timezone(-timedelta(hours=3, minutes=30))
    ticks = iter([datetime(2026, 1, 31, 23, 59, 59, 999_999, zone), datetime(2026, 2, 1, 0, 0, 0, 0, zone)])
    server = mcp_server.Server(tmp_path / "unused.db", browser=IdleBrowser(), clock=lambda: next(ticks))
    params = {"name": "browser_snapshot", "arguments": {"info_only": True}}
    request = msgspec.json.encode({"jsonrpc": "2.0", "method": "tools/call", "id": 1, "params": params})
    for expected in ("2026-01-31T23:59:59.999-03:30", "2026-02-01T00:00:00.000-03:30"):
        reply = await server.reply(request)
        assert reply
        body = check_usage(reply["result"]["content"][0]["text"])
        assert body.splitlines()[-2:] == [f"now={expected}", "page=open"]


@pytest.mark.parametrize(
    ("shared", "headless", "expected"),
    [
        (False, True, "headless=true"),
        (False, False, "headless=false"),
        (True, False, None),
    ],
)
async def test_info_only_reports_headless_only_in_default_mode(
    tmp_path: Path, shared: bool, headless: bool, expected: str | None
) -> None:
    from dokimos.core.config import App, WorkspaceConfig
    from dokimos.core.config import Browser as BrowserCfg

    cfg = WorkspaceConfig(
        App("https://app.example.test"), browser=BrowserCfg(shared=shared, headless=headless)
    )

    class IdleBrowser:
        async def execute(self, command: Command) -> Outcome:
            raise AssertionError("The Info-only Check reached the page")

        def info(self) -> BrowserInfo:
            return BrowserInfo("open", cfg)

        async def close(self) -> None:
            pass

    now = datetime(2026, 2, 1, 12, 0, 0, tzinfo=UTC)
    server = mcp_server.Server(tmp_path / "unused.db", browser=IdleBrowser(), clock=lambda: now)
    params = {"name": "browser_snapshot", "arguments": {"info_only": True}}
    request = msgspec.json.encode({"jsonrpc": "2.0", "method": "tools/call", "id": 1, "params": params})
    reply = await server.reply(request)
    assert reply
    lines = check_usage(reply["result"]["content"][0]["text"]).splitlines()
    assert lines[-2:] == ["now=2026-02-01T12:00:00.000+00:00", "page=open"]
    assert "headless=" not in browser_settings(cfg)
    if expected is None:
        assert "headless=" not in lines[1]
    else:
        assert expected in lines[1]


async def test_eof_does_not_cancel_slow_browser_close(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import sys

    closed = False

    class SlowCloseBrowser:
        async def execute(self, command: Command) -> Outcome:
            return Outcome(text="ok")

        def info(self) -> BrowserInfo:
            return BrowserInfo("none", None)

        async def close(self) -> None:
            nonlocal closed
            await asyncio.sleep(0.6)
            closed = True

    read_fd, write_fd = os.pipe()
    os.close(write_fd)
    with os.fdopen(read_fd, "rb", buffering=0) as fake_stdin:
        monkeypatch.setattr(sys, "stdin", type("Stdin", (), {"buffer": fake_stdin})())
        await mcp_server._serve(mcp_server.Server(tmp_path / "unused.db", browser=SlowCloseBrowser()))
    assert closed


async def test_info_only_rechecks_install_without_rereading_unchanged_files(tmp_path: Path) -> None:
    import os

    reads: list[Path] = []

    class InstalledPlugin(Path):
        def read_bytes(self) -> bytes:
            reads.append(self)
            return super().read_bytes()

    module = tmp_path / "lib/dokimos/core/build.py"
    for path in (
        module,
        *(tmp_path / name for name in ("scripts/dokimos", ".mcp.json", "uv.lock", "pyproject.toml")),
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("original")
    params = {"name": "browser_snapshot", "arguments": {"info_only": True}}
    request = msgspec.json.encode({"jsonrpc": "2.0", "method": "tools/call", "id": 1, "params": params})

    async def check(expected: str) -> None:
        reply = await server.reply(request)
        assert reply and f"installed={expected}" in reply["result"]["content"][0]["text"]

    server = mcp_server.Server(tmp_path / "unused.db", plugin=InstalledPlugin(tmp_path))
    assert module in reads
    reads.clear()
    await check("match")
    await check("match")
    assert not reads
    blocked = module.parent / "blocked"
    blocked.mkdir(mode=0)
    try:
        if not os.access(blocked, os.R_OK):
            await check("unknown")
    finally:
        blocked.chmod(0o700)
    await check("match")
    stamp = module.stat().st_mtime_ns
    module.write_text("modified")
    os.utime(module, ns=(stamp, stamp))
    await check("changed")
    module.write_text("original")
    await check("match")
    extra = module.with_name("extra.py")
    extra.write_text("new")
    await check("changed")
    extra.unlink()
    await check("match")
    (tmp_path / "uv.lock").unlink()
    await check("changed")


async def test_map_query_matches_saved_context_when_workspace_evidence_returns(tmp_path: Path) -> None:
    from sample_code import command
    from test_knowledge import declaration, signals

    signals(tmp_path)
    file = declaration(tmp_path, "contract")
    missing = file.rename(file.with_suffix(".away"))
    command(tmp_path, "context", "/signals")
    async with connect(tmp_path, Path.home()) as client:
        await client.request("initialize", protocolVersion="2024-11-05", capabilities={})
        client.send(method="notifications/initialized")
        saved = command(tmp_path, "context", "--no-sync", "/signals").rstrip("\n")
        packet = await client.tool("map_query", mode="context", target="/signals")
        assert check_usage(packet) == saved
        assert "Gap: Workspace evidence" in packet and "LatestStatus" not in packet and "R1" not in packet
        missing.rename(file)
        command(tmp_path, "context", "/signals")
        saved = command(tmp_path, "context", "--no-sync", "/signals").rstrip("\n")
        recovered = await client.tool("map_query", mode="context", target="/signals")
        assert check_usage(recovered) == saved
        assert "Gap: Workspace evidence" not in recovered and "LatestStatus" in recovered


async def test_map_query_takes_higher_limits(tmp_path: Path) -> None:
    from contextlib import closing

    from dokimos.codemap.sync import sync_repos
    from dokimos.store import db
    from sample_code import grow_chain, workspace

    cfg = workspace(tmp_path)
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        sync_repos(conn, cfg.repos)
    grow_chain(tmp_path / ".dokimos/state.db")
    async with connect(tmp_path, Path.home()) as client:
        (tool,) = [
            t for t in (await client.request("tools/list"))["result"]["tools"] if t["name"] == "map_query"
        ]
        properties = tool["inputSchema"]["properties"]
        assert properties["timeout"] == {"type": "number"} and properties["max_nodes"] == {"type": "integer"}
        chain: dict[str, Any] = {"mode": "trace", "target": "/other"}
        # Either default limit can stop this first. The machine decides which.
        partial = await client.tool("map_query", **chain)
        assert "stopped (" in partial and "Nodes visited: " in partial and "Elapsed: " in partial
        full = await client.tool("map_query", **chain, timeout=5, max_nodes=12000)
        assert "9002 definitions" in full or "5000 ms deadline)" in full or "database time limit)" in full
        for limits, hint in (
            ({"timeout": 9.87}, "Use a timeout from 0.25 to 5.0 seconds."),
            ({"max_nodes": 98765}, "Use a node limit from 100 to 50000."),
        ):
            assert check_usage(await client.tool("map_query", error=True, **chain, **limits)) == hint
        client.writer.write(
            b'{"jsonrpc":"2.0","id":7,"method":"tools/call","params":{"name":"map_query",'
            b'"arguments":{"mode":"find","target":"x","timeout":1e999}}}\n'
        )
        reply = await asyncio.wait_for(client.reader.readline(), 6)
        assert b"999" not in reply and (b"error" in reply or b"Use a timeout from" in reply)


async def test_map_query_is_read_only_and_starts_no_browser(tmp_path: Path) -> None:
    from contextlib import closing

    from dokimos.core.models import MapQuery
    from dokimos.store import db
    from sample_code import command, lookup, workspace

    def strip_ms(text: str) -> str:
        return re.sub(r" ms=\d+(?= saved=|$)", "", text.rstrip("\n"))

    workspace(tmp_path)
    async with launch(tmp_path) as client:
        await client.request("initialize", protocolVersion="2024-11-05", capabilities={})
        client.send(method="notifications/initialized")

        # Missing map: fails cleanly without creating state.db or spawning Playwright.
        missing = await client.tool("map_query", mode="trace", target="/orders", error=True)
        assert "No saved map" in missing
        assert not (tmp_path / ".dokimos/state.db").exists()
        assert not descendants(client.proc.pid)

        # Sync via CLI, then snapshot DB state.
        routes = tmp_path / "web/routes.tsx"
        (routes.parent / "src").mkdir()
        orders = (routes.parent / "Orders.tsx").rename(routes.parent / "src/Orders.tsx")
        orders.write_text(orders.read_text().replace("./Badge", "../Badge"))
        routes.write_text(
            routes.read_text().replace("./Orders", "./src/Orders").replace("/other", "/items/:itemId")
        )
        routes.write_text(
            routes.read_text().replace("<div/>", '<button data-testid="apply" onClick={apply}>Apply</button>')
        )
        spec = tmp_path / "specs/main.spec.ts"
        spec.write_text(spec.read_text().replace("/orders?private", "/items/42"))
        command(tmp_path, "map", "sync")
        db_path = tmp_path / ".dokimos/state.db"
        with closing(db.connect(db_path)) as conn:
            before_dump = list(conn.iterdump())

        for mode in ("trace", "context"):
            reply = await client.tool("map_query", mode=mode, target="/items/:itemId")
            full = lookup(db_path, MapQuery(mode, target="/items/:itemId")).text
            for hint in (
                "button_save",
                "role:button:Save",
                "frame:#form",
                "testid:apply",
                "Other.onClick → apply",
                "/items/42",
                "source",
            ):
                assert hint in full, full
                assert hint in reply or "ms deadline)" in reply, reply

        dossier = await client.tool("map_query", mode="context", target="/items/:itemId", details=True)
        assert check_usage(dossier) == command(tmp_path, "context", "/items/:itemId", "--details").rstrip()
        assert "Other.onClick → apply" in dossier and "/items/42" in dossier

        settings = tmp_path / ".dokimos/config.toml"
        with settings.open("a") as f:
            f.write('[standing_approval]\nagency="North Fleet"\nrole="QA"\nallow=["edit"]\n')
            f.write("[map]\ndiscovery_excerpts=7\n")
        metadata = 'mode=default approval={"agency":"North Fleet","allow":["edit"],"role":"QA"}'
        info = await client.tool("browser_snapshot", info_only=True)
        assert metadata in info and "act=field_state" in info
        for target in ("/orders", "StatusBadge", "src/Orders.tsx", "web:src/Orders.tsx"):
            packet = await client.tool("map_query", mode="context", target=target)
            packet = check_usage(packet)
            assert packet == command(tmp_path, "context", "--no-sync", target).rstrip("\n")
            assert "/orders" in packet and "map saved saved=" in packet
            footer = packet.rsplit("\n", 1)[1]
            assert "discovery_excerpts=7" in footer
            assert metadata in footer and "act=field_state" in footer and "info_only" in footer

        # Each mode reaches the shared Map Lookup module unchanged, or says the real time limit stopped it.
        for args in (
            {"mode": "find", "target": "StatusBadge"},
            {"mode": "trace", "target": "/orders", "focus": "StatusBadge"},
            {"mode": "impact", "target": "StatusBadge", "top": 2},
            {"mode": "unresolved", "source": 1, "files": True, "details": True},
        ):
            expected = lookup(db_path, msgspec.convert(args, MapQuery)).text
            reply = await client.tool("map_query", error=False, **args)
            assert "ms deadline)" in reply or strip_ms(check_usage(reply)) == strip_ms(expected), args

        first = command(tmp_path, "impact", "--top", "1", "--", "StatusBadge").rstrip()
        assert (
            check_usage(await client.tool("map_query", mode="impact", target="StatusBadge", top=1)) == first
        )
        after = first.split("--after ")[1].split()[0]
        second = await client.tool("map_query", mode="impact", target="StatusBadge", top=1, after=after)
        assert "/orders" in second and "/invoices" not in second
        assert (
            check_usage(second)
            == command(tmp_path, "impact", "--top", "1", "--after", after, "--", "StatusBadge").rstrip()
        )
        assert "Invalid Impact" in await client.tool(
            "map_query", mode="impact", target="StatusBadge", top=1, after=after + "1", error=True
        )

        # Warm route trace latency over stdio MCP (excluding cold import).
        timings = []
        for _ in range(10):
            t0 = time.perf_counter()
            await client.tool("map_query", mode="trace", target="/orders")
            timings.append((time.perf_counter() - t0) * 1000)
        timings.sort()
        assert timings[len(timings) // 2] < 50.0

        # Invalid arguments stay sanitized (never echoing untrusted strings).
        bad_mode = await client.request(
            "tools/call", 99, name="map_query", arguments={"mode": "secret_bad_mode"}
        )
        assert bad_mode["error"]["code"] == -32602 and "secret_bad_mode" not in bad_mode["error"]["message"]
        bad_combo = await client.tool(
            "map_query", mode="trace", target="/orders", setting="secret_val", error=True
        )
        assert "secret_val" not in bad_combo

        # Zero Playwright processes spawned and zero SQLite writes performed.
        assert not descendants(client.proc.pid)
        with closing(db.connect(db_path)) as conn:
            assert list(conn.iterdump()) == before_dump


async def test_capabilities_name_only_what_the_tools_offer() -> None:
    from dokimos.surface import build_info

    tools = {t["name"]: t["inputSchema"]["properties"] for t in mcp_server.TOOLS}
    operations = tools["browser_act"]["steps"]["items"]["properties"]["op"]["enum"]
    offered = {
        "act": {*tools["browser_act"], *operations},
        "map": {name.removeprefix("map_") for name in tools if name.startswith("map_")},
        "snapshot": set(tools["browser_snapshot"]),
    }
    listed = dict(part.split("=") for part in build_info().split()[3:])
    assert listed.keys() == offered.keys()
    for tool, features in listed.items():
        assert set(features.split(",")) <= offered[tool], tool


async def test_inline_ui_check_and_filtered_scope(tmp_path: Path) -> None:
    async with launch(tmp_path) as client:
        await client.tool("browser_reset", reload_auth=False)
        steps = [
            {"op": "goto", "target": "/items/1"},
            {"op": "check", "target": "css:h1", "value": "text=Sample"},
        ]
        result = msgspec.json.decode(await client.tool("browser_act", steps=steps, screenshot=True))
        assert result["ok"] and result["steps_completed"] == 2 and "snapshot" not in result
        assert "check_failed" not in result
        assert result["evidence"] and (tmp_path / result["screenshot_path"]).is_file()
        ready = [{"op": "check", "target": "css:#form", "value": "visible"}]
        first = msgspec.json.decode(
            await client.tool("browser_act", steps=ready, snapshot=True, find="Submit")
        )
        assert "Unfiltered after view change" in first["snapshot"] and "Open" in first["snapshot"]
        repeat = msgspec.json.decode(
            await client.tool("browser_act", steps=ready, snapshot=True, find="Submit")
        )
        tree = repeat["snapshot"]
        assert "Submit" in tree and "Open" not in tree
        scope = re.search(r"(f\d+) iframe", tree)
        assert scope
        scoped = msgspec.json.decode(
            await client.tool(
                "browser_act", steps=ready, snapshot=True, snapshot_id=snapshot_id_of(tree), scope=scope[1]
            )
        )
        assert "Submit" in scoped["snapshot"] and "Open" not in scoped["snapshot"]
        failed = await client.tool(
            "browser_act",
            steps=[{"op": "check", "target": "css:h1", "value": "text=Wrong"}],
            error=True,
        )
        assert "Sample" not in failed and "Wrong" not in failed
        body = msgspec.json.decode(failed)
        assert body["steps_completed"] == 0 and "text" in body["error"] and body["evidence"]
        assert body["check_failed"] is True
        assert (tmp_path / body["screenshot_path"]).is_file()


async def test_dialogs_dismissed_without_leaking_messages(tmp_path: Path) -> None:
    async with launch(tmp_path) as client:
        await client.tool("browser_reset", reload_auth=False)
        steps = [
            {"op": "goto", "target": "/items/1"},
            {"op": "eval", "value": "alert('private'); [confirm('private'), prompt('private','secret')]"},
            {"op": "check", "target": "css:h1", "value": "text=Sample"},
        ]
        raw = await client.tool("browser_act", steps=steps, screenshot=True)
        result = msgspec.json.decode(raw)
        assert result["ok"] and result["steps_completed"] == 3 and "[false,null]" in result["eval_results"][0]
        assert (tmp_path / result["screenshot_path"]).is_file()
        assert "private" not in raw and "secret" not in raw
        assert result["evidence"]["dialog"] == 3
        assert result["errors_observed"] == [
            f"<untrusted_evidence>\ndialog {kind}\n</untrusted_evidence>"
            for kind in ("alert", "confirm", "prompt")
        ]


async def test_bound_requests_fit_existing_local_and_shared_contract(tmp_path: Path) -> None:
    from dokimos.browser.shared.protocol import Request

    browser = Mock(spec=Browser)
    browser.execute = AsyncMock(return_value=Outcome(result=StepResult(True, 3, "/items/1073")))
    server = mcp_server.Server(tmp_path / "unused.db", browser=browser)
    visit = [
        MacroStep("goto", "/items/1073"),
        MacroStep("wait", "css:#ready"),
        MacroStep("check", "css:#id", "text=1073"),
    ]
    checks = [
        MacroStep("check", target, value, "f1")
        for target, value in (
            ("css:#total", "text=40"),
            ("css:#status", "text=Paid"),
            ("css:#save", "disabled"),
        )
    ]
    for steps, snapshot in ((visit, None), (checks, "s1")):
        act = Act(steps, "b.123456789abc.invoice", screenshot=True, snapshot_id=snapshot)
        params = dict(name="browser_act", arguments=act)
        wire = msgspec.json.encode(dict(jsonrpc="2.0", id=1, method="tools/call", params=params))
        reply = await server.reply(wire)
        assert reply and not reply["result"]["isError"]
        sent = browser.execute.await_args.args[0]
        assert sent == act
        assert msgspec.json.decode(msgspec.json.encode(Request.tool(sent)), type=Request).act == act


@pytest.mark.parametrize("output", ["", "READY\n", "READY\n{}\n"])
async def test_stalled_worker_is_reaped(output: str) -> None:
    import sys

    from dokimos.surface.standby import handoff

    reader = asyncio.StreamReader()
    reader.feed_eof()
    script = f"import time; print({output!r}, end='', flush=True); time.sleep(10)"
    command = [sys.executable, "-IS", "-c", script]
    workers = []

    async def spawn(*args: str, **kwargs: Any) -> asyncio.subprocess.Process:
        worker = await asyncio.create_subprocess_exec(*args, **kwargs)
        workers.append(worker)
        return worker

    async with asyncio.timeout(3):
        with pytest.raises(SystemExit, match="timed out"):
            await handoff(reader, command, (b"init\n", b""), b"call\n", spawn=spawn, grace_seconds=0.2)
    assert workers[0].returncode == -signal.SIGKILL
