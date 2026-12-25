"""TEST-014 and TEST-015. Verify the plugin contract and replay real browser actions."""

import json
import re
import shlex
import tomllib
from pathlib import Path

import msgspec
import pytest

from dokimos import __version__
from dokimos.core.config import MapSettings
from dokimos.surface.mcp_server import TOOLS
from mcp_client import launch
from sample_code import command, workspace
from skill_guides import STEP, broken_step_references
from synthetic_app import snapshot_id_of

ROOT = Path(__file__).resolve().parents[1]


LAUNCHER = '"${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PROJECT_DIR}"'
PLANNERS = ("generate-smoke", "generate-regression")
GUIDE = "`${CLAUDE_PLUGIN_ROOT}/skills/run/report.md`"


def test_skill_links() -> None:
    skills = ROOT / "skills"
    guides = {path.relative_to(skills).as_posix(): path.read_text() for path in skills.rglob("*.md")}
    linked = set()
    for name, text in guides.items():
        assert text.strip(), name
        targets = set(re.findall(r"skills/([\w/-]+\.md)", text))
        assert targets <= guides.keys(), (name, targets - guides.keys())
        linked.update(targets)
    assert all(name.endswith("/SKILL.md") or name in linked for name in guides)
    assert STEP.findall(guides["run/report.md"].split("## Browser safety and evidence")[1]) == ["4", "5"]
    assert "## Generator research\n" in guides["run/authoring.md"]
    for name, required in {
        "generate-regression/SKILL": ("run/ledger", "run/plan-format"),
        "generate-smoke/SKILL": ("run/ledger", "run/plan-format"),
        "run/plan-format": ("run/authoring", "run/preview"),
        "run/report": (
            "run/protected",
            "run/authority",
            "run/deployment",
            "run/intermittent",
            "test/recording",
            "run/reviews",
            "run/session",
            "run/entries",
            "run/recovery",
        ),
        "run/SKILL": ("run/saved-plan", "run/report"),
        "bug-hunt/SKILL": ("run/report",),
        "test/SKILL": ("generate-regression/SKILL", "run/SKILL"),
        "test/verification": ("test/exports", "test/recording", "test/attachments", "test/number"),
    }.items():
        for target in required:
            assert f"skills/{target}.md" in guides[name + ".md"], (name, target)


@pytest.mark.parametrize(
    "path", sorted((ROOT / "skills").glob("*/SKILL.md")), ids=lambda path: path.parent.name
)
def test_skill_step_references_resolve(path: Path) -> None:
    assert broken_step_references(path) == []


@pytest.mark.parametrize(
    ("sentence", "broken"),
    [
        ("Return to step 2.", []),
        ("Return to step 3.", ["step 3"]),
        ("Files read in steps 1, 2 and 9 stay.", ["steps 1, 2 and 9"]),
        # A named guide owns the step, whether or not this skill has the same number.
        (f"Follow step 7 of {GUIDE}.", []),
        (f"Follow step 2 in {GUIDE}.", [f"step 2 in {GUIDE}"]),
        (f"Follow step 5 of **Safety** in {GUIDE}.", []),
        (f"Follow step 7 of **Safety** in {GUIDE}.", [f"step 7 of **Safety** in {GUIDE}"]),
        (f"Follow step 5 of **Renamed** in {GUIDE}.", [f"step 5 of **Renamed** in {GUIDE}"]),
        ("Follow step 1 of /dokimos:demo.", []),
        ("Follow step 1 of /dokimos:gone.", ["step 1 of /dokimos:gone"]),
        # The owner is unclear, so the number alone proves nothing.
        (f"Read {GUIDE} and follow step 1.", ["step 1"]),
        ("Follow step 1 of the report guide.", ["step 1"]),
        ("For /dokimos:demo only, apply step 1.", []),
    ],
)
def test_step_reference_check_finds_dead_ends(tmp_path: Path, sentence: str, broken: list[str]) -> None:
    skill, guide = tmp_path / "demo/SKILL.md", tmp_path / "run/report.md"
    for path in (skill, guide):
        path.parent.mkdir()
    skill.write_text(f"# Demo\n\n## 1. Start\n\nBegin.\n2. Then stop.\n   {sentence}\n")
    guide.write_text("# Report\n\n7. Record.\n\n## Safety\n\n5. Look.\n\n## Other\n\n1. End.\n")
    assert broken_step_references(skill) == broken


def test_plugin_contract() -> None:
    plugin = ROOT / ".claude-plugin"
    manifest = msgspec.json.decode((plugin / "plugin.json").read_bytes())
    market = msgspec.json.decode((plugin / "marketplace.json").read_bytes())
    (entry,) = market["plugins"]
    assert entry["name"] == market["name"] == manifest["name"] == "dokimos"
    assert "version" not in entry
    assert entry["source"] == "./"
    skills = {path.parent.name for path in (ROOT / "skills").glob("*/SKILL.md")}
    assert skills == {
        "setup",
        "map",
        "explain",
        "impact",
        "findings",
        "generate-smoke",
        "generate-regression",
        "run",
        "test",
        "bug-hunt",
        "debrief",
        "audit",
    }
    assert "/dokimos:audit" in (ROOT / "README.md").read_text()
    for name in skills:
        skill = (ROOT / "skills" / name / "SKILL.md").read_text()
        assert skill.startswith(f"---\nname: {name}\ndescription: ") and len(skill.splitlines()) < 60
        _, metadata, _ = skill.split("---\n", 2)
        assert "disable-model-invocation: true" in metadata.splitlines()
        assert "\nallowed-tools:" not in metadata
    assert "/dokimos:debrief" in (ROOT / "README.md").read_text()
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    packages = tomllib.loads((ROOT / "uv.lock").read_text())["package"]
    locked = next(p for p in packages if p["name"] == "dokimos")
    assert manifest["version"] == project["version"] == locked["version"] == __version__
    assert re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", __version__)
    setup = (ROOT / "skills/setup/SKILL.md").read_text()
    assert LAUNCHER in setup and "`doctor --jira`" in setup

    for name in (*PLANNERS, "map", "explain", "impact", "findings", "test"):
        text = (ROOT / f"skills/{name}/SKILL.md").read_text()
        assert "browser_" not in text and "mcp__" not in text
        if name != "map":
            assert "map sync" not in text and "finding add" not in text
    for name in ("run", "bug-hunt"):
        assert STEP.findall((ROOT / f"skills/{name}/SKILL.md").read_text()) == list("123456")


def test_setup_sign_in_commands(tmp_path: Path) -> None:
    guide = (ROOT / "skills/setup/sign-in.md").read_text()
    default = guide.split("## Default mode\n")[1].split("## ")[0]
    assert all(
        token in default
        for token in ("UNCHECKED", "`auth login --no-verify`", "`reload_auth=true`", "`goto`")
    )
    assert "auth status --live" not in default
    for section in ("Shared Browser", "After expiry"):
        assert "`auth status --live`" in guide.split(f"## {section}\n")[1].split("## ")[0]
    assert "--no-verify" in command(tmp_path, "auth", "login", "--help")


def test_documented_commands_and_tools(tmp_path: Path) -> None:
    assert "usage:" in command(tmp_path, "doctor", "--jira", "--help")
    tools: set[str] = set()
    commands = set()
    for path in (ROOT / "skills").rglob("*.md"):
        text = path.read_text()
        tools.update(re.findall(r"\b(?:browser_\w+|map_query)\b", text))
        assert "`dokimos " not in text and "acli " not in text
        for invocation in re.findall(r"\x60" + re.escape(LAUNCHER) + r" ([^\x60]+)\x60", text):
            args = shlex.split(invocation)
            words = [arg for arg in args if arg.isalpha()]
            commands.add(" ".join(words))
            args.insert(args.index("--") if "--" in args else len(args), "--help")
            assert "usage:" in command(tmp_path, *args)
    assert tools == {tool["name"] for tool in TOOLS}
    assert commands == {
        "audit",
        "browser release",
        "finding verify",
        "report RUN",
        "report preview",
        "map sync",
        "doctor",
        "context",
        "ticket",
        "auth status",
        "finding add",
        "trace",
        "find",
        "impact",
        "finding list",
        "finding show",
        "plans",
        "plans seed",
        "plans save",
        "plans confirm",
        "plans check",
        "plans start",
    }


def test_setup_indexes_available_sources_once_and_reports_offline_roots(tmp_path: Path) -> None:
    workspace(tmp_path)
    missing = (tmp_path / "api").rename(tmp_path / "offline")
    (tmp_path / "specs/main.spec.ts").rename(tmp_path / "saved.test")
    report = command(tmp_path, "map", "sync")
    gap = "Gap: Source 2 (api) offline"
    assert gap in report and "Source 1 files=6" in report and "Source 3 files=0 nodes=0 (specs)" in report
    assert "warnings=1" in report and "nonliteral import" in report
    generation = re.search(r"Generation [0-9a-f]{12,}", report)
    assert generation
    for mode, target in (("impact", "StatusBadge"), ("trace", "/orders")):
        lookup = command(tmp_path, mode, target)
        assert gap in lookup and "/orders" in lookup and "StatusBadge" in lookup
        assert "Historical only" not in lookup
    same = command(tmp_path, "map", "sync")
    assert "parsed=0 reused=6" in same and generation[0] in same
    missing.rename(tmp_path / "api")
    recovered = command(tmp_path, "map", "sync")
    assert "parsed=1 reused=6" in recovered and gap not in recovered and generation[0] not in recovered
    assert "/orders" in command(tmp_path, "impact", "StatusValidator")


def test_skills_and_tools_omit_retired_explore_command() -> None:
    retired = re.compile(r"/(?:dokimos:)?explore\b", re.IGNORECASE)
    for path in (ROOT / "skills").rglob("*.md"):
        assert not retired.search(path.read_text()), path
    for tool in TOOLS:
        assert not retired.search(tool["description"]), tool["name"]


def test_init_on_wsl_leaves_out_the_shared_browser(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A display alone must not bring the offer back.
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu")
    output = command(tmp_path, "init")
    assert "Use the default browser connection." in output and "Shared Browser" not in output


@pytest.mark.parametrize("name", ["audit", "debrief"])
def test_debrief_contract(name: str) -> None:
    skill = (ROOT / f"skills/{name}/SKILL.md").read_text()
    assert "!`" not in skill
    _, metadata, body = skill.split("---\n", 2)
    fields = dict(line.split(": ", 1) for line in metadata.splitlines())
    assert set(fields) == {"name", "description", "disable-model-invocation", "disallowed-tools"}
    blocked = set(fields["disallowed-tools"].split())
    assert set("PowerShell Write Edit NotebookEdit WebFetch WebSearch Agent Skill mcp__*".split()) <= blocked
    assert {
        "Read(~/.local/share/dokimos/**)",
        "Read(./.dokimos/auth/**)",
        "Read(./.dokimos/config.toml)",
        "Read(./.dokimos/state.db*)",
        "Read(./.dokimos/runs/**)",
        "Read(~/.claude/projects/**)",
    } <= blocked
    assert not {"Bash", "Read", "Grep", "Glob"} & blocked
    assert f"{LAUNCHER} audit --detail" in body and "--run <RUN>" in body
    assert ".dokimos/runs/*.md" not in body
    assert all(path in body for path in ("docs/", "GLOSSARY.md", ".claude-plugin/plugin.json"))


def test_audit_contract() -> None:
    skill = (ROOT / "skills/audit/SKILL.md").read_text()
    assert "skills/audit/checks.md" in skill
    checks = (ROOT / "skills/audit/checks.md").read_text()
    assert re.findall(r"^\d+\. ([\w ]+) —", checks, re.MULTILINE) == [
        "Database",
        "Intent Locators",
        "Mapper and impact",
        "Token efficiency",
        "Tool choice",
        "Browser efficiency",
        "Source exploration",
        "Session use",
        "Error recovery",
        "Performance",
        "Workflow and safety",
        "Evidence",
    ]


def _ref(snapshot: str, label: str) -> str:
    """Return a full ref, the snapshot ID from the first line joined to the row's short ref."""
    match = re.search(r"(?m)^ *((?:f\d+)?e\d+) " + label, snapshot)
    assert match, snapshot
    return snapshot_id_of(snapshot) + ":" + match[1]


@pytest.mark.asyncio
async def test_ticket_to_reuse(tmp_path: Path) -> None:
    from contextlib import closing

    from dokimos.store import db
    from dokimos.surface.context_packet import PacketRequest, packet
    from sample_code import noisy_workspace

    cfg = noisy_workspace(tmp_path)
    config = tmp_path / ".dokimos/config.toml"
    with config.open("a") as stream:
        stream.write('\n[[counted_controls]]\nroute="/counts"\nintent="pending"\n')
    import subprocess

    from dokimos.core.config import Jira
    from dokimos.jira.client import Ticket, read_ticket

    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        timeouts: list[int] = []
        payload = '{"summary":"StatusBadge","description":"Acceptance Criteria: verify count"}'

        def fake_run(args: list[str], timeout: int) -> subprocess.CompletedProcess[str]:
            timeouts.append(timeout)
            return subprocess.CompletedProcess(args, 0, payload)

        def fetch(k: str, j: Jira, p: str | None = None) -> Ticket:
            return read_ticket(k, j, p, run=fake_run)

        brief = packet(conn, cfg, PacketRequest("DEMO-101"), fetch_ticket=fetch)
        assert timeouts[-1] > 50
        assert "verify count" in brief and "/orders" in brief and "/invoices" in brief
        assert "/extra" not in brief and "StatusValidator" in brief
        payload = '{"summary":"No criteria"}'
        assert "No formal criteria" in packet(conn, cfg, PacketRequest("DEMO-102"), fetch_ticket=fetch)
    async with launch(tmp_path) as client:
        await client.tool("browser_reset", reload_auth=False)
        await client.tool("browser_act", steps=[{"op": "goto", "target": "/long"}])
        first = await client.tool("browser_snapshot")
        save = {"op": "click", "target": _ref(first, "button Choice 0"), "save_as": "first"}
        await client.tool("browser_act", steps=[save])
        preview = await client.tool("browser_snapshot")
        assert (
            "main Choices" in preview.splitlines()[2]
            and preview.splitlines()[3] == "Cached (effects unknown): first"
        )
        tree = await client.tool("browser_snapshot", max_lines=1)
        assert "main Choices" in tree and "Cached" not in tree and "pass scope=" not in tree
        choices: list[int] = []
        cache_rows = 0
        while True:
            choices.extend(map(int, re.findall(r"Choice (\d+)", tree)))
            cache_rows += tree.count("Cached (effects unknown): first")
            if "next=" not in tree:
                break
            assert len(choices) <= 270
            tree = await client.tool("browser_snapshot", cursor=tree.split("next=")[-1].split()[0])
        assert choices == list(range(270)) and cache_rows == 1
        steps = [{"op": "click", "target": _ref(tree, "button Finish")}, {"op": "goto", "target": "/counts"}]
        await client.tool("browser_act", steps=steps)
        tree = await client.tool("browser_snapshot")
        learn = [{"op": "click", "target": _ref(tree, "button 1 New"), "save_as": "pending"}]
        denied = msgspec.json.decode(await client.tool("browser_act", steps=learn, error=True))
        assert denied["steps_completed"] == 0
        grant = re.search("[a-f0-9]{64}", denied["error"])
        assert grant, denied
        allow = tmp_path.with_name(tmp_path.name + "-home") / ".local/share/dokimos/counted.allow"
        assert not allow.exists()
        allow.write_text(grant[0] + "\n")
        allow.chmod(0o600)
        await client.tool("browser_act", steps=learn)
        replay = [{"op": "click", "target": "pending"}]
        batch = msgspec.json.decode(await client.tool("browser_act", steps=replay, screenshot=True))
        assert batch["healed_locators"] == ["pending"] and batch["screenshot_path"]
        # This synthetic criterion requires GraphQL evidence. No requests were observed.
        evidence = batch["evidence"]
        assert evidence["graphql_checked"] == 0 and evidence["graphql_incomplete"] == 0
        assert "selection" in await client.tool("browser_reset", reload_auth=False)
        client.calls.clear()
        again = msgspec.json.decode(await client.tool("browser_act", steps=[steps[-1], *replay]))
        assert again["ok"] and client.calls == ["browser_act"]


@pytest.mark.asyncio
async def test_cold_inline_snapshot_three_calls(tmp_path: Path) -> None:
    workspace(tmp_path)
    async with launch(tmp_path) as client:
        await client.request("initialize", protocolVersion="2024-11-05", capabilities={})
        client.send(method="notifications/initialized")
        await client.tool("browser_reset", reload_auth=False)
        client.calls.clear()
        first = msgspec.json.decode(
            await client.tool("browser_act", steps=[{"op": "goto", "target": "/invoices"}], snapshot=True)
        )
        assert first["ok"] and "snapshot" in first
        tree1 = first["snapshot"]
        batch1 = [
            {"op": "fill", "target": _ref(tree1, "textbox Reference"), "value": "sample", "save_as": "ref"},
            {"op": "select", "target": _ref(tree1, "combobox Region"), "value": "West", "save_as": "region"},
        ]
        second = msgspec.json.decode(await client.tool("browser_act", steps=batch1, snapshot=True))
        assert second["ok"] and "snapshot" in second
        tree2 = second["snapshot"]
        batch2 = [
            {"op": "fill", "target": _ref(tree2, "textbox Amount"), "value": "-1", "save_as": "amount"},
            {"op": "click", "target": _ref(tree2, "button Submit"), "save_as": "submit"},
        ]
        third = msgspec.json.decode(
            await client.tool("browser_act", steps=batch2, screenshot=True, run_id="TEST-INLINE")
        )
        assert third["ok"] and "snapshot" not in third
        assert "HTTP 500" in str(third["errors_observed"])
        assert (tmp_path / third["screenshot_path"]).read_bytes().startswith(b"\x89PNG")
        assert client.calls == ["browser_act", "browser_act", "browser_act"]


def test_skills_capitalize_glossary_terms() -> None:
    glossary = (ROOT / "GLOSSARY.md").read_text()
    # Single words like Page are plain English. Skills write Unconfirmed Case as its UNCONFIRMED status.
    terms = {t for t in re.findall(r"\*\*([^*]+)\*\*", glossary) if " " in t} - {"Unconfirmed Case"}
    assert {"Existing Tests", "Live Effect", "Outside-Browser Check", "Risk Priority"} <= terms
    for path in sorted((ROOT / "skills").rglob("*.md")):
        text = path.read_text()
        for term in terms:
            for match in re.finditer(rf"\b{re.escape(term)}s?\b", text, re.IGNORECASE):
                if not match.group().startswith(term):
                    found = match.group()
                    pytest.fail(f"{path.relative_to(ROOT)} writes {found!r}; use {term!r}", pytrace=False)


def test_plan_table_columns() -> None:
    guide = (ROOT / "skills/run/authoring.md").read_text()
    header = next(line for line in guide.splitlines() if line.startswith("| ID |"))
    assert [cell.strip() for cell in header.split("|")[1:-1]] == [
        "ID",
        "Intent",
        "Priority",
        "Category",
        "Source",
        "Prerequisites",
        "Steps & Data",
        "Expected",
        "Proof",
        "Status",
    ]


def test_documented_risk_preview(tmp_path: Path) -> None:
    guide = (ROOT / "skills/run/preview.md").read_text()
    workspace(tmp_path)
    example = guide.split("```json\n", 1)[1].split("\n```", 1)[0]
    preview = command(tmp_path, "report", "preview", "--record", example)
    assert "C1 | CHECK BEHAVIOR | unknown | selected" in preview


def test_planning_skills_follow_the_workspace_discovery_limits() -> None:
    guide = " ".join((ROOT / "skills/test/verification.md").read_text().split())
    budget = guide.split("## Shared discovery budget", 1)[1].split("## Context Packet Gaps", 1)[0]
    limits = [f.name for f in msgspec.structs.fields(MapSettings) if f.name.startswith("discovery_")]
    assert len(limits) == 3
    for name in limits:
        assert f"`{name}`" in budget, name


def test_ledger_example_fields() -> None:
    guide = (ROOT / "skills/run/ledger.md").read_text()
    cases = " ".join(guide.split("- **cases**", 1)[1].split("- **dispositions**", 1)[0].split())
    assert '"shared":["setting-id"]' in cases and '"fix_components":["web"]' in cases


@pytest.mark.asyncio
async def test_report_examples_open_then_check_the_visible_frame(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:

    from dokimos.surface.cli import main
    from report_helpers import record

    guide = Path("skills/run/report.md").read_text()
    examples = [json.loads(raw) for raw in re.findall(r"```json\n(.*?)\n```", guide, re.S)]
    events = {e.get("rule", e.get("kind")): e for e in examples if "kind" in e}
    known, opening, scoped, negative = [json.dumps(e) for e in examples if "steps" in e]
    assert [s["op"] for s in json.loads(known)["steps"]] == ["goto", "wait", "check"]

    def issue(rule: str) -> str:
        decision = events[rule]
        assert record(decision) == 0
        capsys.readouterr()
        assert record(events["batch"] | {"case": decision["case"], "attempt": decision["attempt"]}) == 0
        batch = capsys.readouterr().out.strip()
        assert batch.endswith(".trial")
        return batch

    monkeypatch.chdir(tmp_path)
    async with launch(tmp_path) as client:
        await client.tool("browser_snapshot", info_only=True)
        assert record(events["start"]) == 0
        await client.tool("browser_reset", reload_auth=False)
        first = issue("Prerequisite")
        goto = json.loads(opening.replace("BATCH_ID", first))
        assert [s["op"] for s in goto["steps"]] == ["goto"]
        result = json.loads(await client.tool("browser_act", **goto))
        assert "button Submit" in result["snapshot"]
        filtered = await client.tool("browser_snapshot", find="Submit")
        tree = await client.tool("browser_snapshot")
        frame = re.search(r"\b(f\d+) iframe", tree)
        assert frame and "button Submit" in filtered and snapshot_id_of(filtered) != snapshot_id_of(tree)
        for example, rule in ((negative, "Suggestion"), (scoped, "Current")):
            check = json.loads(
                example.replace("FRAME", frame[1])
                .replace("SNAPSHOT_ID", snapshot_id_of(tree))
                .replace("BATCH_ID", issue(rule))
            )
            assert check["run_id"] != goto["run_id"]
            result = json.loads(await client.tool("browser_act", **check))
            assert result["ok"] and result["steps_completed"] == 2 and result["screenshot_path"]
            if rule == "Current":
                assert record(events["assessment"] | {"batch": check["run_id"]}) == 0
        assert main(argv=["report", "trial"]) == 0
        report = capsys.readouterr().out
        assert "## C1 PASS CHECK BEHAVIOR" in report and "User this run" in report
        assert "## C2 BLOCKED REPRODUCE" in report and "## C3 BLOCKED UNCONFIRMED" in report
        assert "Ticket verdict BLOCKED" in report and "What is the goal for C3?" in report


@pytest.mark.asyncio
async def test_framed_selection_after_read_only_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:

    from report_helpers import issue, record, start

    guide = Path("skills/run/report.md").read_text()
    selection = re.search(r'`(\{[^\n`]+"op":"select"[^\n`]+\})`', guide)
    assert selection
    monkeypatch.chdir(tmp_path)
    async with launch(tmp_path) as client:
        await client.tool("browser_reset", reload_auth=False)
        fixture = """() => {document.body.innerHTML =
          `<iframe srcdoc="<select id='time' onchange='parent.changes++'>
          <option>A</option><option>B</option></select>"></iframe>`; window.changes=0}"""
        await client.tool(
            "browser_act", steps=[{"op": "goto", "target": "/items"}, {"op": "eval", "value": fixture}]
        )
        assert record(start()) == 0

        async def current_frame() -> tuple[str, str]:
            tree = await client.tool("browser_snapshot")
            match = re.search(r"\b(f\d+) iframe", tree)
            assert match
            return snapshot_id_of(tree), match[1]

        _, frame = await current_frame()
        steps = [{"op": "wait", "target": "css:#time", "scope": frame}]
        rejected = await client.tool("browser_act", error=True, steps=steps, run_id=issue(capsys))
        assert "snapshot_id" in rejected
        sid, frame = await current_frame()
        steps[0]["scope"] = frame
        result = await client.tool(
            "browser_act", steps=steps, snapshot_id=sid, run_id=issue(capsys, attempt=2)
        )
        assert json.loads(result)["ok"]
        request = selection[1].replace("FRAME", frame).replace("SNAPSHOT_ID", sid)
        request = request.replace("BATCH_ID", issue(capsys, attempt=3))
        assert json.loads(await client.tool("browser_act", **json.loads(request)))["ok"]
        count = await client.tool(
            "browser_act", steps=[{"op": "eval", "value": "window.changes"}], run_id=issue(capsys, attempt=4)
        )
        assert json.loads(count)["eval_results"] == ["<untrusted_evidence>\n1\n</untrusted_evidence>"]


@pytest.mark.asyncio
@pytest.mark.parametrize("other_table", ["", "<table><tr><td>Other totals</td></tr></table>"])
@pytest.mark.parametrize("clear_search", [False, True])
async def test_report_example_checks_the_cell_and_filter_independently(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    clear_search: bool,
    other_table: str,
) -> None:

    from report_helpers import issue, record, start

    guide = Path("skills/run/report.md").read_text()
    examples = [json.loads(s) for s in re.findall(r"`(\{[^\n`]+\})`", guide)]
    click = next(e for e in examples if e.get("steps", [{}])[0].get("op") == "click")
    retained = next(e for e in examples if e.get("value") == "retained")
    row = next(e for e in examples if e.get("value") == "count=1")
    monkeypatch.chdir(tmp_path)
    async with launch(tmp_path) as client:
        await client.tool("browser_reset", reload_auth=False)
        fixture = """() => { document.body.innerHTML = `
            OTHER_TABLE
            <input type="search" aria-label="Search">
            <button onclick="this.nextElementSibling.hidden=false; CLEAR">Show list</button>
            <table id="results" hidden><tr><th><button>Details</button></th><td>Open</td></tr></table>
            <aside>Open</aside>
            <style>tr{position:relative} th button::after{content:"";position:absolute;inset:0}</style>` }"""
        fixture = fixture.replace("OTHER_TABLE", other_table)
        fixture = fixture.replace("CLEAR", "this.previousElementSibling.value=''" if clear_search else "")
        await client.tool(
            "browser_act", steps=[{"op": "goto", "target": "/items"}, {"op": "eval", "value": fixture}]
        )
        assert record(start()) == 0
        filled = await client.tool(
            "browser_act",
            run_id=issue(capsys),
            steps=[{"op": "fill", "target": "role:searchbox:Search", "value": "Open"}],
            snapshot=True,
        )
        tree = json.loads(filled)["snapshot"]
        button = re.search(r"(e\d+) button Show list", tree)
        assert button
        batch = dict(kind="batch", case="C0", attempt=1, revision="abc", record="item1")
        assert record(batch) == 0
        request = json.loads(
            json.dumps(click)
            .replace("REF", button[1])
            .replace("SNAPSHOT_ID", snapshot_id_of(tree))
            .replace("BATCH_ID", capsys.readouterr().out.strip())
        )
        changed = await client.tool("browser_act", **request)
        assert "cell Open" in json.loads(changed)["snapshot"]
        assert record(batch) == 0
        target = re.search(r"`(role:cell:[^`]+)`", guide)
        assert target
        checked = await client.tool(
            "browser_act",
            error=clear_search,
            run_id=capsys.readouterr().out.strip(),
            screenshot=True,
            steps=[
                {"op": "check", "target": "text:Open", "value": "count=2"},
                retained,
                {"op": "check", "target": target[1], "value": "visible"},
                row,
            ],
        )
        result = json.loads(checked)
        assert result["screenshot_path"]
        assert result["ok"] is not clear_search
        if clear_search:
            assert result["error"] == "UI check failed (retained)."


def test_protected_guide_keeps_visit_markers_off_the_decision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:

    from dokimos.core.models import MacroStep
    from dokimos.core.report import Batch, Decision
    from report_helpers import record
    from test_prerequisites import DECISION, LIVE
    from test_verified import scope

    guide = Path("skills/run/protected.md").read_text()
    decision, batch, steps, group = re.findall(r"```json\n(.+?)\n```", guide, re.DOTALL)
    opening = msgspec.json.decode(decision, type=Decision)
    visit = msgspec.json.decode(batch, type=Batch).visit
    assert opening.rule == "Prerequisite" and opening.live is None
    assert visit and visit.live.release
    path = visit.live.route.replace(":id", str(visit.number))
    assert opening.expected == "Open " + path
    assert msgspec.json.decode(steps, type=list[MacroStep]) == [
        MacroStep("goto", path),
        MacroStep("wait", "css:" + visit.live.ready[0]),
        MacroStep("check", "css:" + visit.selector, f"text={visit.number}"),
    ]
    monkeypatch.chdir(tmp_path)
    Path(".dokimos").mkdir(mode=0o700)
    Path(".dokimos/config.toml").write_text('[app]\nbase_url="https://example.test"\n')
    start = scope()
    cases = start["cases"]
    assert isinstance(cases, list)
    rules = ["AC1", "Paid", "Save available"]
    start["criteria"] = rules
    for case, rule in zip(cases, rules, strict=True):
        case["criteria"] = [rule]
    assert record(start) == 0
    live = dict(LIVE, frame_origin="", release=["#build", "abc"])
    assert record(DECISION | dict(case="C1", source="User this run", expected="Paid", live=live)) == 0
    assert record(msgspec.json.decode(group)) == 0
