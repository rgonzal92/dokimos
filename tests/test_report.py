import json
import re
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest

from dokimos.browser.shared.protocol import Reply
from dokimos.core.models import Act, MacroStep, Outcome, Snapshot
from dokimos.core.report import DEFAULT_ENV, REPORT_FIELDS
from dokimos.surface.cli import main
from recorded_checks import run_check


@pytest.fixture(autouse=True)
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    Path(".dokimos").mkdir(mode=0o700)
    Path(".dokimos/config.toml").touch()


def start(command: str = "test", page: str = "/items") -> dict[str, object]:
    ids = [f"C{i}" for i in range(20)]
    return dict(
        kind="start",
        command=command,
        ticket="TEST-1",
        criteria=["AC1"],
        pages=[page],
        cases=[
            dict(id=i, intent="CHECK BEHAVIOR", criteria=["AC1"], pages=[page], prerequisites=["Viewer"])
            for i in ids
        ],
        selected=ids if command == "test" else ids[:2],
    )


def record(event: object, run: str = "trial") -> int:
    return main(argv=["report", run, "--record", json.dumps(event)])


def test_recording_confirms_each_saved_kind_and_warns_about_blocked_revision(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from dokimos.core.report import load_run

    def saved(event: object, message: str) -> None:
        assert record(event) == 0
        output = capsys.readouterr()
        assert output.out == message + "\n" and not output.err

    Path(".dokimos/config.toml").write_text('[app]\nbase_url="https://app.example.test"\n')
    question = "Which role?"
    assert record(start("run") | dict(questions=[question])) == 0
    started = capsys.readouterr()
    stamp = load_run("trial", env=DEFAULT_ENV).start.started_ms
    assert started.out == f"Recorded start for trial (2 selected cases, entry 1, started_ms {stamp}).\n"
    assert not started.err
    key = dict(case="C0", attempt=1)
    decision = dict(kind="decision", **key, note="Read", rule="Current", source="User", expected="AC1")
    decision |= dict(authorized=True, verified=True)
    saved(decision, "Recorded decision for C0 attempt 1 (entry 2).")
    assert record(dict(kind="batch", **key, revision="pending", record="item1")) == 0
    issued = capsys.readouterr()
    batch = issued.out.strip()
    assert re.fullmatch(r"b\.[0-9a-f]{12}\.trial", batch)
    assert "Application revision is unverified" in issued.err and "BLOCKED" in issued.err
    run_check(batch, "C0", "/items", DEFAULT_ENV)
    saved(
        dict(kind="assessment", **key, batch=batch, actual="Visible", conclusion="match", decisive=True),
        "Recorded assessment for C0 attempt 1 (entry 6).",
    )
    review = dict(kind="review", item="q1", source="user", reference="Use Viewer", evidence="Current answer")
    saved(review | dict(resolved=[question]), "Recorded review (entry 7).")
    saved(decision | dict(attempt=2), "Recorded decision for C0 attempt 2 (entry 8).")
    fault = dict(kind="fault", case="C0", attempt=2, category="unknown", cause="unknown", basis="No proof")
    saved(fault, "Recorded fault for C0 attempt 2 (entry 9).")
    saved(dict(kind="deployment", reason="resume", components=[]), "Recorded deployment (entry 10).")


@pytest.mark.parametrize(("rule", "warn"), [("Current", True), ("Prerequisite", False)])
def test_paired_record_warns_only_for_a_graded_batch(
    capsys: pytest.CaptureFixture[str], rule: str, warn: bool
) -> None:
    assert record(start("run")) == 0
    capsys.readouterr()
    key = dict(case="C0", attempt=1)
    decision = dict(kind="decision", **key, note="Read", rule=rule, source="User", expected="AC1")
    decision |= dict(authorized=True, verified=True)
    assert (
        record([decision, dict(kind="batch", **key, revision="abc", revision_source="unknown", record="row")])
        == 0
    )
    issued = capsys.readouterr()
    assert re.fullmatch(r"b\.[0-9a-f]{12}\.trial\n", issued.out)
    assert ("BLOCKED" in issued.err) == warn


def test_recover_scope(capsys: pytest.CaptureFixture[str]) -> None:
    assert record(start()) == 0
    for case in ("C0", "C1"):
        assert record(dict(kind="decision", case=case, attempt=1, note="Observation pending review")) == 0
    capsys.readouterr()
    assert main(argv=["report", "trial"]) == 0
    report = capsys.readouterr().out
    assert "BLOCKED 20" in report
    assert report.count("Observation pending review") == 2
    assert all(v in report for v in ("TEST-1", "AC1", "/items", "Viewer", "C19", "CHECK BEHAVIOR"))
    assert main(argv=["report", "trial"]) == 0
    assert capsys.readouterr().out == report


@pytest.mark.parametrize(
    ("revision", "error"),
    [
        (None, "Entry 2. batch.revision is required"),
        (
            "a b|c",
            "Entry 2. Invalid batch.revision. Start with a letter or digit. "
            "Use 1–64 ASCII letters, digits, dots, underscores or hyphens.",
        ),
    ],
)
def test_one_command_records_a_decision_and_prints_its_batch(
    capsys: pytest.CaptureFixture[str], revision: str | None, error: str
) -> None:
    assert record(start("run")) == 0
    key = dict(case="C0", attempt=1)
    decision = dict(kind="decision", **key, note="Read", rule="Current", expected="AC1", source="User")
    pair = [decision | dict(authorized=True, verified=True), dict(kind="batch", **key, record="row")]
    if revision is not None:
        pair[1]["revision"] = revision
    assert record(pair) == 1
    refused = capsys.readouterr()
    assert error in refused.err and (revision is None or revision not in refused.err)
    pair[1]["revision"] = "abc"
    assert record(pair) == 0
    batch = capsys.readouterr().out.strip()
    assert re.fullmatch(r"b\.[0-9a-f]{12}\.trial", batch)
    assert record(pair) == 1
    shown = capsys.readouterr()
    assert not shown.out and "Use decision.attempt 2" in shown.err


def test_selected_run_rejects_foreign_decisions(capsys: pytest.CaptureFixture[str]) -> None:
    scope = start("run")
    for bad in (
        dict(selected=["C0", "C0"]),
        dict(selected=["C20"]),
        dict(pages=list[str]()),
        dict(command="test"),
    ):
        assert record(scope | bad) == 1
    assert record(scope) == 0
    assert record(scope) == 1
    decision = dict(kind="decision", case="C0", attempt=1, note="Confirmed")
    for update in (dict(case="C2"), dict(note="token=secret"), dict(note="a" * 65536), dict(attempt=0)):
        assert record(decision | update) == 1
    assert record(decision) == 0
    assert record(decision) == 1
    assert main(argv=["report", "trial"]) == 0
    text = capsys.readouterr().out
    assert text.count("Not rerun") == 18
    assert "BLOCKED 2" in text
    assert text.count("Confirmed") == 1


def test_unsafe_record(tmp_path: Path) -> None:
    assert record(start(), "../outside") == 1
    folder = Path(".dokimos/runs")
    folder.symlink_to(tmp_path)
    assert record(start()) == 1
    assert not (tmp_path / "trial").exists()


def test_older_journal_opens_after_masking_widens(capsys: pytest.CaptureFixture[str]) -> None:
    assert record(start()) == 0
    with Path(".dokimos/runs/trial/report.jsonl").open("ab") as stream:
        stream.write(b'["trial",{"kind":"decision","case":"C0","attempt":1,"note":"client_secret=frost"}]\n')
    capsys.readouterr()
    assert main(argv=["report", "trial"]) == 0
    text = capsys.readouterr().out
    assert "frost" not in text and "[masked]" in text


def test_malformed_and_private_record(capsys: pytest.CaptureFixture[str]) -> None:
    assert record(start("bug-hunt")) == 0
    file = Path(".dokimos/runs/trial/report.jsonl")
    file.chmod(0o644)
    assert main(argv=["report", "trial"]) == 1
    capsys.readouterr()
    assert record(dict(kind="decision", case="C0", attempt=1, note="Confirmed")) == 1
    assert "permissions" in capsys.readouterr().err
    file.chmod(0o600)
    with file.open("ab") as stream:
        stream.write(b'["trial",')
    assert main(argv=["report", "trial"]) == 1
    assert "Interrupted" in capsys.readouterr().out
    assert record(dict(kind="decision", case="C0", attempt=1, note="Confirmed")) == 1
    assert "Invalid saved entry #2" in capsys.readouterr().err


def test_reject_conflicting_fields(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(argv=["report", "trial", "--record", '{"ticket":"OTHER",' + json.dumps(start())[1:]]) == 1
    assert "Duplicate JSON field #4" in capsys.readouterr().err
    assert main(argv=["report", "trial", "--record", '{"private-frost":']) == 1
    error = capsys.readouterr().err
    assert "line 1, column" in error and "private-frost" not in error


def test_write_errors_preserve_run(capsys: pytest.CaptureFixture[str]) -> None:
    assert record(start() | dict(selected=["C0"])) == 1
    assert "start.selected" in capsys.readouterr().err
    assert record(start() | dict(gaps=["Review scope"])) == 0
    issue(capsys)
    journal = Path(".dokimos/runs/trial/report.jsonl")
    before = journal.read_bytes()
    key = dict(case="C0", attempt=1)
    batch = dict(kind="batch", **key, revision="abc", record="row")
    assessment = dict(kind="assessment", **key, actual="OK", batch="other", conclusion="match", decisive=True)
    decision = dict(kind="decision", **key, note="Read")
    review = dict(kind="review", item="g1", source="user", evidence="Confirmed", resolved=["Review scope"])
    for event, field in (
        (start(), "run"),
        (batch | {"record": "private frost"}, "batch.record"),
        (batch | {"revision": "private frost"}, "batch.revision"),
        (batch | {"build": "private-frost"}, "batch.build"),
        (batch | {"attempt": 2}, "batch.attempt"),
        (assessment, "assessment.batch"),
        (assessment | {"cause": "private-frost"}, "independent_evidence"),
        (assessment | {"relevance": "unrelated"}, "exclusion"),
        (decision, "decision.attempt"),
        (decision | {"attempt": 2, "note": ""}, "decision.note"),
        (decision | {"attempt": 2, "note": "token=private-frost"}, "decision.note"),
        (review, "review.reference"),
        (review | {"item": "g9", "reference": "statement"}, "review.item"),
        (
            dict(kind="fault", **key, category="independent", cause="mist", basis="token: private-frost"),
            "fault.basis",
        ),
        (review | {"reference": "private-frost", "after": 4}, "review.after"),
        (dict(kind="deployment", reason="start", components=[], checked={"Z": {}}), "checked"),
    ):
        assert record(event) == 1
        message = capsys.readouterr().err
        assert field in message and "private-frost" not in message and "permissions" not in message
        assert journal.read_bytes() == before


@pytest.mark.parametrize(
    ("event", "field", "hint"),
    [
        ({"kind": "private-frost"}, "kind", "start"),
        ({"kind": "assessment", "case": "C0", "attempt": 1}, "assessment.batch", "required"),
        ({"kind": "decision", "attempt": "private-frost"}, "decision.attempt", "integer"),
        ({"kind": "fault", "category": "private-frost"}, "fault.category", "automation"),
        ({"kind": "start", "cases": [{"id": "C0"}]}, "start.cases[0].intent", "required"),
        ({"kind": "start", "cases": [{"pages": [12]}]}, "start.cases[0].pages[0]", "string"),
        ({"kind": "review", "counts": {"private-frost": "x"}}, "review.counts", "integer"),
        ({"kind": "review", "private-frost": 9}, "review", "unknown field #2"),
        ({"kind": "fault", "category": "private-frost - at `$.cause`"}, "fault.category", "safety"),
        ({"kind": "decision", "live": {"private-frost": 1}}, "decision.live", "unknown field #1"),
        ({"kind": "decision", "live": {"agency": 1}}, "decision.live.agency", "array"),
        ({"kind": "batch", "visit": {"number": False}}, "batch.visit.number", "integer"),
        ({"kind": "deployment", "checked": {"private-frost": {}}}, "checked[...].source", "required"),
        ({"kind": "checks", "items": [{}]}, "checks.items[0].case", "required"),
        ({"kind": "plan", "cases": [{"priority": "private-frost"}]}, "plan.cases[0].priority", "P0"),
    ],
)
def test_record_schema_error(
    event: dict[str, object], field: str, hint: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert record(event) == 1
    error = capsys.readouterr().err
    assert field in error and hint in error
    assert "private-frost" not in error and "permissions" not in error
    assert not Path(".dokimos/runs").exists()


@pytest.mark.parametrize(
    ("event", "label", "accepted"),
    [
        (
            {"kind": "fault", "private-frost": 1},
            "fault",
            "kind, case, attempt, category, cause, basis, independent_evidence",
        ),
        ({"kind": "checks", "private-frost": 1}, "checks", "kind, batch, items"),
        (
            {"kind": "batch", "private-frost": 1},
            "batch",
            "kind, case, attempt, revision, record, graphql_required, visit, snapshot_id, row, frame, "
            "revision_source, navigation",
        ),
        (
            {"kind": "deployment", "checked": {"private-frost": {"private-frost": 1}}},
            "deployment.checked[...]",
            "source, observed_ms, conditions, live",
        ),
    ],
)
def test_unknown_field_lists_the_accepted_ones(
    event: dict[str, object], label: str, accepted: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert record(event) == 1
    error = capsys.readouterr().err
    assert f"from {label}. Use only {accepted}." in error and "private-frost" not in error


def test_guide_lists_every_assessment_field(capsys: pytest.CaptureFixture[str]) -> None:
    names = {name.split(".")[1] for name in REPORT_FIELDS if re.fullmatch(r"assessment\.\w+", name)}
    assert record({"kind": "assessment", "private-frost": 1}) == 1
    guide = (Path(__file__).resolve().parents[1] / "skills/run/report.md").read_text()
    expected = names - {"require_same_record"} | {"kind"}
    allowed = capsys.readouterr().err.partition("from assessment. Use only ")[2].partition(".")[0]
    assert set(re.findall(r"\w+", allowed.replace(" and ", ", "))) == expected
    assert any(set(re.findall(r"`(\w+)`", paragraph)) == expected for paragraph in guide.split("\n\n"))


def test_reset_counts_once_per_reset(capsys: pytest.CaptureFixture[str]) -> None:
    assert record(start()) == 0
    counts = dict(kind="review", counts={"unassigned_http": 1})
    first = counts | dict(reset_id="1234567890abcdef")
    assert record(counts) == 1
    assert "reset_id" in capsys.readouterr().err
    assert record(counts | dict(reset_id="invalid")) == 1
    assert record(first | dict(counts={})) == 1
    assert record(first | dict(counts={"http": 1})) == 1
    assert record(first | dict(counts={"unassigned_http": -1})) == 1
    assert record(first) == 0
    assert record(first | dict(evidence="Explained")) == 1
    assert record(first | dict(reset_id="abcdef1234567890")) == 0
    assert main(argv=["report", "trial"]) == 0
    text = capsys.readouterr().out
    assert text.count('"unassigned_http":1') == text.count("Unexplained reset activity") == 2


def test_legacy_reset_gaps_survive_render_and_append(capsys: pytest.CaptureFixture[str]) -> None:
    assert record(start()) == 0
    capsys.readouterr()
    with Path(".dokimos/runs/trial/report.jsonl").open("ab") as stream:
        stream.write(b'["trial",{"kind":"review","counts":{"unassigned_http":1}}]\n' * 2)
    assert main(argv=["report", "trial"]) == 0
    original = capsys.readouterr().out
    assert "reset_id" not in original and original.count("Unexplained reset activity") == 2
    assert main(argv=["report", "trial"]) == 0
    assert capsys.readouterr().out == original
    assert record(dict(kind="review", counts={"unassigned_http": 1}, reset_id="abcdef1234567890")) == 0
    assert main(argv=["report", "trial"]) == 0
    assert capsys.readouterr().out.count("Unexplained reset activity") == 3


def issue(
    capsys: pytest.CaptureFixture[str],
    case: str = "C0",
    *,
    attempt: int = 1,
    run: str = "trial",
    expected: str = "Open visible",
    revision: str = "abc",
    **changes: object,
) -> str:
    key = dict(case=case, attempt=attempt)
    decision = dict(
        kind="decision",
        **key,
        note="Viewer confirmed",
        authorized=True,
        verified=True,
        source="User",
        rule="Current",
        expected=expected,
    )
    assert record(decision | changes, run) == 0
    capsys.readouterr()
    assert record(dict(kind="batch", **key, revision=revision, record="item1"), run) == 0
    return capsys.readouterr().out.strip()


def test_single_use(capsys: pytest.CaptureFixture[str]) -> None:
    assert record(start()) == 0
    assert record(dict(kind="batch", case="C0", attempt=1, revision="abc", record="item1")) == 1
    token = issue(capsys)
    assert token.endswith(".trial")
    assert record(dict(kind="batch", case="C0", attempt=2, revision="abc", record="item1")) == 1
    assert record(dict(kind="began", batch=token, ops=["click"], at=0)) == 1


@pytest.mark.parametrize("intent", ["VERIFY FIX", "UNCONFIRMED"])
def test_verify_fix_requires_deployment_before_action(
    intent: str, capsys: pytest.CaptureFixture[str]
) -> None:
    case = dict(id="C0", intent=intent, criteria=["AC1"], pages=["/items"], prerequisites=[])
    assert record(start() | dict(cases=[case], selected=["C0"])) == 0
    decision = dict(
        kind="decision",
        case="C0",
        attempt=1,
        rule="Current",
        verified=True,
        authorized=True,
        note="Ticket Done, fix deployed",
        source="User",
        expected="Open visible",
        deployment_fix="TEST-1",
        confirmed_intent="VERIFY FIX" if intent == "UNCONFIRMED" else None,
    )
    batch = dict(kind="batch", case="C0", attempt=1, revision="abc", record="item1")
    assert record(decision | dict(rule="Prerequisite", verified=False)) == 0
    assert record(batch | dict(revision="pending")) == 0
    assert record(decision | dict(attempt=2)) == 0
    assert record(batch | dict(attempt=2, revision="unknown")) == 1
    assert record(batch | dict(attempt=2)) == 1
    assert "VERIFY FIX" in capsys.readouterr().err


def test_verify_fix_checks_the_current_target() -> None:

    Path(".dokimos/config.toml").write_text('[app]\nbase_url="https://app.example.test"\n')
    case = dict(id="C0", intent="VERIFY FIX", criteria=["AC1"], pages=["/items"], prerequisites=[])
    assert record(start() | dict(cases=[case], selected=["C0"], started_ms=0)) == 0
    deployment = dict(
        source="user",
        observed_ms=DEFAULT_ENV.now_ms(),
        component="web",
        environment="https://app.example.test",
        correction="TEST-1",
        revision="abc",
    )
    decision = dict(
        kind="decision",
        case="C0",
        rule="Current",
        verified=True,
        authorized=True,
        note="User verified deployment",
        source="User",
        expected="Open visible",
        deployment_fix="TEST-1",
    )
    batch = dict(kind="batch", case="C0", revision="abc", record="item1")
    assert record(decision | dict(attempt=1, deployment=deployment)) == 0
    assert record(batch | dict(attempt=1)) == 0
    assert record(batch | dict(attempt=1, revision="next")) == 1
    mismatches: list[dict[str, object]] = [
        dict(environment="https://other.example.test"),
        dict(observed_ms=1),
        dict(observed_ms=2**62),
        dict(component=""),
        dict(component="unknown"),
        dict(correction="TEST-2"),
        dict(revision="pending"),
    ]
    for attempt, fields in enumerate(mismatches, 2):
        assert record(decision | dict(attempt=attempt, deployment=deployment | fields)) == 0
        assert record(batch | dict(attempt=attempt, revision=fields.get("revision", "abc"))) == 1
    pending = decision | dict(
        attempt=10, deployment_fix="pending", deployment=deployment | dict(correction="pending")
    )
    assert record(pending) == 0
    assert record(batch | dict(attempt=10)) == 1


def test_scope_gaps(capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        record(
            start()
            | {
                "criteria": ["AC1", "AC2"],
                "gaps": ["unknown user"],
                "questions": ["Which user?"],
                "actions": ["Confirm identity"],
                "exclusions": ["B outside scope by AC1"],
            }
        )
        == 0
    )
    assert main(argv=["report", "trial"]) == 0
    report = capsys.readouterr().out
    assert all(
        x in report
        for x in ("AC2 uncovered", "unknown user", "Which user?", "Confirm identity", "B outside scope")
    )


@pytest.mark.parametrize("missing", ["revision", "conditions", "checkpoint"])
def test_incomplete_suggestion(missing: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert record(start()) == 0
    decision = dict(
        kind="decision",
        case="C0",
        attempt=1,
        note="Viewer verified",
        rule="Suggestion",
        authorized=True,
        verified=True,
        source="Plan",
        expected="Open visible",
        revision="abc",
        conditions="Viewer",
        checkpoint="Items",
    )
    decision.pop(missing)
    assert record(decision) == 0
    assert record(dict(kind="batch", case="C0", attempt=1, revision="abc", record="item1")) == 1
    message = capsys.readouterr().err
    assert "Suggestion" in message and missing in message and "permissions" not in message


async def recovered_transition(
    execute: Callable[[Act | Snapshot], Awaitable[Outcome | Reply]], capsys: pytest.CaptureFixture[str]
) -> None:
    from synthetic_app import snapshot_id_of

    run = "recover-trip"
    case = dict(
        id="C0",
        intent="CHECK BEHAVIOR",
        criteria=["AC1"],
        pages=["/items/:id"],
        prerequisites=["Viewer"],
        transition=True,
    )
    fixture = """() => { window.visits=0; document.body.innerHTML = `
        <section id="list"><input type="search" aria-label="Filter"><p>Order 24</p>
        <button onclick="visits++;list.hidden=true;away.hidden=false;
          history.pushState({},'', '/away')">Leave</button></section>
        <button id="away" hidden onclick="list.hidden=false;away.hidden=true;history.back()">Return</button>
          ` }"""
    search = "role:searchbox:Filter"
    setup = [MacroStep("goto", "/items/1"), MacroStep("eval", value=fixture), MacroStep("fill", search, "24")]
    ready = (await execute(Act(setup, run_id=run, snapshot=True))).result
    assert ready and ready.ok
    assert record(start("run", "/items/:id") | dict(cases=[case], selected=["C0"]), run) == 0
    expected = "Filter and Order 24 remain on return"

    def batch() -> str:
        assert record(dict(kind="batch", case="C0", attempt=1, revision="abc", record="item1"), run) == 0
        return capsys.readouterr().out.strip()

    checks = [MacroStep("check", search, "retained"), MacroStep("check", "text:Order 24", "visible")]
    first = issue(capsys, run=run, expected=expected)
    before = (await execute(Act(checks, first, screenshot=True))).result
    assert before and before.ok and before.screenshot_path, before and before.error

    leave = batch()
    journal = Path(f".dokimos/runs/{run}/report.jsonl")
    written = journal.read_bytes()
    tree = (await execute(Snapshot())).text
    unlisted = MacroStep("click", f"{snapshot_id_of(tree)}:e999")
    refused = (await execute(Act([unlisted], leave))).result
    assert refused and not refused.ok and refused.steps_completed == 0
    assert "Unlisted" in str(refused.error)
    assert journal.read_bytes() == written
    for label, token in (("Leave", leave), ("Return", None)):
        moved = (await execute(Act([MacroStep("click", "text:" + label)], token or batch()))).result
        assert moved and moved.ok, moved and moved.error
    repeated = await execute(Act([MacroStep("click", "text:Leave")], leave))
    assert not repeated.result and "already started" in str(repeated.error)
    last = batch()
    after = (await execute(Act(checks, last, screenshot=True))).result
    assert after and after.ok and after.screenshot_path and after.screenshot_path != before.screenshot_path
    claim = dict(kind="assessment", case="C0", attempt=1, batch=last, actual=expected)
    assert record(claim | dict(attempt=2, conclusion="match", decisive=True), run) == 1
    assert "assessment.attempt" in capsys.readouterr().err
    assert record(claim | dict(batch=last[1:], conclusion="match", decisive=True), run) == 1
    error = capsys.readouterr().err
    assert "assessment.batch" in error and "copy" in error.lower() and last[1:] not in error
    assert record(claim | dict(conclusion="match", decisive=True), run) == 0
    assert record(claim | dict(conclusion="match", decisive=True), run) == 1
    assert "already assessed" in capsys.readouterr().err
    assert main(argv=["report", run]) == 0
    report = capsys.readouterr().out
    assert "## C0 PASS" in report and "2 captures" in report and "Uncertain action" not in report


@pytest.mark.parametrize("command", ["test", "run"])
def test_scope_links_each_claim_and_page_without_excusing_uncovered_work(
    command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    scope = start(command)
    case = dict(id="C1", intent="CHECK BEHAVIOR", criteria=["AC1"], pages=["/orders"], prerequisites=[])
    scope.update(
        criteria=["AC1", "AC2"],
        pages=["/orders", "/returns"],
        cases=[case],
        selected=["C1"],
        exclusions=["AC2 and /returns ranked too low"],
    )
    if command == "run":
        scope["cases"] = [case, case | dict(id="C2", criteria=["AC2"], pages=["/returns"])]
    assert record(scope) == 0
    assert main(argv=["report", "trial"]) == 0
    text = capsys.readouterr().out
    assert '"AC1":["C1"]' in text and '"/orders":["C1"]' in text
    assert ("AC2 uncovered" in text and "/returns uncovered" in text) == (command == "test")
    assert ("C2 Not rerun" in text) == (command == "run")


def test_login_cannot_confirm_a_requirement(capsys: pytest.CaptureFixture[str]) -> None:
    item = "Which role and Agency are required?"
    assert record(start() | dict(questions=[item], gaps=[item])) == 0
    claim = dict(kind="review", resolved=[item], evidence="Viewer signed in")
    assert record(claim) == 1
    assert record(claim | dict(item="q1", source="observation", reference="b.123.trial")) == 1
    assert record(claim | dict(item="q1", source="rule", reference="copied note")) == 1
    assert record(claim | dict(item="q1", source="user", reference="")) == 1
    answer = claim | dict(
        item="q1", source="user", reference="Use Dispatcher in East", evidence="Current answer"
    )
    assert record(answer) == 0
    assert record(answer) == 1
    capsys.readouterr()
    assert main(argv=["report", "trial"]) == 0
    assert '"Questions and Gaps":["Which role and Agency are required?"' in capsys.readouterr().out


def test_correct_one_resolution_without_replacing_history(capsys: pytest.CaptureFixture[str]) -> None:
    item = "Required role"
    answer = dict(
        kind="review",
        item="q1",
        resolved=[item],
        evidence="Current instruction",
        source="user",
        reference="Use Dispatcher",
    )
    fix = dict(kind="review", item="q1", source="correction", reference="trial:2", evidence="Wrong scope")
    assert record(start() | dict(questions=[item])) == 0
    assert record(answer) == 0
    journal = Path(".dokimos/runs/trial/report.jsonl")
    original = journal.read_bytes()
    for bad in (dict(reference="other:2"), dict(item="g1"), dict(reference="trial:1"), dict(evidence=" ")):
        assert record(fix | bad) == 1
        assert "review." + next(iter(bad)) in capsys.readouterr().err
    assert record(fix) == 0
    assert journal.read_bytes().startswith(original)
    assert record(fix) == record(answer) == 1
    capsys.readouterr()
    for _ in range(2):
        assert main(argv=["report", "trial"]) == 0
        text = capsys.readouterr().out
        assert (
            '"Questions and Gaps":["Required role"' in text
            and "Wrong scope" in text
            and "Use Dispatcher" in text
        )
    assert record(answer | dict(after=3, reference="Use Viewer")) == 0
    assert record(fix) == 1
    assert record(fix | dict(reference="trial:4")) == 0


@pytest.mark.parametrize("ambiguous", [False, True])
def test_legacy_correction_under_lock(ambiguous: bool) -> None:
    import fcntl

    question = "Which role?"
    assert record(start() | dict(questions=[question], gaps=[question] if ambiguous else [])) == 0
    journal = Path(".dokimos/runs/trial/report.jsonl")
    with journal.open("ab") as stream:
        stream.write(b'["trial",{"kind":"review","resolved":["Which role?"],"evidence":"Observed Viewer"}]\n')
    original = journal.read_bytes()
    fix = dict(
        kind="review", item="q1", source="correction", reference="trial:2", evidence="Observation only"
    )
    with journal.open() as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        assert record(fix) == 1
    assert record(fix) == int(ambiguous)
    assert journal.read_bytes().startswith(original)
    assert record(fix) == 1
    with journal.open("ab") as stream:
        stream.write(b'["trial",')
    assert record(fix) == 1
    assert main(argv=["report", "trial"]) == 1


def test_reopened_role_pauses_only_dependent_work(capsys: pytest.CaptureFixture[str]) -> None:
    assert record(start() | dict(questions=["Role?"], requirements={"q1": "C0"})) == 0
    answer = dict(
        kind="review",
        item="q1",
        source="user",
        resolved=["Role?"],
        reference="Use Viewer",
        evidence="Current instruction",
    )
    assert record(answer) == 0
    assert (
        record(
            dict(kind="review", item="q1", source="correction", reference="trial:2", evidence="Wrong role")
        )
        == 0
    )
    decision = dict(
        kind="decision",
        case="C0",
        attempt=1,
        note="Check",
        source="user",
        rule="Current",
        expected="Open",
        verified=True,
        authorized=True,
    )
    batch = dict(kind="batch", case="C0", attempt=1, record="item", revision="r1")
    assert record(decision) == 0
    assert record(batch) == 1
    assert record(answer | dict(after=3, reference="Use Dispatcher")) == 0
    assert record(batch) == 1
    assert issue(capsys, "C1")
    assert issue(capsys, "C0", attempt=2)


@pytest.mark.parametrize(
    ("command", "gap"),
    [
        ("test", "History unavailable"),
        ("test", "Shared consumer unverified"),
        ("bug-hunt", "Map warnings remain"),
        ("bug-hunt", "Required Agency disputed"),
        ("run", "Existing test coverage unknown"),
        ("run", "Return assertion missing"),
    ],
)
def test_remaining_scope_has_a_next_step(command: str, gap: str, capsys: pytest.CaptureFixture[str]) -> None:
    scope = start(command) | dict(gaps=[gap], questions=["Which role?"], requirements={"q1": "C0"})
    assert record(scope | dict(exclusions=[{"page": "/other"}])) == 1
    assert record(scope | dict(exclusions=["/other outside the requested filter per user"])) == 0
    assert main(argv=["report", "trial"]) == 0
    text = capsys.readouterr().out
    assert gap in text and text.count("Which role?") == 1 and "/other outside" in text
    assert "q1 (C0)" in text and "g1" in text and "Next actions" in text
    assert "Ticket Not reassessed" in text if command == "run" else "blocked" in text.lower()


def test_advisory_cannot_displace_required_scope(capsys: pytest.CaptureFixture[str]) -> None:
    gaps = ["Unindexed spindle", "Which loom?"]
    scope = start() | dict(gaps=gaps, questions=["Which loom?"], advisories={"g1": "mapping"})
    for invalid in (
        dict(advisories={"q1": "lead"}),
        dict(advisories={"g2": "automation"}),
        dict(advisories={"g3": "lead"}),
        dict(advisories={"g1": "approval"}),
        dict(requirements={"g1": "C0"}),
        dict(observations={"g1": "C0"}),
        dict(gaps=["AC1"]),
        dict(gaps=["/items"]),
        dict(gaps=["Viewer"]),
        dict(gaps=["  viewer "]),
    ):
        assert record(scope | invalid) == 1
    assert record(scope) == 0
    assert record(dict(kind="review", resolved=gaps[:1], evidence="Fog")) == 1
    assert main(argv=["report", "trial"]) == 0
    text = capsys.readouterr().out
    assert "g2, q1" in text and "Ticket verdict BLOCKED" in text


@pytest.mark.parametrize("source", ["observed", "history"])
def test_floe_source_needs_a_matching_observation(source: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert record(start("run")) == 0
    from test_stopping import decision

    assert record(decision("C0")) == 0
    batch = dict(kind="batch", case="C0", attempt=1, revision="ice5", record="shard")
    assert record(batch | {"revision_source": source}) == 1
    assert "batch.revision_source" in capsys.readouterr().err
    assert record(batch | {"revision_source": "declared"}) == 0


def test_report_opening_refuses_invalid_configured_revision(capsys: pytest.CaptureFixture[str]) -> None:
    Path(".dokimos/config.toml").write_text(
        '[app]\nbase_url="https://app.example.test"\nrevision="private-token"\n'
    )
    assert record(start()) == 1
    result = capsys.readouterr()
    assert "app.revision" in result.err and "private-token" not in result.err
    assert not Path(".dokimos/runs/trial/report.jsonl").exists()


@pytest.mark.parametrize("intent", ["VERIFY FIX", "UNCONFIRMED"])
def test_grade_fix_evidence_and_preserve_older_reports(
    capsys: pytest.CaptureFixture[str], intent: str
) -> None:

    Path(".dokimos/config.toml").write_text('[app]\nbase_url="https://app.example.test"\n')
    run = "verify-" + intent.split()[0]
    case = dict(id="C0", intent=intent, criteria=["AC1"], pages=["/items"], prerequisites=[])
    assert record(start() | dict(cases=[case], selected=["C0"]), run) == 0
    proof = dict(
        source="visible",
        observed_ms=DEFAULT_ENV.now_ms(),
        environment=DEFAULT_ENV.target(),
        component="web",
        revision="abc",
        correction="TEST-1",
    )
    key = dict(case="C0", attempt=1)
    token = issue(
        capsys,
        run=run,
        confirmed_intent="VERIFY FIX" if intent == "UNCONFIRMED" else None,
        deployment_fix="TEST-1",
        deployment=proof,
    )
    run_check(token, "C0", "/items", DEFAULT_ENV)
    claim = dict(
        kind="assessment", **key, batch=token, actual="Open visible", conclusion="match", decisive=True
    )
    assert record(claim, run) == 0
    assert main(argv=["report", run]) == 0
    assert "Ticket verdict PASS" in capsys.readouterr().out

    journal = Path(".dokimos/runs", run, "report.jsonl")
    without_proof = re.sub(r',"deployment":\{[^}]+\}', "", journal.read_text())
    without_proof = re.sub(r',"environment":"[^"]+"', "", without_proof)
    journal.write_text(without_proof)
    assert main(argv=["report", run]) == 0
    assert "Ticket verdict BLOCKED" in capsys.readouterr().out
    journal.write_text(re.sub(r',"started_ms":\d+', "", without_proof))
    for _ in range(2):
        assert main(argv=["report", run]) == 0
        assert "Ticket verdict PASS" in capsys.readouterr().out


@pytest.mark.parametrize("command", ["run", "test", "bug-hunt"])
def test_graded_scope(capsys: pytest.CaptureFixture[str], command: str) -> None:

    Path(".dokimos/config.toml").write_text('[app]\nbase_url="https://app.example.test"\n')
    assert record(start(command), command) == 0

    revision, fix = "abc", ""
    deployment: dict[str, object] | None = None

    def check(case: str, attempt: int, contradiction: bool = False) -> None:
        key = dict(case=case, attempt=attempt)
        token = issue(
            capsys,
            case,
            attempt=attempt,
            run=command,
            revision=revision,
            deployment_fix=fix,
            deployment=deployment,
            conditions="Viewer in Sample Agency",
            checkpoint="Items",
        )
        run_check(token, case, "/items", DEFAULT_ENV, error="check_failed" if contradiction else None)
        claim = dict(
            kind="assessment",
            **key,
            batch=token,
            actual="Open missing" if contradiction else "Open visible",
            conclusion="contradiction" if contradiction else "match",
            decisive=True,
        )
        assert record(claim, command) == 0

    check("C0", 1)
    check("C1", 1)
    assert main(argv=["report", command]) == 0
    text = capsys.readouterr().out
    if command == "test":
        assert "Ticket verdict BLOCKED" in text and "PASS 2 · FAIL 0 · BLOCKED 18" in text
    elif command == "run":
        assert "Not reassessed" in text and text.count("Not rerun") == 18 and "Execution Scope PASS" in text
    else:
        assert "No confirmed defects found" in text
    check("C1", 2, True)
    check("C1", 3)
    capsys.readouterr()
    assert main(argv=["report", command]) == 0
    report = capsys.readouterr().out
    assert "PASS 1 · FAIL 1" in report
    assert {
        "test": "Ticket verdict FAIL",
        "run": "Execution Scope FAIL",
        "bug-hunt": "Confirmed defects found",
    }[command] in report
    assert main(argv=["report", command]) == 0
    assert capsys.readouterr().out == report
    revision = "next"
    check("C1", 4)
    assert main(argv=["report", command]) == 0
    text = capsys.readouterr().out
    assert "PASS 0" in text
    fix = "Release linked to corrected control"
    check("C1", 5)
    assert main(argv=["report", command]) == 0
    note_only = capsys.readouterr().out
    journal = Path(".dokimos/runs", command, "report.jsonl")
    original = journal.read_text()
    journal.write_text(re.sub(r',"started_ms":\d+', "", original))
    assert main(argv=["report", command]) == 0
    assert "PASS 1 · FAIL 0" in capsys.readouterr().out
    journal.write_text(original)
    fix = "TEST-1"
    deployment = dict(
        source="user",
        observed_ms=DEFAULT_ENV.now_ms(),
        environment=DEFAULT_ENV.target(),
        component="web",
        revision=revision,
        correction=fix,
    )
    check("C1", 6)
    assert main(argv=["report", command]) == 0
    assert "PASS 1 · FAIL 0" in capsys.readouterr().out
    assert "PASS 0" in note_only


@pytest.mark.parametrize("revision,decisive", [("pending", True), ("abc", False)])
def test_inconclusive_proof(capsys: pytest.CaptureFixture[str], revision: str, decisive: bool) -> None:

    run = "proof-" + revision
    assert record(start(), run) == 0
    key = dict(case="C0", attempt=1)
    token = issue(capsys, run=run, revision=revision)
    run_check(token, "C0", "/items", DEFAULT_ENV)
    claim = dict(
        kind="assessment", **key, batch=token, actual="Open visible", conclusion="match", decisive=decisive
    )
    assert record(claim | dict(case="C1"), run) == 1
    assert record(claim, run) == 0
    assert main(argv=["report", run]) == 0
    assert "## C0 BLOCKED" in capsys.readouterr().out


def test_shared_finding(capsys: pytest.CaptureFixture[str]) -> None:

    ids = [f"C{i}" for i in range(7)]
    assert record(start("run") | {"selected": ids}, "shared") == 0
    for case in ids:
        key = dict(case=case, attempt=1)
        expected = "Open hidden" if case in ids[:5] else "Open visible"
        token = issue(capsys, case, run="shared", expected=expected)
        run_check(token, case, "/items", DEFAULT_ENV)
        claim = dict(
            kind="assessment",
            **key,
            batch=token,
            actual="Open visible",
            conclusion="contradiction",
            decisive=True,
            finding="1234567890abcdef",
        )
        assert record(claim, "shared") == 1
        claim.update(match_basis="Same control, same rule")
        assert record(claim | dict(cause="Invoice change"), "shared") == 1
        if case == "C5":
            claim.update(conclusion="match", relevance="unrelated", exclusion="Alerts outside AC1")
        elif case == "C6":
            claim.update(conclusion="match", relevance="unknown")
        assert record(claim, "shared") == 0
    assert main(argv=["report", "shared"]) == 0
    report = capsys.readouterr().out
    assert "FAIL 5" in report
    assert report.count("Finding 1234567890abcdef · C0, C1, C2, C3, C4") == 1
    assert report.count(".png") == 7
    assert "Exclusion C5 1234567890abcdef · Alerts outside AC1" in report
    assert "## C5 PASS" in report and "## C6 BLOCKED" in report


@pytest.mark.parametrize("changed", ["", "revision", "checkpoint", "conditions", "expected"])
def test_later_confirmation(capsys: pytest.CaptureFixture[str], changed: str) -> None:
    Path(".dokimos/config.toml").write_text('[app]\nbase_url="https://app.example.test"\n')

    run = "suggest" + changed
    assert record(start("run"), run) == 0
    key = dict(case="C0", attempt=1)
    context = dict(revision="abc", checkpoint="Items", conditions="Viewer", expected="Open visible")
    decision = dict(
        kind="decision",
        **key,
        note="Open Items",
        rule="Suggestion",
        source="Design example",
        authorized=True,
        verified=True,
        **context,
    )
    assert record(decision, run) == 0
    capsys.readouterr()
    assert record(dict(kind="batch", **key, revision="abc", record="item"), run) == 0
    token = capsys.readouterr().out.strip()
    run_check(token, "C0", "/items", DEFAULT_ENV)
    assert record(dict(kind="decision", case="C1", attempt=1, note="Waiting"), run) == 0
    if changed:
        context[changed] = "different"
    claim = dict(
        kind="assessment",
        **key,
        batch=token,
        actual="Open visible",
        conclusion="match",
        decisive=True,
        confirmation=context,
    )
    assert record(claim, run) == 0
    assert main(argv=["report", run]) == 0
    assert ("## C0 BLOCKED" if changed else "## C0 PASS") in capsys.readouterr().out


@pytest.mark.parametrize("extra_page", [True, False])
@pytest.mark.parametrize(
    "command,passed,blocked",
    [
        ("test", "Ticket verdict PASS", "Ticket verdict BLOCKED"),
        ("run", "Execution Scope PASS", "Execution Scope BLOCKED"),
        ("bug-hunt", "No confirmed defects found", "Exploration blocked"),
    ],
)
def test_resolution(
    capsys: pytest.CaptureFixture[str],
    extra_page: bool,
    command: str,
    passed: str,
    blocked: str,
) -> None:

    run = "trial"

    case = dict(id="C0", intent="UNCONFIRMED", criteria=["AC1"], pages=["/items"], prerequisites=[])
    scope = start(command) | dict(cases=[case], selected=["C0"], questions=["Goal?"], gaps=["Which?"])
    if extra_page:
        scope.update(pages=["/items", "AC1"])
    assert record(scope) == 0
    key = dict(case="C0", attempt=1)
    token = issue(capsys, confirmed_intent="CHECK BEHAVIOR", expected="Open")
    run_check(token, "C0", "/items", DEFAULT_ENV)
    claim = dict(
        kind="assessment",
        **key,
        batch=token,
        actual="Open",
        decisive=True,
        conclusion="match",
        incidentals=["Alert unrelated per AC1"],
    )
    assert record(claim) == 0
    assert main(argv=["report", run]) == 0
    text = capsys.readouterr().out
    assert blocked in text and "## C0 PASS" in text and "Alert unrelated" in text
    answer = dict(
        kind="review", source="user", reference="Check Open under AC1", evidence="User confirmed AC1"
    )
    assert record(answer | dict(item="q1", resolved=["Goal?"])) == 0
    assert record(answer | dict(item="g1", resolved=["Which?"])) == 0
    assert main(argv=["report", run]) == 0
    text = capsys.readouterr().out
    assert (passed in text) != (extra_page and command == "test")
    entry = re.findall(r"Entry (\d+)", text)[-1]
    assert (
        record(
            dict(
                kind="review",
                source="correction",
                reference=f"{run}:{entry}",
                item="g1",
                evidence="Wrong answer",
            )
        )
        == 0
    )
    assert main(argv=["report", run]) == 0
    assert blocked in capsys.readouterr().out
    assert record(answer | dict(item="g1", resolved=["Which?"], after=int(entry) + 1)) == 0
    assert record(dict(kind="review", reset_id="1234567890abcdef", counts={"unassigned_http": 1})) == 0
    assert main(argv=["report", run]) == 0
    text = capsys.readouterr().out
    assert blocked in text and "## C0 PASS" in text


def test_read_only_prerequisite(capsys: pytest.CaptureFixture[str]) -> None:

    run = "prereq"
    assert record(start(), run) == 0
    key = dict(case="C0", attempt=1)
    decision = dict(
        kind="decision",
        **key,
        note="Check role",
        rule="Prerequisite",
        source="Plan",
        expected="Viewer",
        verified=False,
    )
    assert record(decision, run) == 0
    batch = dict(kind="batch", **key, revision="abc", record="session")
    assert record(batch, run) == 1
    assert record(decision | dict(attempt=2, authorized=True), run) == 0
    capsys.readouterr()
    assert record(batch | dict(attempt=2), run) == 0
    token = capsys.readouterr().out.strip()
    run_check(token, "C0", "/items", DEFAULT_ENV)
    assert (
        record(
            dict(
                kind="assessment",
                case="C0",
                attempt=2,
                batch=token,
                actual="Viewer",
                conclusion="match",
                decisive=True,
            ),
            run,
        )
        == 0
    )
    assert main(argv=["report", run]) == 0
    assert "## C0 BLOCKED" in capsys.readouterr().out
    assert record(decision | dict(attempt=3, rule="Current", authorized=True, verified=True), run) == 0
    assert record(batch | dict(attempt=3), run) == 0


@pytest.mark.parametrize("command", ["run", "test", "bug-hunt"])
def test_advisory_scope(capsys: pytest.CaptureFixture[str], command: str) -> None:

    case = dict(id="C0", intent="CHECK BEHAVIOR", criteria=["Spindle"], pages=["/loom"], prerequisites=[])
    scope = start(command) | dict(criteria=["Spindle"], pages=["/loom"], cases=[case], selected=["C0"])
    notes = ["Spare links omitted", "Thread tests unknown", "Shared banner on /skein"]
    scope.update(gaps=notes, advisories={"g1": "mapping", "g2": "automation", "g3": "lead"})
    assert record(scope) == 0
    token = issue(capsys, expected="Spindle visible")
    result = run_check(token, "C0", "/loom", DEFAULT_ENV)
    assert result.screenshot
    claim = dict(kind="assessment", case="C0", attempt=1, actual="Spindle visible", batch=token)
    assert record(claim | dict(decisive=True, conclusion="match")) == 0
    assert main(argv=["report", "trial"]) == 0
    text = capsys.readouterr().out
    assert "## C0 PASS" in text and "Advisories" in text and all(note in text for note in notes)
    assert "Open items" not in text and "Questions and Gaps" not in text and "uncovered" not in text
    assert {
        "run": "Execution Scope PASS",
        "test": "Ticket verdict PASS",
        "bug-hunt": "Hunt Result No confirmed defects found",
    }[command] in text
    DEFAULT_ENV.image(result.screenshot).unlink()
    assert main(argv=["report", "trial"]) == 0
    assert "## C0 BLOCKED" in capsys.readouterr().out


def test_confirm_display_only(capsys: pytest.CaptureFixture[str]) -> None:

    display, saved = "Spindle label unknown", "Persisted spindle setting unknown"
    scope = start("run") | dict(selected=["C0"], gaps=["Unlinked thread", display, saved])
    scope.update(advisories={"g1": "lead"}, observations={"g2": "C0"}, requirements={"g3": "C0"})
    assert record(scope) == 0
    token = issue(capsys, expected="Spindle visible")
    run_check(token, "C0", "/items", DEFAULT_ENV)
    claim = dict(kind="assessment", case="C0", attempt=1, actual="Spindle visible", batch=token)
    assert record(claim | dict(decisive=True, conclusion="match")) == 0
    review = dict(kind="review", source="observation", reference=token, evidence=claim["actual"])
    assert record(review | dict(item="g3", resolved=[saved])) == 1
    for field in ("reference", "evidence"):
        assert record(review | dict(item="g2", resolved=[display]) | {field: "private-frost"}) == 1
        error = capsys.readouterr().err
        assert "review." + field in error and "private-frost" not in error
    assert record(review | dict(item="g2", resolved=[display])) == 0
    assert main(argv=["report", "trial"]) == 0
    text = capsys.readouterr().out
    assert "## C0 PASS" in text and "Execution Scope BLOCKED" in text
    assert f'"Questions and Gaps":["{saved}"]' in text and "Unlinked thread" in text


@pytest.mark.parametrize(
    ("revision", "source", "status"),
    [("9.9.9", "user", "PASS"), ("pending", "declared", "BLOCKED"), ("frost", "unknown", "BLOCKED")],
)
def test_frost_revision(capsys: pytest.CaptureFixture[str], revision: str, source: str, status: str) -> None:
    from dokimos.surface.context_packet import _fit_rules
    from test_stopping import decision

    notice = _fit_rules([f"Frost guard {i}" for i in range(120)], 680)[-1]
    assert record(start("run") | dict(gaps=[notice] if notice.startswith("Gap:") else [])) == 0
    for case in ("C0", "C1"):
        assert record(decision(case) | dict(note="User confirmed the current release")) == 0
        capsys.readouterr()
        assert (
            record(
                dict(
                    kind="batch",
                    case=case,
                    attempt=1,
                    revision=revision,
                    revision_source=source,
                    record="frost",
                )
            )
            == 0
        )
        token = capsys.readouterr().out.strip()
        run_check(token, case, "/items", DEFAULT_ENV)
        assert (
            record(
                dict(
                    kind="assessment",
                    case=case,
                    attempt=1,
                    batch=token,
                    actual="Open visible",
                    conclusion="match",
                    decisive=True,
                )
            )
            == 0
        )
    assert main(argv=["report", "trial"]) == 0
    text = capsys.readouterr().out
    assert f"Execution Scope {status}" in text
    assert text.count("Application revision unknown") == int(status == "BLOCKED")
    label = "user-confirmed" if status == "PASS" else "unknown"
    assert all(
        label in line
        for line in text.splitlines()
        if line.startswith(("## C0 ", "## C1 ", "Execution Scope"))
    )


def test_ungraded_prerequisite_does_not_revise_completed_work(capsys: pytest.CaptureFixture[str]) -> None:
    assert record(start("run")) == 0
    token = issue(capsys)
    run_check(token, "C0", "/items", DEFAULT_ENV)
    assert (
        record(
            dict(
                kind="assessment",
                case="C0",
                attempt=1,
                batch=token,
                actual="Visible",
                conclusion="match",
                decisive=True,
            )
        )
        == 0
    )
    pending = issue(capsys, "C1", revision="pending", rule="Prerequisite", verified=False)
    run_check(pending, "C1", "/items", DEFAULT_ENV)
    assert main(argv=["report", "trial"]) == 0
    assert "PASS 1 · FAIL 0 · BLOCKED 1" in capsys.readouterr().out
    journal = Path(".dokimos/runs/trial/report.jsonl")
    journal.write_text(re.sub(r',"started_ms":\d+', "", journal.read_text()))
    assert main(argv=["report", "trial"]) == 0
    assert "PASS 0 · FAIL 0 · BLOCKED 2" in capsys.readouterr().out


@pytest.mark.parametrize(
    "pages,routes,transition,verdict",
    [
        (["/checkout"], ["/basket"], False, "BLOCKED"),
        (["/checkout"], ["/checkout", "/basket"], False, "BLOCKED"),
        (["/checkout"], ["/basket", "/checkout"], True, "PASS"),
        (["web:/orders/:orderId"], ["/orders/:id"], False, "PASS"),
        (["/orders/:id", "/orders/:order/"], ["/basket"], False, "BLOCKED"),
        (["/basket", "/checkout"], ["/basket", "/checkout"], False, "PASS"),
    ],
)
def test_decisive_observation_matches_the_case_page(
    capsys: pytest.CaptureFixture[str], pages: list[str], routes: list[str], transition: bool, verdict: str
) -> None:
    case = dict(id="C0", intent="CHECK BEHAVIOR", criteria=["AC1"], pages=pages, prerequisites=[])
    assert (
        record(start() | dict(pages=pages, cases=[case | dict(transition=transition)], selected=["C0"])) == 0
    )
    batch = issue(capsys)
    for i, route in enumerate(routes):
        if i:
            assert record(dict(kind="batch", case="C0", attempt=1, revision="abc", record="item1")) == 0
            batch = capsys.readouterr().out.strip()
        run_check(batch, "C0", route, DEFAULT_ENV)
    assert (
        record(
            dict(
                kind="assessment",
                case="C0",
                attempt=1,
                batch=batch,
                actual="Visible",
                conclusion="match",
                decisive=True,
            )
        )
        == 0
    )
    assert main(argv=["report", "trial"]) == 0
    assert f"## C0 {verdict}" in capsys.readouterr().out
