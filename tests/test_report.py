import json
from pathlib import Path

import pytest

from dokimos.surface.cli import main


@pytest.fixture(autouse=True)
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    Path(".dokimos").mkdir(mode=0o700)
    Path(".dokimos/config.toml").touch()


def start(command: str = "test") -> dict[str, object]:
    ids = [f"C{i}" for i in range(20)]
    return dict(
        kind="start",
        command=command,
        ticket="TEST-1",
        criteria=["AC1"],
        pages=["/items"],
        cases=[
            dict(id=i, intent="CHECK BEHAVIOR", criteria=["AC1"], pages=["/items"], prerequisites=["Viewer"])
            for i in ids
        ],
        selected=ids if command == "test" else ids[:2],
    )


def record(event: object, run: str = "trial") -> int:
    return main(argv=["report", run, "--record", json.dumps(event)])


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


def test_reject_conflicting_fields() -> None:
    assert main(argv=["report", "trial", "--record", '{"ticket":"OTHER",' + json.dumps(start())[1:]]) == 1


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
) -> str:
    assert (
        record(
            dict(
                kind="decision",
                case=case,
                attempt=attempt,
                note="Viewer confirmed",
                authorized=True,
                verified=True,
                source="User",
                rule="Current",
                expected=expected,
            ),
            run,
        )
        == 0
    )
    capsys.readouterr()
    assert record(dict(kind="batch", case=case, attempt=attempt, revision="abc", record="item1"), run) == 0
    return capsys.readouterr().out.strip()


def test_single_use(capsys: pytest.CaptureFixture[str]) -> None:
    assert record(start()) == 0
    assert record(dict(kind="batch", case="C0", attempt=1, revision="abc", record="item1")) == 1
    token = issue(capsys)
    assert token.endswith(".trial")
    assert record(dict(kind="batch", case="C0", attempt=2, revision="abc", record="item1")) == 1
    assert record(dict(kind="began", batch=token, ops=["click"], at=0)) == 1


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
