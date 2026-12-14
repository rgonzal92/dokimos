"""TEST-014 and TEST-015. Verify the plugin contract and replay real browser actions."""

import re
import shlex
import time
import tomllib
from pathlib import Path

import msgspec
import pytest

from dokimos import __version__
from dokimos.surface.mcp_server import TOOLS
from mcp_client import launch
from sample_code import command, workspace

ROOT = Path(__file__).resolve().parents[1]


def test_plugin_contract(tmp_path: Path) -> None:
    plugin = ROOT / ".claude-plugin"
    manifest = msgspec.json.decode((plugin / "plugin.json").read_bytes())
    market = msgspec.json.decode((plugin / "marketplace.json").read_bytes())
    (entry,) = market["plugins"]
    assert entry["name"] == market["name"] == manifest["name"] == "dokimos"
    assert entry["source"] == "./"
    assert (ROOT / entry["source"]).resolve() == ROOT
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    packages = tomllib.loads((ROOT / "uv.lock").read_text())["package"]
    locked = next(p for p in packages if p["name"] == "dokimos")
    assert manifest["version"] == project["version"] == locked["version"] == __version__ == "0.1.0"
    prefix = '"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}"'
    setup = (ROOT / "skills/setup/SKILL.md").read_text()
    assert "disable-model-invocation: true" in setup and len(setup.splitlines()) < 60
    assert prefix in setup and "allowed-tools" not in setup
    assert setup.index("--check") < setup.index("explicit approval") < setup.index("--install")
    for step in ("`init`", "`doctor`", "`auth login`", "`auth status --live`", "/mcp", "browser_reset"):
        assert step in setup
    assert "doctor --jira" in setup and "usage:" in command(tmp_path, "doctor", "--jira", "--help")
    for skill in ("setup", "test", "explore"):
        rules = (ROOT / "skills" / skill / "SKILL.md").read_text()
        for phrase in (
            "active selection",
            "re-read",
            "unique",
            "BLOCKED",
            "after reset",
            "authorize",
            "never replay",
        ):
            assert phrase in rules.lower() if phrase != "BLOCKED" else phrase in rules
    tools: set[str] = set()
    commands = set()
    for name in ("map", "explore", "test"):
        text = (ROOT / "skills" / name / "SKILL.md").read_text()
        assert text.startswith(f"---\nname: {name}\ndescription: ") and len(text.splitlines()) < 60
        assert "Never write to Jira" in text and "repository-wide searches" in text
        assert "PASS" in text and "FAIL" in text and "screenshot" in text and "passive" in text
        assert "acli " not in text and "mcp__" not in text
        if name == "map":
            assert all(key in text for key in ("test_files", "skipped_unbound", "seeded_controls"))
        if name == "test":
            assert "missing criteria" in text and "BLOCKED" in text
        if name != "map":
            assert "cursor" in text and "never replay" in text.lower()
            assert "graphql_checked" in text and "none observed" in text and "incomplete" in text
            for required in ("errors_observed", "screenshot=true", "BLOCKED", "save_as", ".dokimos/runs/"):
                assert required in text
        tools.update(re.findall(r"\bbrowser_\w+", text))
        assert "/dokimos:setup" in text and "`dokimos " not in text
        for invocation in re.findall(r"\x60" + re.escape(prefix) + r" ([^\x60]+)\x60", text):
            args = shlex.split(invocation)
            words = [arg for arg in args if arg.isalpha()]
            commands.add(" ".join(words))
            assert "usage:" in command(tmp_path, *args, "--help")
    assert tools == {tool["name"] for tool in TOOLS}
    assert commands == {"map sync", "doctor", "context", "auth login", "finding add"}


def _ref(snapshot: str, label: str) -> str:
    match = re.search(r"(s\d+:(?:f\d+)?e\d+) " + label, snapshot)
    assert match, snapshot
    return match[1]


@pytest.mark.asyncio
async def test_cold_and_warm(tmp_path: Path) -> None:
    workspace(tmp_path)
    ticket = tmp_path / "ticket.txt"
    ticket.write_text("Invoices\n## Acceptance Criteria\nReject negative amounts before submitting.")
    context = ("context", "TEST-101", "--paste", "@ticket.txt")
    async with launch(tmp_path) as client:
        assert "pages=3" in command(tmp_path, "map", "sync")
        packet = command(tmp_path, *context)
        assert "Reject negative" in packet and "/invoices" in packet and "StatusValidator" in packet
        await client.request("initialize", protocolVersion="2024-11-05", capabilities={})
        client.send(method="notifications/initialized")
        steps = [
            {"op": "goto", "target": "/invoices"},
            {"op": "fill", "target": "reference", "value": "sample"},
            {"op": "select", "target": "region", "value": "West"},
            {"op": "fill", "target": "amount", "value": "-1"},
            {"op": "click", "target": "submit"},
        ]
        labels = ["textbox Reference", "combobox Region", "textbox Amount", "button Submit"]
        measurements = []
        for warm in (False, True):
            # Start both runs in a clean tab. Measure every response byte, including JSON-RPC framing.
            await client.tool("browser_reset")
            client.calls.clear()
            start_bytes = client.received
            start = time.perf_counter()
            batch = steps
            if not warm:
                first = await client.tool("browser_act", steps=steps[:1])
                assert msgspec.json.decode(first)["steps_completed"] == 1
                for offset in (1, 3):
                    tree = await client.tool("browser_snapshot")
                    batch = [
                        {**step, "target": _ref(tree, labels[i - 1]), "save_as": step["target"]}
                        for i, step in enumerate(steps[offset : offset + 2], offset)
                    ]
                    if offset == 1:
                        inputs = await client.tool("browser_act", steps=batch)
                        assert msgspec.json.decode(inputs)["steps_completed"] == 2
            text = await client.tool("browser_act", steps=batch, screenshot=True, run_id="TEST-101")
            measurements.append((client.received - start_bytes, time.perf_counter() - start))
            assert client.calls.count("browser_snapshot") == (0 if warm else 2)
            result = msgspec.json.decode(text)
            assert result["ok"] and result["steps_completed"] == len(batch)
            assert "HTTP 500" in str(result["errors_observed"])
            shot = result["screenshot_path"]
            assert (tmp_path / shot).read_bytes().startswith(b"\x89PNG")
            finding = command(
                tmp_path,
                "finding",
                "add",
                "--route",
                "/invoices",
                "--ticket",
                "TEST-101",
                "--title",
                "Negative amount",
                "--symptom",
                "Server error",
                "--http-status",
                "500",
                "--screenshot",
                shot,
            ).strip()
            assert finding in command(tmp_path, *context)
        assert command(tmp_path, "finding", "list").count("Negative amount") == 1
    (cold_bytes, cold_seconds), (warm_bytes, warm_seconds) = measurements
    print(f"Cold {cold_bytes} bytes in {cold_seconds:.3f}s. Warm {warm_bytes} bytes in {warm_seconds:.3f}s.")
    assert warm_bytes <= 0.30 * cold_bytes
    assert warm_seconds < cold_seconds


@pytest.mark.asyncio
async def test_ticket_to_reuse(tmp_path: Path) -> None:
    from contextlib import closing
    from unittest.mock import patch

    from dokimos.store import db
    from dokimos.surface.context_packet import packet
    from sample_code import noisy_workspace

    cfg = noisy_workspace(tmp_path)
    config = tmp_path / ".dokimos/config.toml"
    with config.open("a") as stream:
        stream.write('\n[[counted_controls]]\nroute="/counts"\nintent="pending"\n')
    with (
        closing(db.connect(tmp_path / ".dokimos/state.db")) as conn,
        patch("dokimos.jira.client.shutil") as finder,
        patch("dokimos.jira.client.subprocess") as cli,
    ):
        finder.which.return_value = "fake"
        cli.run.return_value.stdout = (
            '{"summary":"StatusBadge","description":"Acceptance Criteria: verify count"}'
        )
        brief = packet(conn, cfg, "DEMO-101")
        assert cli.run.call_args.kwargs["timeout"] > 50
        assert "verify count" in brief and "/orders" in brief and "/invoices" in brief
        assert "/extra" not in brief and "StatusValidator" in brief
        cli.run.return_value.stdout = '{"summary":"No criteria"}'
        assert "BLOCKED" in packet(conn, cfg, "DEMO-102")
    async with launch(tmp_path) as client:
        await client.tool("browser_act", steps=[{"op": "goto", "target": "/long"}])
        tree = await client.tool("browser_snapshot")
        while "next=" in tree:
            tree = await client.tool("browser_snapshot", cursor=tree.split("next=")[-1].split()[0])
        steps = [{"op": "click", "target": _ref(tree, "button Finish")}, {"op": "goto", "target": "/counts"}]
        await client.tool("browser_act", steps=steps)
        tree = await client.tool("browser_snapshot")
        learn = [{"op": "click", "target": _ref(tree, "button 1 New"), "save_as": "pending"}]
        await client.tool("browser_act", steps=learn)
        replay = [{"op": "click", "target": "pending"}]
        batch = msgspec.json.decode(await client.tool("browser_act", steps=replay, screenshot=True))
        assert batch["healed_locators"] == ["pending"] and batch["screenshot_path"]
        # This synthetic criterion requires GraphQL evidence. No requests were observed.
        evidence = batch["evidence"]
        assert evidence["graphql_checked"] == 0 and evidence["graphql_incomplete"] == 0
        rules = (ROOT / "skills/test/SKILL.md").read_text()
        assert "Required missing or incomplete\nGraphQL evidence means BLOCKED" in rules
        assert "selection" in await client.tool("browser_reset")
        client.calls.clear()
        again = msgspec.json.decode(await client.tool("browser_act", steps=[steps[-1], *replay]))
        assert again["ok"] and client.calls == ["browser_act"]
