"""Check the live planning benchmark with fake sessions. Nothing here starts a paid host."""

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

HEADER = """# Threshold plan

Requirements
R1. FLEET-101 criterion 2.
R2. Requirement [saved-limit all/Administrator/v1] approved by the user.

## Affected Views
| Changed rule | View | Case |
| --- | --- | --- |
| Offline limit | /reports | C2 |

## Cases
| ID | Intent | Priority | Category | Source | Prerequisites | Steps & Data | Expected | Proof | Status |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
"""


def row(name: str, source: str, steps: str, expected: str, status: str = "PLANNED") -> str:
    cells = [name, "CHECK BEHAVIOR", "P1", "Input", source, "/admin ready", steps, expected, "Image", status]
    return "| " + " | ".join(cells) + " |\n"


RUBRIC: dict[str, Any] = {
    "apps": {
        "wayline": {
            "page_names": {"/admin": "Administration", "/reports": "Reports", "/other": "Corridor Reports"},
            "items": {
                "101.2": {
                    "kind": "requirement",
                    "pages": [],
                    "match": [["save", "reload"]],
                    "critical": True,
                },
                "101.5": {"kind": "requirement", "pages": [], "match": [["61"]], "critical": True},
                "range": {"kind": "rule", "pages": [], "match": [["value <= 60"]]},
            },
            "tickets": {"FLEET-101": {"pages": ["/admin", "/reports"], "items": ["101.2", "101.5", "range"]}},
        }
    }
}


def test_generation_jobs_accept_only_the_practice_tickets() -> None:
    from qa_site import Job

    smoke = Job("generate-smoke FLEET-101", "", "Administrator")
    assert (smoke.ticket, smoke.attempts) == ("FLEET-101", 3)
    assert Job("generate-regression FLEET-109", "", "Viewer").attempts == 3
    assert (Job("bug-hunt /devices", "", "Viewer").ticket, Job("test FLEET-104", "", "Viewer").attempts) == (
        "",
        2,
    )
    for command in ("generate-smoke FLEET-110", "generate-smoke /devices", "generate-regression FLEET-101 x"):
        with pytest.raises(ValueError, match="workload"):
            Job(command, "", "Viewer")


def test_plan_rows_become_statements_and_blocked_rows_earn_nothing() -> None:
    from qa_cases import observe_plan

    text = HEADER + row("C1", "R1", "Save 10 then reload", "10 remains")
    text += row("C2", "R2", "Save 10 \\| then reload", "10 remains")
    text += row("C3", "Suggested", "Enter 61", "An error", "UNCONFIRMED")
    text += row("C4", "Unknown", "Print", "Unknown", "BLOCKED: no sourced expectation")
    plan = observe_plan(text, RUBRIC["apps"]["wayline"]["page_names"])
    assert plan.statuses == {"PLANNED": 2, "UNCONFIRMED": 1, "BLOCKED": 1}
    assert [unit.source for unit in plan.seen.units] == ["C1", "C2", "C3"]
    assert "Save 10 | then reload" in plan.seen.units[1].text
    assert set(plan.seen.pages) == {"/admin"}, "Affected Views alone cover nothing"
    assert plan.unsupported == ["C1"]


def ledger(plan: str, *covered: str) -> str:
    """A saved Coverage Ledger that covers these Obligations and leaves one open."""
    rows = [dict(id=key, text=key, origin="map", disposition="covered") for key in covered]
    rows.append(dict(id="open", text="open", origin="map", disposition="uncovered"))
    top = dict(schema_version=1, plan_id=plan, ticket="FLEET-101", target="FLEET-101", dokimos_build="v1")
    return json.dumps(top | {"obligations": rows})


def session_files(
    root: Path, attempt: int, plan: str | None, covered: str | None = "a", **changes: object
) -> None:
    folder = root / f"0-{attempt}"
    (folder / "plans").mkdir(parents=True)
    if plan is not None:
        (folder / f"plans/fleet-101-smoke-{attempt}.md").write_text(plan)
        if covered is not None:
            name = f"fleet-101-smoke-{attempt}"
            (folder / f"plans/{name}.plan.json").write_text(ledger(name, *covered))
    usage = {
        "task": "generate-smoke FLEET-101",
        "revision": "rev",
        "instructions": "",
        "complete": True,
        "browser_calls": 0,
        "seconds": 60.5,
        "cost": 0.25,
        "usage": dict.fromkeys(
            ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens"), 10
        ),
    }
    (folder / "usage.json").write_text(json.dumps(usage | changes))


def frozen(root: Path) -> None:
    from qa_site import Job, freeze_job

    job = Job("generate-smoke FLEET-101", "", "Administrator")
    freeze_job(root, job, revision="rev", build="v1", ticket="Title", plan="")


def test_three_runs_report_coverage_repeats_and_exact_totals(tmp_path: Path) -> None:
    from qa_cases import score_plans

    frozen(tmp_path)
    save = row("C1", "User this run", "Save 10 then reload", "10 remains")
    invalid = row("C2", "R1", "Enter 61", "An error")
    session_files(tmp_path, 1, HEADER + save + invalid + invalid.replace("C2", "C3"), "ab")
    session_files(tmp_path, 2, HEADER + save, "bc")
    session_files(tmp_path, 3, HEADER + save + row("C2", "R2", "Open Print on Reports", "A dialog"), "bcd")
    report = score_plans(tmp_path, RUBRIC)
    first, second, third = report["runs"]
    assert first["rubric_recall"] == {"page": [1, 2], "requirement": [2, 2]}
    assert third["rubric_recall"]["page"] == [2, 2]
    assert first["duplicates"] == 1 and first["unsupported_expected"] == ["C2", "C3"]
    assert second["missing_critical"] == ["101.5"]
    assert third["irrelevant_cases"] == ["C2"]
    assert first["not_measured"] == ["rule"]
    assert report["jaccard_n3"] == {"all": [1, 4], "pairs": [[1, 3], [1, 4], [2, 3]]}
    assert (report["tokens"], report["cost_usd"], report["seconds"]) == (120, 0.75, 181.5)
    assert report["browser_calls"] == 0 and report["production_lines"] > 0


@pytest.mark.parametrize("problem", ["missing", "interrupted", "no plan", "two plans"])
def test_an_unfinished_run_keeps_its_denominator_and_withholds_repeat_scores(
    tmp_path: Path, problem: str
) -> None:
    from qa_cases import score_plans

    frozen(tmp_path)
    plan = HEADER + row("C1", "User this run", "Save 10 then reload", "10 remains")
    session_files(tmp_path, 1, plan)
    session_files(tmp_path, 2, plan)
    if problem != "missing":
        session_files(
            tmp_path,
            3,
            None if problem == "no plan" else plan,
            complete=problem != "interrupted",
            cost=None if problem == "interrupted" else 0.25,
        )
    if problem == "two plans":
        (tmp_path / "0-3/plans/other.md").write_text(plan)
    report = score_plans(tmp_path, RUBRIC)
    assert report["runs"][2]["rubric_recall"]["requirement"] == [0, 2]
    assert report["runs"][2]["status"] != "complete"
    assert report["jaccard_n3"] == "not available. 2 of 3 runs finished with one plan."
    unknown = problem in ("missing", "interrupted")
    assert report["cost_usd"] == (None if unknown else 0.75)
    assert report["known_cost_usd"] == (0.5 if unknown else 0.75)


def test_repeat_scores_need_the_saved_ledger_of_every_run(tmp_path: Path) -> None:
    from qa_cases import score_plans

    frozen(tmp_path)
    plan = HEADER + row("C1", "User this run", "Save 10 then reload", "10 remains")
    for attempt, covered in enumerate(("a", "a", None), 1):
        session_files(tmp_path, attempt, plan, covered)
    report = score_plans(tmp_path, RUBRIC)
    assert [run["status"] for run in report["runs"]] == ["complete"] * 3
    assert report["jaccard_n3"] == "not available. 2 of 3 runs kept a readable .plan.json file."


def test_scoring_rejects_a_session_with_other_inputs(tmp_path: Path) -> None:
    from qa_cases import score_plans

    frozen(tmp_path)
    session_files(tmp_path, 1, HEADER, revision="other")
    with pytest.raises(ValueError, match="session inputs"):
        score_plans(tmp_path, RUBRIC)


def test_fake_generation_session_is_accounted_and_scored(tmp_path: Path) -> None:
    from qa_cases import score_plans
    from qa_live import TOKENS, fixture_revision, session
    from qa_site import Job, freeze_job

    site, app = tmp_path / "site", tmp_path / "app"
    site.mkdir()
    (site / "index.html").write_text("<head></head>")
    (app / ".dokimos/plans").mkdir(parents=True)
    revision = fixture_revision(site)
    out = tmp_path / "out"
    out.mkdir()
    job = Job("generate-smoke FLEET-101", "", "Administrator")
    freeze_job(out, job, revision=revision, build="v1", ticket="Title", plan="")
    plan = HEADER + row("C1", "User this run", "Save 10 then reload", "10 remains")

    def host(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        assert args[args.index("-p") + 1] == "/dokimos:generate-smoke FLEET-101"
        assert not any(secret in " ".join(args) for secret in ("qa_rubric", "101.2", "rubric"))
        (app / ".dokimos/plans/fleet-101.md").write_text(plan)
        (app / ".dokimos/plans/fleet-101.plan.json").write_text(ledger("fleet-101", "a"))
        result: dict[str, object] = dict(
            type="result", total_cost_usd=0.5, is_error=False, num_turns=2, result="Saved"
        )
        result["usage"] = dict.fromkeys(TOKENS, 5)
        kwargs["stdout"].write(json.dumps(result).encode())
        return subprocess.CompletedProcess(args, 0)

    for attempt in range(1, job.attempts + 1):
        folder = out / f"0-{attempt}"
        folder.mkdir()
        session(
            app,
            tmp_path / "plugin",
            {"PATH": ""},
            job.command,
            10,
            folder,
            tmp_path,
            site=site,
            revision=revision,
            run=host,
            clock=iter([1.0, 3.0]).__next__,
        )
        (app / ".dokimos/plans").rename(folder / "plans")
        (app / ".dokimos/plans").mkdir()
    report = score_plans(out, RUBRIC)
    assert [run["status"] for run in report["runs"]] == ["complete"] * 3
    assert report["jaccard_n3"]["all"] == [1, 1]
    assert (report["tokens"], report["cost_usd"], report["seconds"]) == (60, 1.5, 6.0)


def test_live_planning_needs_a_budget_and_a_known_job(tmp_path: Path) -> None:
    import sys

    for extra, message in (
        (["--job", "generate-smoke FLEET-101"], b"--budget"),
        (["--budget", "1", "--job", "test FLEET-101"], b"planning job"),
        (["--budget", "1", "--job", "generate-smoke FLEET-999"], b"planning job"),
    ):
        proc = subprocess.run(  # noqa: S603 - invalid CLI inputs only
            [sys.executable, "tests/qa.py", "live", str(tmp_path / "out"), *extra],
            capture_output=True,
            timeout=30,
        )
        assert proc.returncode == 2 and message in proc.stderr
    assert not (tmp_path / "out").exists()
