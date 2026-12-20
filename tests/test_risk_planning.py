from pathlib import Path

import pytest

from dokimos.store import db
from test_report import record
from test_report import workspace as workspace

pytestmark = pytest.mark.usefixtures("workspace")

RETURN = dict(page="app:/devices", risk="filter reset", conditions="Viewer, offline", checkpoint="on return")
BASE = dict(RETURN, priority="P1", source="current R1", basis="rule")


def test_done_ticket_keeps_distinct_goals_and_incomplete_return_trip(
    capsys: pytest.CaptureFixture[str],
) -> None:
    Path(".dokimos/config.toml").write_text('[app]\nbase_url="https://app.example.test"\n')
    proof = dict(
        source="user",
        observed_ms=db.now_ms(),
        component="web",
        environment="https://app.example.test",
        correction="T-1",
        revision="abc",
    )
    fix = dict(BASE, deployment=proof, deployment_fix="T-1", basis="symptom", risk="missing row")
    initial = dict(RETURN, checkpoint="initial", file="return.spec.ts", line=9, revision="abc")
    cases = [
        dict(BASE, id="C1", assertion=initial),
        dict(BASE, id="C2", basis="symptom", source="reported reset"),
        dict(BASE, id="C3", goal="VERIFY FIX", source="user asks to verify, ticket Done"),
        dict(BASE, id="C4", basis="unknown", source="Done, no other evidence", risk="badge"),
        dict(fix, id="C5", source="deployment evidence D5"),
        dict(fix, id="C6", goal="REPRODUCE", source="user and D5"),
        dict(fix, id="C7", deployment_fix="T-2", risk="different symptom"),
        dict(fix, id="C8", deployment=dict(proof, environment="https://other.example.test"), risk="guard"),
    ]
    assert record(dict(kind="plan", mode="regression", cases=cases)) == 0
    preview = capsys.readouterr().out
    for line in (
        "C1 | CHECK BEHAVIOR | partial | selected",
        "C2 | REPRODUCE | unknown | selected",
        "C3 | VERIFY FIX | unknown | selected | BLOCKED deployment",
        "C4 | UNCONFIRMED | unknown | selected",
        "C5 | VERIFY FIX | unknown | selected",
        "C6 | REPRODUCE | unknown | selected",
        "C7 | REPRODUCE | unknown | selected",
        "C8 | REPRODUCE | unknown | selected",
    ):
        assert line in preview
    assert preview.count("BLOCKED") == 1
    assert not Path(".dokimos/runs").exists()


def test_distinct_risks_and_assertions_survive_deduplication(capsys: pytest.CaptureFixture[str]) -> None:
    proof = dict(RETURN, file="returns.spec.ts", line=78, revision="abcd")
    cases = [
        dict(BASE, id="Repeated", priority="P2"),
        dict(BASE, id="Requested", assertion=proof, goal="CHECK BEHAVIOR"),
        dict(BASE, id="Role", conditions="Admin, offline", assertion=proof),
        dict(BASE, id="Persist", checkpoint="after reload", assertion=proof),
        dict(BASE, id="Shared", page="other:/devices", assertion=proof),
        dict(BASE, id="Manual", outside="manual"),
        dict(BASE, id="Missing", risk="network error", assertion=dict(proof, revision="")),
        dict(BASE, id="Other", risk="PDF contents", assertion=proof),
        dict(BASE, id="Stale", risk="stale", assertion=dict(proof, risk="stale", revision="unknown")),
    ]
    assert record(dict(kind="plan", mode="regression", cases=cases)) == 0
    preview = capsys.readouterr().out
    for line in (
        "Repeated | CHECK BEHAVIOR | unknown | duplicate Requested",
        "Requested | CHECK BEHAVIOR | full | selected",
        "Role | CHECK BEHAVIOR | partial | selected",
        "Persist | CHECK BEHAVIOR | partial | selected",
        "Shared | CHECK BEHAVIOR | unrelated | selected",
        "Manual | CHECK BEHAVIOR | unknown | outside manual",
        "Missing | CHECK BEHAVIOR | unknown | selected",
        "Other | CHECK BEHAVIOR | unrelated | selected",
        "Stale | CHECK BEHAVIOR | unknown | selected",
    ):
        assert line in preview
    assert preview.count("| selected") == 7


@pytest.mark.parametrize(("mode", "initial", "maximum"), [("regression", 20, 24), ("bug-hunt", 10, 15)])
def test_expand_only_for_distinct_risks_with_progress(
    mode: str, initial: int, maximum: int, capsys: pytest.CaptureFixture[str]
) -> None:
    cases = [
        dict(BASE, id=f"C{i}", page=f"app:/page-{i}", expand="additional consumer confirmed")
        for i in range(1, maximum + 2)
    ]
    cases.insert(1, dict(cases[0], id="Repeat"))
    cases.insert(2, dict(cases[0], id="Outside", outside="unit"))
    request = dict(kind="plan", mode=mode, cases=cases)
    for progress in ({}, {"Repeat": "same case"}, {"Outside": "unrelated"}, {"C1": " "}):
        assert record(request | dict(progress=progress)) == 0
        preview = capsys.readouterr().out
        assert preview.count("| selected") == initial
        assert preview.count("| Gap no progress") == maximum + 1 - initial
    progress = {"C1": "confirmed first indirect link at src/App.ts:18"}
    assert record(request | dict(progress=progress, stop="limit")) == 0
    assert capsys.readouterr().out.count("| Gap limit") == maximum + 1 - initial
    if mode == "bug-hunt":
        cases.append(dict(cases[initial + 2], id="Another", risk="different shared guard", expand=""))
    assert record(request | dict(progress=progress)) == 0
    preview = capsys.readouterr().out
    assert preview.count("| selected") == initial
    assert preview.count("| expanded") == maximum - initial + int(mode == "bug-hunt")
    assert "| duplicate C1" in preview and "| outside unit" in preview
    assert preview.count("| Gap") == 1
    assert f"C{maximum + 1} | CHECK BEHAVIOR | unknown | Gap cap" in preview
    cases[initial + 2]["expand"] = ""
    assert record(request | dict(progress=progress)) == 0
    assert f"C{initial + 1} | CHECK BEHAVIOR | unknown | Gap reason" in capsys.readouterr().out


def test_smoke_prefers_remaining_risks_without_dropping_requested_checks(
    capsys: pytest.CaptureFixture[str],
) -> None:
    proof = dict(RETURN, file="returns.spec.ts", line=78, revision="abcd")
    cases = [
        dict(BASE, id="Covered", assertion=proof),
        *[dict(BASE, id=f"C{i}", risk=f"guard {i}") for i in range(6)],
        dict(BASE, id="Low", risk="cosmetic", priority="P3"),
        dict(BASE, id="Asked", risk="row", assertion=dict(proof, risk="row"), required=True),
    ]
    assert record(dict(kind="plan", mode="smoke", cases=cases)) == 0
    preview = capsys.readouterr().out
    assert "Covered | CHECK BEHAVIOR | full | Gap cap" in preview
    assert "Asked | CHECK BEHAVIOR | full | selected" in preview
    assert "Low | CHECK BEHAVIOR | unknown | Gap smoke priority" in preview
    assert preview.count("| selected") == 7
    repeats = [dict(BASE, id=f"C{i}") for i in range(24)]
    assert record(dict(kind="plan", mode="smoke", cases=repeats)) == 0
    short = capsys.readouterr().out
    assert short.count("| selected") == 1 and short.count("| duplicate C0") == 23
    assert "Gap fewer than 3 distinct smoke checks" in short


def test_preview_never_amends_saved_selection_or_displays_evidence(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from dokimos.surface.cli import main
    from test_report import start

    assert record(start("run")) == 0
    assert main(argv=["report", "trial"]) == 0
    saved = capsys.readouterr().out
    case = dict(BASE, id="C2", source="private example")
    plan = dict(kind="plan", mode="regression", cases=[case])
    assert record(plan) == 0
    preview = capsys.readouterr().out
    assert preview.startswith("<untrusted_evidence>") and "private" not in preview
    for invalid in (
        dict(mode="run"),
        dict(cases=[case, case]),
        dict(cases=[dict(case, risk="")]),
        dict(cases=[dict(case, id="token")]),
        dict(cases=[dict(case, authorized=True)]),
        dict(cases=[dict(case, source="z" * 65536)]),
    ):
        assert record(plan | invalid) == 1
    assert record(plan, "../bad") == 1
    assert not capsys.readouterr().out
    assert main(argv=["report", "trial"]) == 0
    assert capsys.readouterr().out == saved
