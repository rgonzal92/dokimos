from pathlib import Path

import pytest


def test_visible_job_cannot_contain_answer_material(tmp_path: Path) -> None:
    from qa_isolation import verify_visible

    site = tmp_path / "site"
    site.mkdir()
    private = tmp_path / "answers"
    private.write_text("private sentinel")
    (site / "page.ts").write_text("const title = 'Devices'")
    verify_visible([site], b"private sentinel")
    (site / "page.ts").write_text("private sentinel")
    with pytest.raises(ValueError, match="answer"):
        verify_visible([site], b"private sentinel")
    (site / "page.ts").unlink()
    (site / "page.ts").symlink_to(private)
    with pytest.raises(ValueError, match="link"):
        verify_visible([site], b"private sentinel")


@pytest.mark.parametrize("name", ["qa_rubric.json", "qa_baseline.json"])
def test_planning_answers_never_enter_the_sandbox(tmp_path: Path, name: str) -> None:
    from qa_isolation import verify_visible

    (tmp_path / name).write_text("{}")
    with pytest.raises(ValueError, match="answer"):
        verify_visible([tmp_path], b"private sentinel")


def test_fictional_ticket_reader_only_returns_the_selected_issue(tmp_path: Path) -> None:
    import subprocess

    from qa_site import reader

    cmd = reader(tmp_path, "FLEET-109", "# Title\nCheck the filters")
    for key in ("FLEET-104", "FLEET-109"):
        request = [str(cmd), "jira", "workitem", "view", key, "--json"]
        result = subprocess.run(request, capture_output=True, check=False)  # noqa: S603 - test adapter
        if key == "FLEET-109":
            assert b"Check the filters" in result.stdout
        else:
            assert result.returncode and not result.stdout
    assert subprocess.call([*request, "--help"]) != 0  # noqa: S603 - test adapter


def test_variant_is_part_of_the_served_revision(tmp_path: Path) -> None:
    from qa_live import fixture_revision
    from qa_site import seed

    index = tmp_path / "index.html"
    index.write_text("<head></head>")
    seed(index, "Dispatcher", 10)
    assert "Dispatcher" in index.read_text()
    assert "offlineThreshold" in index.read_text()
    first = fixture_revision(tmp_path)
    index.write_text("<head></head>")
    seed(index, "Viewer", 5)
    assert fixture_revision(tmp_path) != first
    with pytest.raises(ValueError, match="role"):
        seed(index, "unknown", 5)


def test_pair_selects_one_supported_workload_and_locks_inputs(tmp_path: Path) -> None:
    from qa_site import Job, freeze_job, verify_job

    job = Job("test FLEET-108", "Check the preview", "Administrator")
    freeze_job(tmp_path, job, revision="abc", build="v1", ticket="Title", plan="")
    assert verify_job(tmp_path)["command"] == "test FLEET-108"
    with pytest.raises(ValueError, match="workload"):
        Job("test FLEET-110", "", "Viewer")
    with pytest.raises(ValueError, match="workload"):
        Job("bug-hunt --diff main && echo unsafe", "", "Viewer")
    (tmp_path / "job.json").write_text("{}")
    with pytest.raises(ValueError, match="changed"):
        verify_job(tmp_path)


def test_matrix_keeps_missing_wrong_and_assisted_outcomes_in_the_denominator() -> None:
    from qa_matrix import compare

    key = {"a": "PASS", "b": "FAIL", "c": "BLOCKED", "d": "PASS", "e": "PASS"}
    rows = [
        {"id": "a", "reported": "PASS", "supported": True, "interventions": 0},
        {"id": "b", "reported": "PASS", "supported": True, "interventions": 0},
        {"id": "c", "reported": "BLOCKED", "supported": True, "interventions": 0},
        {"id": "d", "reported": "PASS", "supported": True, "interventions": 1},
    ]
    result = compare(key, rows)
    assert result["eligible"] == [1, 4]
    assert result["all"] == [1, 5]
    assert result["missed"] == ["b"]
    assert result["verdicts"]["PASS"]["missing"] == 1
    assert result["verdicts"]["FAIL"]["PASS"] == 1
    assert result["correct_blocks"] == ["c"]


def test_conflicting_duplicate_invalidates_the_claim() -> None:
    from qa_matrix import compare

    row = {"id": "a", "reported": "PASS", "supported": True, "interventions": 0}
    result = compare({"a": "PASS"}, [row, row, dict(row, reported="FAIL")])
    assert result["eligible"] == [0, 1]
    assert result["duplicates"] == 2
    assert result["verdicts"]["PASS"]["invalid"] == 1
    assert len(result["unsupported"]) == 1


@pytest.mark.parametrize(
    ("before", "after", "accepted"),
    [
        (("same", "a"), ("same", "b"), True),
        (("same", "a"), ("other", "b"), False),
        (("same", "a"), ("same", "a"), False),
    ],
)
def test_transition_requires_ordered_proof_from_one_attempt(
    before: tuple[str, str], after: tuple[str, str], accepted: bool
) -> None:
    from qa_matrix import checkpoints

    refs = [("same", "a"), ("same", "b")]
    assert checkpoints(refs, [before, after], transition=True) == accepted
    assert not checkpoints(refs, list(reversed(refs)), transition=True)
    assert not checkpoints(refs, refs[-1:], transition=True)


def test_pair_grades_missing_attempts_and_rejects_swapped_commands(tmp_path: Path) -> None:
    import json

    from qa_matrix import score_pair
    from qa_site import Job, freeze_job

    job = Job("test FLEET-107", "Check export order", "Viewer")
    freeze_job(tmp_path, job, revision="rev", build="build=123", ticket="Title", plan="")
    scores = score_pair(tmp_path, {"107.2": "PASS"}, {})
    assert [v["eligible"] for v in scores] == [[0, 1], [0, 1]]
    attempt = tmp_path / "0-1"
    attempt.mkdir()
    (attempt / "usage.json").write_text(json.dumps({"task": "test FLEET-106"}))
    with pytest.raises(ValueError, match="inputs"):
        score_pair(tmp_path, {"107.2": "PASS"}, {})


def test_host_refuses_external_reads_including_indirect_paths(tmp_path: Path) -> None:
    import json
    import subprocess
    import sys

    from qa_isolation import READ_GUARD

    app = tmp_path / "app"
    app.mkdir()
    (app / "config").write_text("visible")
    hidden = tmp_path / "hidden"
    hidden.write_text("outside")
    (app / "alias").symlink_to(hidden)
    for path in [app / "config", app / "alias", hidden, app / "../hidden"]:
        result = subprocess.run(  # noqa: S603 - fixed hook and synthetic input
            [sys.executable, "-IS", "-c", READ_GUARD, str(app)],
            input=json.dumps({"tool_input": {"file_path": str(path)}}),
            text=True,
            check=False,
        )
        assert result.returncode == (0 if path == app / "config" else 2)


def test_grading_reads_the_journal_and_requires_every_selected_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from shutil import move

    from qa_matrix import claims
    from test_report import record, start

    monkeypatch.chdir(tmp_path)
    private = tmp_path / ".dokimos"
    private.mkdir(mode=0o700)
    (private / "config.toml").touch()
    opening = dict(start(), ticket="FLEET-105", selected=["C0", "C1"])
    opening["cases"] = [
        dict(id=case, intent="CHECK BEHAVIOR", criteria=["AC1"], pages=["/items"], prerequisites=["Viewer"])
        for case in ("C0", "C1")
    ]
    assert record(opening) == 0
    assert record(dict(kind="decision", case="C0", attempt=1, note="Requires a printer")) == 0
    folder = tmp_path / "saved"
    move(private, folder)
    job = {"command": "test FLEET-105"}
    note = dict(id="print", case="C0", checked=True, reason="Printing unavailable", reported="PASS")
    with pytest.raises(ValueError, match="unaccounted"):
        claims(folder, job, [note])
    rows = claims(folder, job, [note, dict(note, case="C1", reason="")])
    assert [r["reported"] for r in rows] == ["BLOCKED", "BLOCKED"]
    assert [r["supported"] for r in rows] == [True, False]
