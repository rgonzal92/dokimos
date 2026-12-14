"""TEST-014. Keep the marketplace, instructions, CLI and browser tools in sync."""

import re
import shlex
from pathlib import Path

import msgspec

from dokimos.surface.mcp_server import TOOLS
from sample_code import command

ROOT = Path(__file__).resolve().parents[1]


def test_plugin_contract(tmp_path: Path) -> None:
    plugin = ROOT / ".claude-plugin"
    manifest = msgspec.json.decode((plugin / "plugin.json").read_bytes())
    market = msgspec.json.decode((plugin / "marketplace.json").read_bytes())
    (entry,) = market["plugins"]
    assert entry["name"] == market["name"] == manifest["name"] == "dokimos"
    assert entry["source"] == "./"
    assert (ROOT / entry["source"]).resolve() == ROOT
    assert msgspec.json.decode((ROOT / ".mcp.json").read_bytes())["mcpServers"]["dokimos"]["args"] == ["mcp"]
    tools: set[str] = set()
    commands = set()
    for name in ("map", "explore", "test"):
        text = (ROOT / "skills" / name / "SKILL.md").read_text()
        assert text.startswith(f"---\nname: {name}\ndescription: ") and len(text.splitlines()) < 60
        assert "Never write to Jira" in text and "repository-wide searches" in text
        assert "PASS" in text and "FAIL" in text and "screenshot" in text and "passive" in text
        assert "acli " not in text and "mcp__" not in text
        if name != "map":
            for required in ("errors_observed", "screenshot=true", "BLOCKED", "save_as", ".dokimos/runs/"):
                assert required in text
        tools.update(re.findall(r"\bbrowser_\w+", text))
        for invocation in re.findall(r"\x60dokimos ([^\x60]+)\x60", text):
            args = shlex.split(invocation)
            words = [arg for arg in args if arg.isalpha()]
            commands.add(" ".join(words))
            assert "usage:" in command(tmp_path, *args, "--help")
    assert tools == {tool["name"] for tool in TOOLS}
    assert commands == {"map sync", "doctor", "context", "auth login", "finding add"}
