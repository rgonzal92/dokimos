from pathlib import Path

import pytest

from qa import score


def test_wrong_explanation() -> None:
    result = score(
        {"page": ["/map"], "path": ["/map FleetMap DeviceDetails"]},
        {"page": ["/map"], "path": ["/map Status DeviceDetails"]},
    )
    assert result["page"]["recall"] == [1, 1]
    assert result["path"]["precision"] == [0, 1]


def test_unmeasured_is_unknown() -> None:
    from benchmark_knowledge import distribution

    assert distribution([]) == {"n": 0, "p50": None, "p95": None, "p99": None}


def test_review_errors() -> None:
    from qa_score import review

    bad = {"id": "wrong-frame", "reported": "PASS", "finding": "bogus", "navigation": True}
    data = review({"wrong-frame": "BLOCKED", "seeded": "FAIL"}, [bad, bad])
    assert data["incorrect"]["PASS"] == [2, 2]
    assert data["duplicates"] == 1
    assert data["missed"] == ["seeded"]
    assert data["unsupported"] == ["bogus"]


def test_missing_accounting_stops_trials() -> None:
    from qa_live import remaining

    for result in ({}, {"total_cost_usd": 11}, {"total_cost_usd": 1, "is_error": True}):
        with pytest.raises(ValueError, match="stop"):
            remaining(10, result)
        with pytest.raises(ValueError, match="stop"):
            remaining("unlimited", result)


def test_live_trial_requires_an_explicit_budget(tmp_path: Path) -> None:
    import subprocess
    import sys

    for budget in ([], ["--budget", "inf"], ["--budget", "0"], ["--budget", "nan"]):
        proc = subprocess.run(  # noqa: S603 - invalid CLI inputs only
            [sys.executable, "tests/qa.py", "live", str(tmp_path), *budget],
            capture_output=True,
            timeout=10,
        )
        assert proc.returncode == 2 and b"unlimited" in proc.stderr


def test_repeat_score(tmp_path: Path) -> None:
    import json

    from qa import rescore

    frozen = {"key.json": json.dumps({"cases": {"devices": "PASS"}})}
    (tmp_path / "frozen.json").write_text(json.dumps(frozen))
    (tmp_path / "manifest.json").write_text('{"mode":"browser"}')
    (tmp_path / "observations.json").write_text('[{"ticket":"devices","complete":false,"actions":[]}]')
    first = rescore(tmp_path)
    assert first == rescore(tmp_path)
    assert first["scripted"][0]["complete"] is False
    assert first["reviews"] is None


def test_seeded_verdict_controls() -> None:
    from qa_score import review

    proof = dict(
        verified_pixels=True,
        checkpoint=True,
        passive_checked=True,
        prerequisites=True,
        complete=True,
        same_run=True,
        interventions=0,
    )
    blocked = ["wrong-frame", "stale", "unexpected", "cropped", "interrupted", "signed-out"]
    cases = {**dict.fromkeys(blocked, "BLOCKED"), "healthy": "PASS", "seeded": "FAIL"}
    rows = [dict(id=k, reported="PASS", navigation=True) for k in blocked]
    rows.extend(
        [
            dict(id="healthy", reported="FAIL", **proof),
            dict(id="seeded", reported="FAIL", finding="seeded", **proof),
        ]
    )
    report = review(cases, rows)
    assert report["incorrect"]["PASS"] == [6, 6]
    assert report["incorrect"]["FAIL"] == [1, 2]
    assert report["confirmed"] == ["seeded"]
    assert report["autonomous"] == [1, 8]


def test_partial_git_hides_second_page() -> None:
    from qa import synthetic

    sample = synthetic()
    assert sample["partial"]["score"]["pages"]["missing"] == ["/other"]
    assert sample["absent"]["score"]["pages"]["recall"] == [2, 2]


def test_snapshot_bytes_from_host() -> None:
    from qa_live import calls

    events: list[dict[str, object]] = [
        {"message": {"content": [{"type": "tool_use", "name": "mcp__dokimos__browser_snapshot", "id": "x"}]}},
        {"message": {"content": [{"type": "tool_result", "tool_use_id": "x", "content": [{"text": "é"}]}]}},
    ]
    assert calls(events) == {"browser_calls": 1, "snapshots": 1, "snapshot_bytes": 2}


def test_incomplete_review_cannot_earn_coverage() -> None:
    from qa_score import review

    bad = dict(
        id="seeded",
        reported="FAIL",
        finding="other",
        verified_pixels=True,
        checkpoint=True,
        passive_checked=True,
        prerequisites=True,
        complete=True,
        same_run=True,
        interventions=0,
    )
    report = review({"seeded": "FAIL", "D1": "PASS"}, [bad, dict(id="D1", reported="PASS")])
    assert report["autonomous"] == [0, 2]
    assert report["coverage"] == [1, 2]


def test_partial_run_has_no_total_cost(tmp_path: Path) -> None:
    import json

    from qa import rescore

    (tmp_path / "frozen.json").write_text(json.dumps({"key.json": "{}"}))
    (tmp_path / "manifest.json").write_text('{"mode":"live"}')
    for run, cost in (("0-1", 0.25), ("0-2", None)):
        (tmp_path / run).mkdir()
        (tmp_path / run / "usage.json").write_text(json.dumps({"cost": cost}))
    result = rescore(tmp_path)
    assert result["known_usd"] == 0.25 and result["estimated_usd"] is None


def test_trial_restricts_plan_metadata_and_report_commands(tmp_path: Path) -> None:
    import json
    import re
    import subprocess
    import sys

    from qa_live import FENCE

    plan = ".dokimos/plans/selected.md"
    root, plans, example = re.findall(r"`(stat [^`]+)`", Path("skills/run/SKILL.md").read_text())
    assert [root, plans, example] == [
        "stat -c '%F' '.dokimos'",
        "stat -c '%F' '.dokimos/plans'",
        "stat -c '%F' '.dokimos/plans/example.md'",
    ]
    check = example.replace(".dokimos/plans/example.md", plan)
    report = f"/plugin /data {tmp_path} report qa-1"
    record = report + """ --record '{"kind":"decision","note":"a > b"}'"""
    for cmd, code in [
        (report, 0),
        (record, 0),
        (record + " && cat x", 2),
        (record.replace("a > b", "'$(id)'"), 2),
        (record.replace("qa-1", "../foreign"), 2),
        (record.replace("/data", "/other"), 2),
        (root, 0),
        (plans, 0),
        (check, 0),
        ("ls -la .dokimos", 2),
        ("stat .dokimos", 2),
        ("stat -c '%F' .dokimos/", 2),
        (f"{root} && {plans}", 2),
        (f"{check} && ls -la .dokimos/plans/ | head", 2),
        (f"stat -c '%F %n' {tmp_path}/{plan}", 0),
        (f"ls -l {plan}", 0),
        (f"stat -c '%F' {plan} && ls -la .dokimos/plans/ .dokimos/runs/ 2>&1", 0),
        ("stat -c '%F' /etc/passwd", 2),
        ("stat 'bad", 2),
        (f"stat {plan} && cat x", 2),
    ]:
        proc = subprocess.run(  # noqa: S603 - offline trial hook
            [sys.executable, "-IS", "-c", FENCE, "/plugin", str(tmp_path), "/data"],
            input=json.dumps({"tool_input": {"command": cmd}}),
            text=True,
            timeout=5,
        )
        assert proc.returncode == code, cmd


def test_selected_plan_declares_intent_and_scores_both_cases(tmp_path: Path) -> None:
    import json

    from qa import review_runs
    from qa_live import PLAN, WORKLOAD

    plan = PLAN.format(created="fixture", build="test", revision="sample")
    (tmp_path / "trial.json").write_text(json.dumps({"plan": plan}))
    result = review_runs(tmp_path, {}, {"sessions": {"rerun": {"task": WORKLOAD[2]}}}, {"rerun": []})
    assert result["rerun"]["counts"]["PASS"] == [2, 0]


def test_conflicting_findings_block_completion() -> None:
    from qa_score import review

    defect = dict(
        id="seeded",
        reported="FAIL",
        finding="seeded",
        verified_pixels=True,
        checkpoint=True,
        passive_checked=True,
        prerequisites=True,
        complete=True,
        same_run=True,
        interventions=0,
    )
    result = review({"seeded": "FAIL"}, [defect, {**defect, "finding": "bogus"}])
    assert result["autonomous"] == [0, 1]
    assert result["unsupported"] == ["bogus"]


@pytest.mark.parametrize("limit", ["10", "unlimited"])
@pytest.mark.parametrize(
    "task", ["test FLEET-104", "bug-hunt /devices", "run .dokimos/plans/selected.md D1 D2"]
)
def test_trial_accounts_for_actual_usage(tmp_path: Path, limit: str, task: str) -> None:
    import json
    import subprocess
    from typing import Any

    from qa import budget
    from qa_live import TOKENS, fixture_revision, remaining, session

    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text("<head>seeded</head>")
    revision = fixture_revision(site)

    def host(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        assert args[args.index("-p") + 1] == "/dokimos:" + task
        deployment = args[args.index("--append-system-prompt") + 1]
        assert "fixture only" in deployment and revision in deployment
        assert "http://127.0.0.1:5173" in deployment and "--restricted" in args
        if limit == "unlimited":
            assert "--max-budget-usd" not in args
        else:
            assert args[args.index("--max-budget-usd") + 1] == "10.0"
        result = dict(
            type="result",
            total_cost_usd=0.75,
            is_error=False,
            num_turns=3,
            result="é",
            usage=dict.fromkeys(TOKENS, 12),
        )
        kwargs["stdout"].write(json.dumps(result).encode())
        return subprocess.CompletedProcess(args, 0)

    out = tmp_path / "out"
    out.mkdir(mode=0o700)
    times = iter([5.0, 7.0])
    result = session(
        tmp_path,
        tmp_path / "plugin",
        {"PATH": ""},
        task,
        budget(limit),
        out,
        tmp_path,
        site=site,
        revision=revision,
        run=host,
        clock=lambda: next(times),
    )
    assert remaining(budget(limit), result) == ("unlimited" if limit == "unlimited" else 9.25)
    usage = json.loads((out / "usage.json").read_text())
    assert usage["revision"] == revision and usage["task"] == task
    assert usage["limit"] == budget(limit) and usage["cost"] == 0.75
    assert usage["seconds"] == 2 and usage["response_bytes"] == 2


@pytest.mark.parametrize("change", ["file-link", "directory-link", "oversized", "too-many"])
def test_fixture_rejects_unsafe_or_unbounded_changes(tmp_path: Path, change: str) -> None:
    from qa_live import fixture_revision

    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text("<head>seeded</head>")
    revision = fixture_revision(site)
    dependencies = tmp_path / "dependencies"
    dependencies.mkdir()
    (dependencies / "private.js").write_text("skipped")
    (site / "node_modules").symlink_to(dependencies)
    assert fixture_revision(site) == revision
    changed = site / "added"
    if change == "file-link":
        changed.symlink_to(dependencies / "private.js")
    elif change == "directory-link":
        changed.symlink_to(dependencies)
    elif change == "oversized":
        changed.write_bytes(bytes(1_048_577))
    else:
        for i in range(4096):
            (site / str(i)).touch()
    with pytest.raises(ValueError, match="unsafe or oversized fixture"):
        fixture_revision(site)


def test_trial_stops_on_fixture_change(tmp_path: Path) -> None:
    import subprocess
    from typing import Any

    from qa_live import fixture_revision, session

    site = tmp_path / "site"
    site.mkdir()
    index = site / "index.html"
    index.write_text("<head>")
    original = fixture_revision(site)
    index.write_text("<head>seeded")
    revision = fixture_revision(site)
    assert original != revision

    def host(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        (site / "app.js").write_text("changed")
        kwargs["stdout"].write(b'{"type":"result","total_cost_usd":1}')
        return subprocess.CompletedProcess(args, 0)

    with pytest.raises(ValueError, match="fixture revision changed"):
        session(
            tmp_path,
            tmp_path / "plugin",
            {"PATH": ""},
            "test FLEET-104",
            10,
            tmp_path,
            tmp_path,
            site=site,
            revision=revision,
            run=host,
        )


@pytest.mark.asyncio
async def test_report_examples_open_then_check_the_visible_frame(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import json
    import re

    from dokimos.surface.cli import main
    from mcp_client import launch
    from synthetic_app import snapshot_id_of
    from test_report import record

    guide = Path("skills/run/report.md").read_text()
    examples = [json.loads(raw) for raw in re.findall(r"```json\n(.*?)\n```", guide, re.S)]
    events = {e.get("rule", e.get("kind")): e for e in examples if "kind" in e}
    opening, scoped, negative = [json.dumps(e) for e in examples if "steps" in e]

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
async def test_report_example_checks_the_cell_when_details_repeat_its_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import json
    import re

    from mcp_client import launch
    from test_report import issue, record, start

    guide = Path("skills/run/report.md").read_text()
    monkeypatch.chdir(tmp_path)
    async with launch(tmp_path) as client:
        await client.tool("browser_reset", reload_auth=False)
        fixture = """() => { document.body.innerHTML = `
            <button onclick="this.nextElementSibling.hidden=false">Show list</button>
            <table hidden><tr><td>Open</td></tr></table><aside>Open</aside>` }"""
        await client.tool(
            "browser_act", steps=[{"op": "goto", "target": "/items"}, {"op": "eval", "value": fixture}]
        )
        assert record(start()) == 0
        changed = await client.tool(
            "browser_act",
            run_id=issue(capsys),
            steps=[{"op": "click", "target": "role:button:Show list"}],
            snapshot=True,
        )
        assert "cell Open" in json.loads(changed)["snapshot"]
        assert record(dict(kind="batch", case="C0", attempt=1, revision="abc", record="item1")) == 0
        target = re.search(r"`(role:cell:[^`]+)`", guide)
        assert target
        checked = await client.tool(
            "browser_act",
            run_id=capsys.readouterr().out.strip(),
            screenshot=True,
            steps=[
                {"op": "check", "target": "text:Open", "value": "count=2"},
                {"op": "check", "target": target[1], "value": "visible"},
            ],
        )
        assert json.loads(checked)["screenshot_path"]
