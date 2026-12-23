from pathlib import Path

import msgspec
import pytest

from qa import score


def journal_line(run: str, event: object) -> bytes:
    return msgspec.json.encode((run, event)) + b"\n"


def checked(batch: object, at: int, op: str, duration: int, screenshot: str) -> list[object]:
    """Return the saved entries of one finished browser batch."""
    began = dict(kind="began", binding=batch, at=at, ops=[op])
    seen = dict(kind="observation", began=began, duration_ms=duration, completed=1, route="/devices")
    return [batch, began, seen | dict(counts={}, screenshot=screenshot, error=None)]


def test_wrong_explanation() -> None:
    result = score(
        {"page": ["/map"], "path": ["/map FleetMap DeviceDetails"]},
        {"page": ["/map"], "path": ["/map Status DeviceDetails"]},
    )
    assert result["page"]["recall"] == [1, 1]
    assert result["path"]["precision"] == [0, 1]


def test_preview_and_trace_need_their_own_complete_proof() -> None:
    from qa import source

    sender = "readThreshold (a:1) → message (a:2) → parent (b:1) or initial"
    reader = " → Admin.threshold (b:3) → displays threshold (c:4)"
    proof = sender + reader
    key = dict(
        queries={},
        impact={"readThreshold": "admin"},
        components={"admin": "Admin"},
        via={},
        shared={},
        tickets={},
        threshold_paths={"sender": sender, "readers": {"admin": reader}},
    )
    raw = {
        "Indexed routes": ["/admin"],
        "Pages traced to source": ["/admin"],
        "GraphQL operations": [],
        "Page to query": [],
        "controls": [],
        "readThreshold": ["/admin"],
        "find readThreshold": [],
        "trace /admin": [proof],
    }

    def check(path: str) -> dict[str, dict[str, list[int]]]:
        return source(key, {**raw, "impact readThreshold": [f"/admin (changes 1) {path}"]})

    assert check(proof)["path"]["recall"] == [1, 1]
    for wrong in (
        sender,
        "initial" + reader,
        proof.replace("a:2", "a:3"),
        "shared " + proof,
        "shell → readThreshold → Admin",
        proof.replace("Admin", "Other"),
    ):
        result = check(wrong)
        assert result["path"]["recall"] == [0, 1]
        assert result["threshold_trace"]["recall"] == [1, 1]
    raw["trace /admin"] = [sender]
    assert check(proof)["threshold_trace"]["recall"] == [0, 1]


def test_equal_totals_do_not_hide_a_lost_link() -> None:
    from qa import changes

    current = score({"impact": ["a", "b", "c"]}, {"impact": ["a", "c", "lead"]})
    assert changes({"impact": ["c"]}, current) == {"impact": {"lost": ["b"], "recovered": ["c"]}}
    assert changes({"impact": ["b"]}, current) == {}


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
    rows: list[dict[str, object]] = [dict(id=k, reported="PASS", navigation=True) for k in blocked]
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


def test_partial_git_recovers_second_page_without_promoting_shared_or_misleading_hits() -> None:
    from qa import synthetic

    sample = synthetic()
    for name in ("partial", "absent", "alias", "clipped"):
        assert sample[name]["score"]["pages"]["recall"] == [2, 2]
    assert sample["partial"]["score"]["pages"]["extra"] == ["/invoices"]
    assert "/invoices Git lead · shared Invoices" in sample["partial"]["packet"]
    assert sample["misleading"]["score"]["pages"]["recall"] == [0, 2]
    assert "/other [tentative:" in sample["misleading"]["packet"]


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


@pytest.mark.parametrize("selected_only", [False, True])
@pytest.mark.parametrize("group", ["original", "explicit"])
def test_interrupted_trials_keep_all_targets(tmp_path: Path, selected_only: bool, group: str) -> None:
    import json

    from qa import rescore
    from qa_live import freeze_trial

    key = {"cases": {"devices": "PASS"}, "tickets": {"104": ["corridors"]}}
    frozen = {"key.json": json.dumps(key), "FLEET-104.md": "1. table\n2. time\n3. trackers\n4. map"}
    (tmp_path / "frozen.json").write_text(json.dumps(frozen))
    trial = freeze_trial(
        tmp_path,
        {"mode": "live"},
        revision="sample",
        budget="unlimited",
        claude="sample",
        selected_only=selected_only,
        with_rules=group == "explicit",
    )
    if group == "explicit":
        assert list(trial["instructions"]) == list(trial["workload"])
    else:
        assert not trial["instructions"]
    result = rescore(tmp_path)
    assert result["group"] == group
    assert result["autonomous"] == [0, 4 if selected_only else 14]
    assert result["reviews"]["2-2"]["autonomous"] == [0, 2]
    assert not result["sessions"]
    (tmp_path / "reviews.json").write_text(json.dumps({"2-1": [{"id": "D1", "reported": "BLOCKED"}]}))
    reviewed = rescore(tmp_path)
    assert reviewed["autonomous"] == result["autonomous"]
    assert reviewed["reviews"]["2-1"]["counts"]["BLOCKED"] == [0, 1]


def test_trial_rejects_changed_inputs(tmp_path: Path) -> None:
    import json

    from qa import rescore
    from qa_live import freeze_trial

    (tmp_path / "frozen.json").write_text(json.dumps({"key.json": "{}", "FLEET-104.md": "untrusted"}))
    trial = freeze_trial(
        tmp_path,
        {"mode": "live"},
        revision="sample",
        budget=10,
        claude="sample",
        selected_only=True,
        with_rules=True,
    )
    path = tmp_path / "trial.json"
    assert list(trial["instructions"]) == ["run .dokimos/plans/selected.md D1 D2"]
    assert "untrusted" not in path.read_text()
    (tmp_path / "2-1").mkdir()
    usage = dict(task=trial["workload"][0], cost=1.0, revision="sample", instructions="")
    (tmp_path / "2-1/usage.json").write_text(json.dumps(usage))
    with pytest.raises(ValueError, match="session inputs"):
        rescore(tmp_path)
    trial["instructions"] = {}
    path.write_text(json.dumps(trial))
    with pytest.raises(ValueError, match="frozen input changed"):
        rescore(tmp_path)


def test_trial_restricts_plan_metadata_and_report_commands(tmp_path: Path) -> None:
    import json
    import subprocess
    import sys

    from qa_live import FENCE

    plan = ".dokimos/plans/selected.md"
    skill = Path("skills/run/saved-plan.md").read_text()
    assert 'plans ".dokimos/plans/example.md"' in skill and " plans`" in skill
    root, plans, example = (
        "stat -c '%F' '.dokimos'",
        "stat -c '%F' '.dokimos/plans'",
        "stat -c '%F' '.dokimos/plans/example.md'",
    )
    check = example.replace(".dokimos/plans/example.md", plan)
    report = f"/plugin /data {tmp_path} report qa-1"
    record = report + """ --record '{"kind":"decision","note":"a > b"}'"""
    saved = f"/plugin /data {tmp_path} plans save \"smoke-1\" --record '{{}}'"
    for cmd, code in [
        (f"/plugin /data {tmp_path} plans", 0),
        (f"/plugin /data {tmp_path} plans {plan}", 0),
        (f"/plugin /data {tmp_path} plans --init", 0),
        (report, 0),
        (report + " --finish", 0),
        (report + " --finish && cat x", 2),
        (report + " --finish --finish", 2),
        (record.replace(" --record", " --finish --record"), 2),
        (record, 0),
        (record + " && cat x", 2),
        (record + " && " + record, 2),
        ("date -u && " + check, 2),
        ("cat one.md two.md", 2),
        (record.replace("a > b", "'$(id)'"), 2),
        (saved, 0),
        (saved.replace(" save ", " confirm ").replace("{}", '[{"id":"C2"}]'), 0),
        (saved + " && cat x", 2),
        (saved.replace("smoke-1", "../foreign"), 2),
        (saved.replace(" save ", " start "), 2),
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


@pytest.mark.parametrize("historical", [False, True])
@pytest.mark.parametrize(
    "status",
    [
        "missing",
        "interrupted",
        "no report",
        "other folder",
        "other session",
        "truncated",
        "wrong run",
        "wrong case",
        "other claim",
        "wrong image",
        "missing case",
        "unmarked transition",
        "only after",
        "both states",
        "blank before",
        "symlink",
        "complete",
    ],
)
def test_selected_plan_scores_only_finished_sessions(tmp_path: Path, status: str, historical: bool) -> None:
    from dokimos.core.report import Batch, Case, Decision, Start
    from qa import review_runs
    from qa_live import PLAN, WORKLOAD

    trial = dict(plan=PLAN, workload=WORKLOAD[2:], instructions={})
    sessions: dict[str, dict[str, object]] = {}
    if historical:
        del trial["instructions"]
    if status != "missing":
        sessions["2-1"] = dict(task=WORKLOAD[2])
        if not historical or status == "interrupted":
            sessions["2-1"]["complete"] = status != "interrupted"
    image = "2-2/runs/proof/step.png" if status == "other session" else "2-1/runs/proof/step.png"
    persistence = status in ("unmarked transition", "only after", "both states", "blank before")
    case = "D2" if persistence or status in ("wrong case", "other claim") else "D1"
    path = ".dokimos/runs/proof/" + ("other.png" if status == "wrong image" else "step.png")
    batch = Batch(case, 1, "abc", "item1", "b.123.proof", "sample")
    transition = persistence and status != "unmarked transition"
    events: list[object] = [
        Start("run", "", [], [], [Case(case, "CHECK BEHAVIOR", [], [], [], transition)], [case]),
        Decision(
            case,
            1,
            "Ready",
            expected="Visible",
            source="User",
            authorized=True,
            verified=True,
            rule="Current",
        ),
        *checked(batch, 10, "wait", 50, path),
    ]
    images = {image: {"ink_rows": 20}}
    if persistence and status != "only after":
        first = Batch(case, 1, "abc", "item1", "b.122.proof", "sample")
        images[image.replace("step", "before")] = {"ink_rows": 0 if status == "blank before" else 20}
        events[2:2] = checked(first, 1, "check", 5, path.replace("step", "before"))
    folder = (tmp_path / image).parent
    folder.mkdir(parents=True)
    if status != "no report":
        run = "other" if status == "wrong run" else "proof"
        report = folder / "report.jsonl"
        if status in ("other folder", "symlink"):
            report = folder.parent / "other/report.jsonl"
            report.parent.mkdir()
            if status == "symlink":
                (folder / "report.jsonl").symlink_to(report)
        journal = b"".join(journal_line(run, event) for event in events)
        report.write_bytes(journal[:-1] if status == "truncated" else journal)
    data = dict(mode="live", sessions=sessions, images=images)
    row = dict(
        id="D2" if persistence else "D1",
        reported="PASS",
        image=image,
        verified_pixels=True,
        checkpoint=True,
        passive_checked=True,
        prerequisites=True,
        complete=True,
        same_run=True,
        interventions=0,
    )
    if status != "missing case":
        row["case"] = "D2" if status == "other claim" else row["id"]
    result = review_runs(tmp_path, trial, {}, data, {"2-1": [row]})
    assert result["2-1"]["counts"]["PASS"] == [2, 1]
    credited = status in ("complete", "both states") or historical and status == "missing case"
    assert result["2-1"]["autonomous"] == [int(credited), 2]
    assert result["2-2"]["autonomous"] == [0, 2]


@pytest.mark.parametrize("in_scope", [True, False])
def test_saved_plan_gap_cannot_live_only_in_a_note(tmp_path: Path, in_scope: bool) -> None:
    from dokimos.core.report import Case, Decision, Start
    from qa import review_runs
    from qa_live import PLAN, WORKLOAD

    trial = dict(plan=PLAN, workload=WORKLOAD[2:], instructions={})
    folder = tmp_path / "2-1/runs/example"
    folder.mkdir(parents=True)
    gap = "Existing test coverage unknown"
    cases = [Case(key, "CHECK BEHAVIOR", [], [], []) for key in ("D1", "D2")]
    start = Start("run", "", [], [], cases, ["D1", "D2"], gaps=[gap + " (plan Gap)"] if in_scope else [])
    (folder / "report.jsonl").write_bytes(
        journal_line("example", start) + journal_line("example", Decision("D1", 1, gap))
    )
    data = dict(mode="live", sessions={"2-1": {"task": WORKLOAD[2]}}, images={})
    results = review_runs(tmp_path, trial, {}, data, {})
    assert results["2-1"]["missing_plan_gaps"] == ([] if in_scope else [gap.lower()])
    assert results["2-2"]["missing_plan_gaps"] is None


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
@pytest.mark.parametrize("with_rules", [False, True])
@pytest.mark.parametrize(
    "task", ["test FLEET-104", "bug-hunt /devices", "run .dokimos/plans/selected.md D1 D2"]
)
def test_trial_accounts_for_actual_usage(tmp_path: Path, limit: str, task: str, with_rules: bool) -> None:
    import json
    import subprocess
    from typing import Any

    from qa import budget
    from qa_live import RULES, TOKENS, fixture_revision, remaining, session

    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text("<head>seeded</head>")
    revision = fixture_revision(site)
    instructions = RULES[task] if with_rules else ""

    def host(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        assert args[args.index("-p") + 1] == "/dokimos:" + task
        deployment = args[args.index("--append-system-prompt") + 1]
        assert "fixture only" in deployment and revision in deployment
        assert "http://127.0.0.1:5173" in deployment and "--restricted" in args
        if with_rules:
            assert "user" in deployment and deployment.endswith(f"“{instructions}”")
            assert "CHECK BEHAVIOR" in instructions and "no Live Effects" in instructions
            assert ("Canal Drive" in instructions) == task.startswith("test ")
            assert ("WL-1073" in instructions) == (not task.startswith("test "))
            assert ("Explorer" in instructions) == task.startswith("run ")
            assert not any(s in instructions for s in ("PASS", "FAIL", "key.json", "score"))
        else:
            assert "CHECK BEHAVIOR" not in deployment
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
        instructions=instructions,
        run=host,
        clock=lambda: next(times),
    )
    assert remaining(budget(limit), result) == ("unlimited" if limit == "unlimited" else 9.25)
    usage = json.loads((out / "usage.json").read_text())
    assert usage["complete"]
    assert usage["instructions"] == instructions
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
    import json
    import re

    from mcp_client import launch
    from synthetic_app import snapshot_id_of
    from test_report import issue, record, start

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
    import json
    import re

    from mcp_client import launch
    from synthetic_app import snapshot_id_of
    from test_report import issue, record, start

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


def test_run_commands_prevent_avoidable_shell_and_scope_failures() -> None:
    report = Path("skills/run/report.md").read_text()
    assert "one record or one group per shell call" in report and "Never chain writes" in report
    assert "recovered lookup" in report and "every distinct open decision" in report
    assert "never replay" in report.lower()
    plan = " ".join(Path("skills/run/authoring.md").read_text().split())
    assert "displayed threshold" in plan and "saved setting" in plan
    assert "Storage is a separate claim" in plan
    assert "never under Gaps" in plan and "record missing evidence as a Gap" in plan
    assert "named default first" in plan
    assert "compare A → B" in plan.split("## Before saving")[1]
    assert "Keep each numbered rule intact." in Path("skills/test/SKILL.md").read_text()
    assert "displayed threshold" in report and "independent proof" in report
    for command in ("test", "run", "bug-hunt"):
        text = Path(f"skills/{command}/SKILL.md").read_text()
        assert "no shell date" in text and "one guide per Read" in text


def test_protected_guide_keeps_visit_markers_off_the_decision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import re

    from dokimos.core.models import MacroStep
    from dokimos.core.report import Batch, Decision
    from test_prerequisites import DECISION, LIVE
    from test_report import record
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
