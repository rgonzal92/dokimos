"""`dokimos plans` from a real saved map to a recorded run, through the command line and its private files."""

import json
import os
import re
import signal
import stat
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from typing import Any

import msgspec
import pytest

from dokimos.codemap import pwtest
from dokimos.codemap.sync import sync_repos
from dokimos.core.config import load_config
from dokimos.core.plan import Citation
from dokimos.core.report import DEFAULT_ENV, load_run
from dokimos.store import db
from dokimos.store.codemap_store import read_inventory
from dokimos.surface.cli import main
from recorded_checks import clock, run_check
from sample_code import command_reads, fixture_git
from test_inventory import CHECKOUT, shop

PLANS = Path(".dokimos/plans")
PLAN = PLANS / "pay.plan.json"
NOTE = PLANS / "pay.md"
REST = [{"disposition": "uncovered", "reason": "Outside this ticket"}]
TICKET = "PROJ-7\nPay for a basket\n\nAcceptance Criteria:\n1. A clerk can pay on /checkout\n"
# Ends the process without cleanup at the first file event whose arguments name `target`.
CRASH = """import os, sys
event, target = sys.argv[1:3]
creating = False
def created(frame, event, fn):
    if creating and event == "c_return" and fn is os.open:
        os._exit(9)
def stop(name, args):
    global creating
    if event == "created" and name == "open" and args[2] & os.O_EXCL and str(args[0]).endswith(target):
        creating = True
    if name == event and (args[1] == target if event == "os.rename" else target in " ".join(map(str, args))):
        os._exit(9)
sys.addaudithook(stop)
from dokimos.surface.cli import main
if event == "created":
    sys.setprofile(created)
if event == "short":
    import resource, signal
    signal.signal(signal.SIGXFSZ, signal.SIG_DFL)
    resource.setrlimit(resource.RLIMIT_FSIZE, (20, 20))
sys.exit(main(argv=sys.argv[3:]))
"""


@pytest.fixture(autouse=True)
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    shop(tmp_path)
    monkeypatch.chdir(tmp_path)
    Path("ticket.md").write_text(TICKET)


def plans(capsys: pytest.CaptureFixture[str], *args: str, code: int = 0) -> str:
    capsys.readouterr()
    status = main(argv=["plans", *args])
    out, err = capsys.readouterr()
    assert status == code, out + err
    assert "Traceback" not in err
    return out + err


def ledger() -> dict[str, Any]:
    found: dict[str, Any] = json.loads(PLAN.read_text())
    return found


def ids(text: str) -> list[str]:
    found = [row["id"] for row in ledger()["obligations"] if text in row["text"] and "parent" not in row]
    assert found, text
    return found


def case(name: str, *links: str, **changes: Any) -> dict[str, Any]:
    return {
        "id": name,
        "obligation_ids": links,
        "status": "PLANNED",
        "intent": "CHECK BEHAVIOR",
        "priority": "P1",
        "source": "User this run",
        "pages": ["/checkout"],
        "steps": f"Open /checkout for {name}",
        "expected": f"{name} is shown",
    } | changes


def save(capsys: pytest.CaptureFixture[str], code: int = 0, **update: Any) -> str:
    return plans(capsys, "save", "pay", "--record", json.dumps(update), code=code)


def drafted(capsys: pytest.CaptureFixture[str], count: int = 2) -> None:
    """A final plan with `count` cases for `count` claims."""
    plans(capsys, "seed", "/checkout", "--name", "pay")
    claims = [{"id": f"R{i}", "text": f"Claim {i}", "origin": "jira"} for i in range(1, count + 1)]
    save(capsys, obligations=claims, cases=[case(f"C{i}", f"R{i}") for i in range(1, count + 1)])
    save(capsys, rest=REST, final=True)


def finish(
    run: str,
    name: str,
    verdict: str = "match",
    *,
    first: int = 1,
    attempt: int = 1,
    rule: str = "Current",
    expected: str = "total",
    source: str = "user",
    route: str = "/checkout",
) -> str:
    """Record one real browser result for this case in the run."""

    def record(**event: Any) -> None:
        assert main(argv=["report", run, "--record", json.dumps(event)]) == 0

    record(
        kind="decision",
        case=name,
        attempt=attempt,
        note="Read the total",
        rule=rule,
        expected=expected,
        source=source,
        authorized=True,
        verified=True,
    )
    record(kind="batch", case=name, attempt=attempt, revision="r1", record=name)
    line = Path(f".dokimos/runs/{run}/report.jsonl").read_text().splitlines()[-1]
    batch: str = json.loads(line)[1]["batch"]
    env = msgspec.structs.replace(clock(db.now_ms(), first), build=DEFAULT_ENV.build)
    run_check(batch, name, route, env, error=None if verdict == "match" else "check_failed")
    record(
        kind="assessment",
        case=name,
        attempt=attempt,
        batch=batch,
        actual="seen",
        conclusion=verdict,
        decisive=True,
    )
    return batch


def crash(event: str, target: str, *args: str) -> None:
    command = [sys.executable, "-B", "-c", CRASH, event, target, "plans", *args]
    result = subprocess.run(command, capture_output=True, text=True, timeout=30)  # noqa: S603 - this interpreter
    expected = -signal.SIGXFSZ if event == "short" else 9
    assert result.returncode == expected, result.stdout + result.stderr


def test_ticket_pass_keeps_candidate_rules_visible_without_grading_them(
    capsys: pytest.CaptureFixture[str],
) -> None:
    Path("ticket.md").write_text("PROJ-7\nPay for a basket on /checkout\n")
    plans(capsys, "seed", "PROJ-7", "--paste", "@ticket.md", "--name", "pay")
    candidate = ids("seats max 8")[0]
    save(
        capsys,
        obligations=[{"id": "AC1", "text": "The total is visible", "origin": "jira"}],
        cases=[
            case("C1", "AC1", intent="REPRODUCE", priority="P3"),
            case("C2", candidate, status="UNCONFIRMED", source="web:Checkout.tsx:9"),
        ],
        rest=REST,
        gaps=[{"text": row["text"], "advisory": "mapping"} for row in ledger()["gaps"]],
        final=True,
    )
    started = plans(capsys, "start", "pay", "--run", "whole", "--command", "test")
    assert '"advisories":' in started and '"lead"' in started
    finish("whole", "C1")
    capsys.readouterr()
    assert main(argv=["report", "whole"]) == 0
    report = capsys.readouterr().out
    assert "Ticket verdict PASS" in report and "C1 PASS REPRODUCE" in report, report
    assert "C2 Candidate Rule" in report and "C2 PASS" not in report


@pytest.mark.parametrize("count", [0, 1, 2])
def test_browser_verdict_keeps_settled_claims_visible(capsys: pytest.CaptureFixture[str], count: int) -> None:
    plans(capsys, "seed", "PROJ-7", "--paste", "@ticket.md", "--name", "pay")
    outside = [{"id": f"X{i}", "origin": "jira", "text": f"Load {i}", "page": "/api"} for i in range(count)]
    save(
        capsys,
        obligations=[
            {"id": "AC1", "origin": "jira", "text": "Checkout opens"},
            {"id": "OLD", "origin": "jira", "text": "Legacy orders", "page": "/old"},
            *outside,
        ],
        dispositions=[
            {"ids": ["OLD"], "disposition": "excluded", "reason": "Retired"},
            *(
                {"ids": [row["id"]], "disposition": "outside_browser", "outside": "API", "reason": "Bulk"}
                for row in outside
            ),
        ],
        cases=[case("C1", "AC1")],
        rest=REST,
        gaps=[{"text": row["text"], "advisory": "mapping"} for row in ledger()["gaps"]],
        final=True,
    )
    plans(capsys, "start", "pay", "--run", "whole", "--command", "test")
    finish("whole", "C1")
    capsys.readouterr()
    assert main(argv=["report", "whole"]) == 0
    report = capsys.readouterr().out
    detail = ["", " · 1 outside-browser check remaining", " · 2 outside-browser checks remaining"][count]
    assert f"Ticket verdict PASS{detail} · Application" in report, report
    assert "Exclusions" in report and "Legacy orders" in report and "Retired" in report
    if count:
        assert "Outside-Browser Checks" in report and "Bulk" in report and "API" in report
        assert all(row["text"] in report for row in outside)


def test_a_plan_goes_from_the_map_to_a_recorded_run(capsys: pytest.CaptureFixture[str]) -> None:
    shown = plans(capsys, "seed", "PROJ-7", "--paste", "@ticket.md", "--name", "pay")
    assert ".dokimos/plans/pay.plan.json" in shown and "unknown" in shown
    saved = ledger()
    assert (saved["ticket"], saved["schema_version"]) == ("PROJ-7", 1)
    seats, limit = ids("seats max 8")[0], ids("total > 5000")[0]
    assert "2 Obligations have no decision" not in save(capsys, cases=[case("C1", seats)])
    assert "have no decision" in save(capsys, final=True, code=1)
    waiting = case("C2", limit, status="UNCONFIRMED", source="web:Checkout.tsx:9")
    assert "final" in save(capsys, cases=[waiting], rest=REST, final=True)
    answer = [{"id": "C2", "source": "yes, refuse it", "expected": "An error is shown"}]
    assert plans(capsys, "confirm", "pay", "--record", json.dumps(answer)) == "Confirmed 1 case: C2.\n"
    assert "UNCONFIRMED" in plans(capsys, "confirm", "pay", "--record", json.dumps(answer), code=1)

    before = PLAN.read_bytes()
    start = plans(capsys, "start", "pay", "--emit-only", "--batch-size", "1")
    body = json.loads(re.sub(r"</?untrusted_evidence>", "", start))
    assert (body["kind"], body["selected"]) == ("start", ["C1"]) and PLAN.read_bytes() == before
    assert not Path(".dokimos/runs").exists()
    assert main(argv=["report", "by-hand", "--record", json.dumps(body)]) == 0
    assert main(argv=["report", "by-hand", "--finish"]) == 0

    started = plans(capsys, "start", "pay", "--run", "first", "--batch-size", "1")
    header, fence, *body_lines = started.splitlines()
    assert header == "Started first with 1 selected case and linked it to plan pay."
    assert fence == "<untrusted_evidence>"
    handoff = json.loads("\n".join(line for line in body_lines if line != "</untrusted_evidence>"))
    assert handoff["started_ms"] == load_run("first").start.started_ms and handoff["started_ms"] > 0
    assert "Open /checkout for C1" in started and ledger()["run_ids"] == ["first"]
    finish("first", "C1")
    second = plans(capsys, "start", "pay", "--run", "second", "--next-batch")
    assert "Open /checkout for C1" not in second and ledger()["run_ids"] == ["first", "second"]
    note = NOTE.read_text()
    assert "Runs: first, second" in note and "## Latest batch\n- Selected: C2\n" in note
    for path in (PLAN, NOTE):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(PLANS.stat().st_mode) == 0o700
    assert sorted(p.name for p in PLANS.iterdir()) == ["pay.md", "pay.plan.json"]
    assert plans(capsys).strip() == ".dokimos/plans/pay.md"


def test_confirmation_requires_steps_and_leaves_both_files_unchanged_on_refusal(
    capsys: pytest.CaptureFixture[str],
) -> None:
    drafted(capsys)
    cases = [case("C1", "R1", status="UNCONFIRMED"), case("C2", "R2", status="UNCONFIRMED", steps=" ")]
    save(capsys, cases=cases)
    before = PLAN.read_bytes(), NOTE.read_bytes()
    answers = [{"id": c["id"], "source": "yes", "expected": c["expected"]} for c in cases]
    error = plans(capsys, "confirm", "pay", "--record", json.dumps(answers), code=1)
    assert "steps" in error and (PLAN.read_bytes(), NOTE.read_bytes()) == before
    save(capsys, cases=[cases[1] | {"steps": "Open the form"}])
    plans(capsys, "confirm", "pay", "--record", json.dumps(answers))
    assert [c["status"] for c in ledger()["cases"]] == ["PLANNED", "PLANNED"]


def test_explicit_blocked_case_refuses_the_request_without_starting_a_run(
    capsys: pytest.CaptureFixture[str],
) -> None:
    drafted(capsys)
    save(capsys, cases=[case("C2", "R2", status="BLOCKED", reason="No admin account")])
    before = PLAN.read_bytes(), NOTE.read_bytes()
    error = plans(capsys, "start", "pay", "--run", "one", "--cases", "C1", "C2", code=1)
    assert "C2 is BLOCKED: No admin account" in error
    assert (PLAN.read_bytes(), NOTE.read_bytes()) == before and not Path(".dokimos/runs").exists()
    available = plans(capsys, "start", "pay", "--emit-only", "--cases", "C1")
    assert json.loads(available.splitlines()[1])["selected"] == ["C1"]


def test_next_batch_skips_only_a_live_pass_or_fail_of_the_present_case(
    capsys: pytest.CaptureFixture[str],
) -> None:
    drafted(capsys, 4)
    plans(capsys, "start", "pay", "--run", "one")
    finish("one", "C1")
    finish("one", "C2", "contradiction", first=2)
    finish("one", "C3", "uncertain", first=3)
    assert main(argv=["report", "one", "--finish"]) == 0

    def upcoming(*args: str) -> list[str]:
        text = plans(capsys, "start", "pay", "--emit-only", *args)
        found: list[str] = json.loads(text.split("\n")[1])["selected"]
        return found

    assert upcoming("--next-batch") == ["C3", "C4"]
    assert upcoming() == ["C1", "C2", "C3", "C4"]
    save(capsys, cases=[case("C1", "R1", expected="A new total")])
    assert upcoming("--next-batch") == ["C1", "C3", "C4"]
    assert upcoming("--next-batch", "--prior-runs", "one") == ["C1", "C3", "C4"]
    data = ledger()
    data["run_ids"] = []
    PLAN.write_text(json.dumps(data))
    assert upcoming("--next-batch") == ["C1", "C2", "C3", "C4"]
    assert upcoming("--prior-runs", "one") == ["C1", "C3", "C4"]
    save(capsys, cases=[case("C2", "R2", pages=["/basket"])])
    assert upcoming("--prior-runs", "one") == ["C1", "C2", "C3", "C4"]
    assert "prior-runs" in plans(capsys, "start", "pay", "--emit-only", "--prior-runs", "absent", code=1)


def test_retry_cannot_erase_a_failure_when_its_screenshot_is_damaged(
    capsys: pytest.CaptureFixture[str],
) -> None:
    drafted(capsys)
    plans(capsys, "start", "pay", "--run", "one")
    finish("one", "C1", "contradiction")
    (image,) = Path(".dokimos/runs/one").glob("*.png")
    original = image.read_bytes()
    finish("one", "C1", first=2, attempt=2)
    assert main(argv=["report", "one", "--finish"]) == 0
    assert load_run("one").verdict("C1") == "FAIL"
    image.write_bytes(original[:-1])
    assert main(argv=["report", "one"]) == 0
    assert "## C1 BLOCKED" in capsys.readouterr().out
    assert '"selected":["C1","C2"]' in plans(capsys, "start", "pay", "--emit-only", "--next-batch")
    image.write_bytes(original)
    assert load_run("one").verdict("C1") == "FAIL"


def test_damaged_screenshot_returns_a_case_to_the_next_batch(capsys: pytest.CaptureFixture[str]) -> None:
    drafted(capsys)
    plans(capsys, "start", "pay", "--run", "one")
    finish("one", "C1")
    assert main(argv=["report", "one", "--finish"]) == 0
    preview = "start", "pay", "--emit-only", "--next-batch"
    assert '"selected":["C2"]' in plans(capsys, *preview)
    (image,) = Path(".dokimos/runs/one").glob("*.png")
    image.write_bytes(b"x")
    assert '"selected":["C1","C2"]' in plans(capsys, *preview)
    assert main(argv=["report", "one"]) == 0
    report = capsys.readouterr().out
    assert "C1 BLOCKED" in report and "Screenshot unavailable" in report


CLAIM = {"id": "R1", "text": "Claim 1", "origin": "jira"}


@pytest.mark.parametrize(
    ("change", "again"),
    [
        ({"obligations": [CLAIM | {"text": "Claim 1 for clerks only"}]}, True),
        ({"cases": [case("C1", "R1", "R2")]}, True),
        ({"cases": [case("C1", "R1", steps="Open /checkout as a guest")]}, True),
        ({"cases": [case("C1", "R1", priority="P0", category="Core", source="User again")]}, False),
        ({"obligations": [CLAIM | {"source": "PROJ-7 criterion 1"}], "notes": ["Seen"]}, False),
    ],
)
def test_a_passed_case_runs_again_once_its_meaning_changes(
    change: dict[str, Any], again: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    drafted(capsys)
    plans(capsys, "start", "pay", "--run", "one")
    finish("one", "C1")
    save(capsys, **change)
    for prior in ((), ("--prior-runs", "one")):
        shown = plans(capsys, "start", "pay", "--emit-only", "--next-batch", *prior)
        assert ('"selected":["C1","C2"]' in shown) == again, shown


PAGE_MOVES = [("/checkout", "/basket"), ("/step/1", "/step/2"), ("/step/:id", "/step/:id?")]


@pytest.mark.parametrize(("old", "new"), PAGE_MOVES)
def test_a_linked_case_must_cover_the_claims_new_page(
    capsys: pytest.CaptureFixture[str], old: str, new: str
) -> None:
    plans(capsys, "seed", "/checkout", "--name", "pay")
    first = CLAIM | {"page": old}
    save(capsys, obligations=[first], cases=[case("C1", "R1", pages=[old])], rest=REST, final=True)
    moved = [CLAIM | {"page": new}]
    error = save(capsys, obligations=moved, code=1)
    assert "C1" in error and "R1" in error and "Page" in error
    shown = plans(capsys, "start", "pay", "--emit-only")
    assert json.loads(shown.splitlines()[1])["pages"] == [old]
    updated = case("C1", "R1", pages=[new], steps="Read the new Page")
    assert "covered 1" in save(capsys, obligations=moved, cases=[updated])


@pytest.mark.parametrize("manual", [False, True])
@pytest.mark.parametrize(("old", "new"), PAGE_MOVES)
def test_resume_rechecks_only_the_claim_that_moved_between_pages(
    capsys: pytest.CaptureFixture[str], manual: bool, old: str, new: str
) -> None:
    plans(capsys, "seed", "/checkout", "--name", "pay")
    first = CLAIM | {"page": old}
    second = first | {"id": "R2", "text": "Claim 2", "page": "/orders/:id"}
    cases = [case("C1", "R1", pages=[old, new]), case("C2", "R2", pages=["/orders/:id"])]
    save(capsys, obligations=[first, second], cases=cases, rest=REST, final=True)
    if manual:
        start = plans(capsys, "start", "pay", "--emit-only").splitlines()[1]
        assert main(argv=["report", "one", "--record", start]) == 0
    else:
        plans(capsys, "start", "pay", "--run", "one")
    finish("one", "C1", route=old)
    finish("one", "C2", first=2, route="/orders/:id")
    save(capsys, obligations=[first | {"page": new}, second | {"page": "/orders/:order/"}])
    source = ("--prior-runs", "one") if manual else ("--next-batch",)
    shown = plans(capsys, "start", "pay", "--emit-only", *source)
    assert json.loads(shown.splitlines()[1])["selected"] == ["C1"]


def test_external_runs_share_one_scan_until_all_links_are_found(capsys: pytest.CaptureFixture[str]) -> None:
    drafted(capsys, count=3)
    for run, case_id in (("one", "C1"), ("two", "C2")):
        plans(capsys, "start", "pay", "--run", run, "--cases", case_id)
        finish(run, case_id)
        assert main(argv=["report", run, "--finish"]) == 0
    for name in ("other", "unused"):
        path = PLANS / f"{name}.plan.json"
        path.write_text(json.dumps(ledger() | {"run_ids": []}))
        path.chmod(0o600)
    shown, reads = command_reads(
        ".plan.json", "plans", "start", "other", "--emit-only", "--prior-runs", "one", "two"
    )
    assert '"selected":["C3"]' in shown
    assert reads == ["other.plan.json", "pay.plan.json"]


def test_manual_runs_resume_without_reading_unrelated_plans(capsys: pytest.CaptureFixture[str]) -> None:
    drafted(capsys)
    start = plans(capsys, "start", "pay", "--emit-only").splitlines()[1]
    runs = [f"manual{i}" for i in range(10)]
    for run in runs:
        assert main(argv=["report", run, "--record", start]) == 0
        finish(run, "C1")
        assert main(argv=["report", run, "--finish"]) == 0
    data = PLAN.read_bytes()
    for i in range(99):
        path = PLANS / f"unused{i}.plan.json"
        path.write_bytes(data)
        path.chmod(0o600)
    shown, reads = command_reads(".plan.json", "plans", "start", "pay", "--emit-only", "--prior-runs", *runs)
    assert '"selected":["C2"]' in shown
    assert reads == ["pay.plan.json"]


def test_prior_runs_of_another_plan_count_only_the_same_case(capsys: pytest.CaptureFixture[str]) -> None:
    drafted(capsys)
    plans(capsys, "start", "pay", "--run", "one")
    finish("one", "C1")
    finish("one", "C2", first=2)
    assert main(argv=["report", "one", "--finish"]) == 0
    plans(capsys, "seed", "/checkout", "--name", "other")
    claims = [{"id": f"R{i}", "text": f"Claim {i}", "origin": "jira"} for i in (1, 2, 3)]
    cases = [case("C1", "R1", steps="Refuse an expired card"), case("C2", "R2"), case("C3", "R3")]
    update = {"obligations": claims, "cases": cases, "rest": REST, "final": True}
    plans(capsys, "save", "other", "--record", json.dumps(update))
    shown = plans(capsys, "start", "other", "--emit-only", "--prior-runs", "one")
    assert '"selected":["C1","C3"]' in shown


def proof_plan(capsys: pytest.CaptureFixture[str], name: str, **fields: str) -> None:
    plans(capsys, "seed", "/checkout", "--name", name)
    claims = [CLAIM, CLAIM | {"id": "R2", "text": "Claim 2"}]
    cases = [case("C1", "R1", **fields), case("C2", "R2")]
    update = {"obligations": claims, "cases": cases, "rest": REST, "final": True}
    plans(capsys, "save", name, "--record", json.dumps(update))


DIFFERENT_CASES = [{"proof": "Screenshot"}, {"proof": "Verify PDF", "steps": "Try refund"}]


@pytest.mark.parametrize("taken", [False, True])
@pytest.mark.parametrize("other", [*DIFFERENT_CASES, {"proof": "Verify PDF"}])
def test_an_interrupted_start_never_counts_another_plans_run(
    capsys: pytest.CaptureFixture[str], taken: bool, other: dict[str, str]
) -> None:
    proof_plan(capsys, "pay", proof="Verify PDF")
    proof_plan(capsys, "other", **other)

    def interrupt() -> None:
        crash("os.rename", "pay.md", "start", "pay", "--run", "one")
        plans(capsys)

    if not taken:
        interrupt()
    plans(capsys, "start", "other", "--run", "one")
    finish("one", "C1")
    if taken:
        interrupt()
    for name, remaining in (("pay", ["C1", "C2"]), ("other", ["C2"])):
        for source in (("--next-batch",), ("--prior-runs", "one")):
            shown = plans(capsys, "start", name, "--emit-only", *source)
            assert json.loads(shown.splitlines()[1])["selected"] == remaining


def test_the_real_start_after_a_crash_counts_against_the_updated_plan(
    capsys: pytest.CaptureFixture[str],
) -> None:
    drafted(capsys)
    crash("os.rename", "pay.md", "start", "pay", "--run", "one")
    save(capsys, cases=[case("C1", "R1", proof="Verify PDF")])
    plans(capsys, "start", "pay", "--run", "one")
    finish("one", "C1")
    shown = plans(capsys, "start", "pay", "--emit-only", "--next-batch")
    assert json.loads(shown.splitlines()[1])["selected"] == ["C2"]


def test_an_external_run_finds_its_plan_past_an_interrupted_start(capsys: pytest.CaptureFixture[str]) -> None:
    proof_plan(capsys, "pay", proof="Verify PDF")
    proof_plan(capsys, "shop", proof="Screenshot")
    crash("os.rename", "pay.md", "start", "pay", "--run", "one")
    plans(capsys, "start", "shop", "--run", "one")
    finish("one", "C1")
    proof_plan(capsys, "third", proof="Screenshot")
    shown = plans(capsys, "start", "third", "--emit-only", "--prior-runs", "one")
    assert json.loads(shown.splitlines()[1])["selected"] == ["C2"]


@pytest.mark.parametrize("interrupted", [False, True])
@pytest.mark.parametrize("other", DIFFERENT_CASES)
def test_a_manual_run_must_match_steps_and_required_proof(
    capsys: pytest.CaptureFixture[str], other: dict[str, str], interrupted: bool
) -> None:
    proof_plan(capsys, "pay", proof="Verify PDF")
    proof_plan(capsys, "other", **other)
    if interrupted:
        crash("os.rename", "pay.md", "start", "pay", "--run", "one")
        plans(capsys)
    start = plans(capsys, "start", "other", "--emit-only").splitlines()[1]
    assert main(argv=["report", "one", "--record", start]) == 0
    finish("one", "C1")
    for name, remaining in (("pay", ["C1", "C2"]), ("other", ["C2"])):
        shown = plans(capsys, "start", name, "--emit-only", "--prior-runs", "one")
        assert json.loads(shown.splitlines()[1])["selected"] == remaining


def test_a_journal_without_case_digests_stays_readable_but_cannot_settle_a_case(
    capsys: pytest.CaptureFixture[str],
) -> None:
    proof_plan(capsys, "pay", proof="Verify PDF")
    start = json.loads(plans(capsys, "start", "pay", "--emit-only").splitlines()[1])
    for entry in start["cases"]:
        del entry["plan_digest"]
    assert main(argv=["report", "legacy", "--record", json.dumps(start)]) == 0
    finish("legacy", "C1")
    assert main(argv=["report", "legacy"]) == 0
    assert "C1 PASS" in capsys.readouterr().out
    shown = plans(capsys, "start", "pay", "--emit-only", "--prior-runs", "legacy")
    assert json.loads(shown.splitlines()[1])["selected"] == ["C1", "C2"]


@pytest.mark.parametrize("field", ["plan_link", "plan_digest"])
def test_manual_runs_refuse_private_links_and_invalid_case_digests(
    capsys: pytest.CaptureFixture[str], field: str
) -> None:
    drafted(capsys)
    start = json.loads(plans(capsys, "start", "pay", "--emit-only").splitlines()[1])
    if field == "plan_link":
        start[field] = "a" * 32
    else:
        start["cases"][0][field] = "b" * 33
    assert main(argv=["report", "one", "--record", json.dumps(start)]) == 1
    assert field in capsys.readouterr().err


@pytest.mark.parametrize("overflow", [False, True])
def test_a_run_recorded_by_hand_counts_until_its_case_is_edited(
    capsys: pytest.CaptureFixture[str], overflow: bool
) -> None:
    drafted(capsys)
    start = plans(capsys, "start", "pay", "--emit-only")
    body = re.sub(r"</?untrusted_evidence>", "", start)
    assert main(argv=["report", "by-hand", "--record", body.strip()]) == 0
    finish("by-hand", "C1")
    if overflow:
        for i in range(4096):
            (PLANS / str(i)).touch()
        error = plans(capsys, "start", "pay", "--emit-only", "--prior-runs", "by-hand", code=1)
        assert "4096" in error
        return
    assert '"selected":["C2"]' in plans(capsys, "start", "pay", "--emit-only", "--prior-runs", "by-hand")
    save(capsys, cases=[case("C1", "R1", steps="Open /checkout as a guest")])
    shown = plans(capsys, "start", "pay", "--emit-only", "--prior-runs", "by-hand")
    assert '"selected":["C1","C2"]' in shown


def test_a_case_that_returns_under_an_old_id_starts_again(capsys: pytest.CaptureFixture[str]) -> None:
    drafted(capsys)
    start = plans(capsys, "start", "pay", "--emit-only")
    body = re.sub(r"</?untrusted_evidence>", "", start)
    assert main(argv=["report", "by-hand", "--record", body.strip()]) == 0
    finish("by-hand", "C2")
    twin = {k: v for k, v in case("C1", "R1").items() if k != "id"}
    waits = {"ids": ["R2"], "disposition": "uncovered", "reason": "Later"}
    save(capsys, cases=[{"id": "C2", **twin}], dispositions=[waits])
    assert [c["id"] for c in ledger()["cases"]] == ["C1"]
    save(capsys, cases=[case("C2", "R2", steps="Open /checkout as a guest")])
    shown = plans(capsys, "start", "pay", "--emit-only", "--prior-runs", "by-hand")
    assert '"selected":["C1","C2"]' in shown


def test_a_batch_id_names_the_run_and_the_plan_behind_it(capsys: pytest.CaptureFixture[str]) -> None:
    drafted(capsys)
    plans(capsys, "start", "pay", "--run", "one")
    batch = finish("one", "C1")
    plans(capsys, "seed", "/checkout", "--name", "other")
    claims = [{"id": f"R{i}", "text": f"Claim {i}", "origin": "jira"} for i in (1, 2)]
    cases = [case("C1", "R1", steps="Refuse an expired card"), case("C2", "R2")]
    update = {"obligations": claims, "cases": cases, "rest": REST, "final": True}
    plans(capsys, "save", "other", "--record", json.dumps(update))
    data = json.loads((PLANS / "other.plan.json").read_text())
    (PLANS / "other.plan.json").write_text(json.dumps(data | {"created_ms": 0}))
    assert '"selected":["C1","C2"]' in plans(capsys, "start", "other", "--emit-only", "--prior-runs", batch)
    assert '"selected":["C2"]' in plans(capsys, "start", "pay", "--emit-only", "--prior-runs", batch)


def test_a_run_named_like_a_real_batch_resumes_only_its_own_cases(capsys: pytest.CaptureFixture[str]) -> None:
    proof_plan(capsys, "pay")
    proof_plan(capsys, "other")
    plans(capsys, "start", "pay", "--run", "one")
    batch = finish("one", "C1")
    plans(capsys, "start", "other", "--run", batch)
    for source in (("--next-batch",), ("--prior-runs", batch)):
        shown = plans(capsys, "start", "other", "--emit-only", *source)
        assert json.loads(shown.splitlines()[1])["selected"] == ["C1", "C2"]
    folder = DEFAULT_ENV.runs / batch
    prior = "start", "other", "--emit-only", "--prior-runs", batch
    (folder / "report.jsonl").unlink()
    assert "prior-runs" in plans(capsys, *prior, code=1)
    folder.rename("moved")
    assert "prior-runs" in plans(capsys, *prior, code=1)


def test_a_run_that_cannot_be_read_counts_nothing_and_is_named(capsys: pytest.CaptureFixture[str]) -> None:
    drafted(capsys)
    plans(capsys, "start", "pay", "--run", "one")
    finish("one", "C1")
    with Path(".dokimos/runs/one/report.jsonl").open("a") as stream:
        stream.write('["one",{"kind"')
    shown = plans(capsys, "start", "pay", "--emit-only", "--next-batch")
    assert "Run one" in shown and '"selected":["C1","C2"]' in shown


def test_check_flags_only_cases_whose_rule_changed(capsys: pytest.CaptureFixture[str]) -> None:
    plans(capsys, "seed", "/checkout", "--name", "pay")
    seats, limit = ids("seats max 8")[0], ids("total > 5000")[0]
    save(capsys, cases=[case("C1", seats), case("C2", limit)], rest=REST, final=True)
    before = PLAN.read_bytes()
    Path("web/Checkout.tsx").write_text("// moved\n\n" + CHECKOUT)
    assert "Stale Case" not in plans(capsys, "check", "pay")
    Path("web/Checkout.tsx").write_text(CHECKOUT.replace("max(8)", "max(12)"))
    assert "Stale Case" not in plans(capsys, "check", "pay", "--no-sync")
    shown = plans(capsys, "check", "pay")
    assert "Stale Case C1" in shown and "seats max 12" in shown and "Stale Case C2" not in shown
    assert PLAN.read_bytes() == before


def test_check_needs_the_same_ticket_text(capsys: pytest.CaptureFixture[str]) -> None:
    plans(capsys, "seed", "PROJ-7", "--paste", "@ticket.md", "--name", "pay")
    save(capsys, cases=[case("C1", ids("seats max 8")[0])], rest=REST, final=True)
    assert "pasted ticket" in plans(capsys, "check", "pay", code=1)
    assert "Stale Case" not in plans(capsys, "check", "pay", "--paste", "@ticket.md")
    data = ledger()
    del data["pasted"]
    PLAN.write_text(json.dumps(data))
    shown = plans(capsys, "check", "pay", code=1)
    assert "ticket" in shown and "Stale Case" not in shown


def test_saved_plans_and_notes_are_never_overwritten(capsys: pytest.CaptureFixture[str]) -> None:
    plans(capsys, "--init")
    NOTE.write_text("# My own plan\n")
    assert "name" in plans(capsys, "seed", "/checkout", "--name", "pay", code=1)
    assert NOTE.read_text() == "# My own plan\n" and not PLAN.exists()
    NOTE.rename(PLANS / "own.md")
    plans(capsys, "seed", "/checkout", "--name", "pay")
    first = PLAN.read_bytes()
    assert "name" in plans(capsys, "seed", "/basket", "--name", "pay", code=1)
    assert PLAN.read_bytes() == first
    edited = NOTE.read_text() + "\nMy remark\n"
    NOTE.write_text(edited)
    assert "-edited-" in save(capsys, cases=[case("C1", ids("seats max 8")[0])])
    (copy,) = PLANS.glob("pay-edited-*.md")
    assert copy.read_text() == edited and "| C1 |" in NOTE.read_text()
    save(capsys, notes=["again"])
    assert len(list(PLANS.glob("pay-edited-*.md"))) == 1
    plans(capsys, "seed", "/checkout")
    plans(capsys, "seed", "/checkout")
    assert len(list(PLANS.glob("*.plan.json"))) == 3


def test_a_save_that_is_too_large_leaves_the_edited_note_in_place(
    capsys: pytest.CaptureFixture[str],
) -> None:
    drafted(capsys)
    data = ledger() | {"notes": [""]}
    data["notes"] = ["n" * (8 * 1024 * 1024 - len(json.dumps(data, indent=1)) - 1_000)]
    PLAN.write_text(json.dumps(data, indent=1))
    NOTE.write_text("My remark\n")
    before = PLAN.read_bytes()
    assert "too large" in save(capsys, notes=["x" * 1_990], code=1)
    assert (NOTE.read_text(), PLAN.read_bytes()) == ("My remark\n", before)
    assert sorted(p.name for p in PLANS.iterdir()) == ["pay.md", "pay.plan.json"]


def test_a_path_names_only_its_own_plan(capsys: pytest.CaptureFixture[str]) -> None:
    drafted(capsys)
    before = PLAN.read_bytes()
    plans(capsys, "save", ".dokimos/plans/pay.md.plan.json", "--record", '{"notes":["x"]}', code=1)
    assert PLAN.read_bytes() == before
    for path in (PLAN, NOTE):
        plans(capsys, "save", str(path), "--record", json.dumps({"notes": [path.name]}))
    assert ledger()["notes"] == ["pay.plan.json", "pay.md"]


def test_a_plan_without_a_ledger_points_to_run(capsys: pytest.CaptureFixture[str]) -> None:
    plans(capsys, "--init")
    (PLANS / "old.md").write_text("# Old plan\n")
    for name in ("old", ".dokimos/plans/old.md"):
        shown = plans(capsys, "start", name, "--emit-only", code=1)
        assert "/dokimos:run .dokimos/plans/old.md" in shown and "Coverage Ledger" in shown
    assert plans(capsys, ".dokimos/plans/old.md").strip() == "OK .dokimos/plans/old.md"


@pytest.mark.parametrize("change", ["link", "hardlink", "mode", "damaged", "newer", "folder"])
def test_an_unsafe_or_damaged_ledger_is_refused_untouched(
    change: str, capsys: pytest.CaptureFixture[str]
) -> None:
    drafted(capsys)
    kept = Path("kept.json")
    if change == "link":
        PLAN.rename(kept)
        PLAN.symlink_to(kept.absolute())
    elif change == "hardlink":
        os.link(PLAN, kept)
    elif change == "mode":
        PLAN.chmod(0o644)
    elif change == "damaged":
        PLAN.write_text('{"schema_version":1')
    elif change == "newer":
        PLAN.write_text(PLAN.read_text().replace('"schema_version": 1', '"schema_version": 2'))
    else:
        PLANS.rename("moved")
        PLANS.symlink_to(Path("moved").absolute())
    before = PLAN.read_bytes()
    save(capsys, notes=["x"], code=1)
    plans(capsys, "start", "pay", "--run", "one", code=1)
    assert PLAN.read_bytes() == before and not Path(".dokimos/runs").exists()


def test_a_linked_note_is_never_followed(capsys: pytest.CaptureFixture[str]) -> None:
    drafted(capsys)
    Path("outside.md").write_text("mine\n")
    NOTE.unlink()
    NOTE.symlink_to(Path("outside.md").absolute())
    before = PLAN.read_bytes()
    save(capsys, notes=["x"], code=1)
    assert Path("outside.md").read_text() == "mine\n" and PLAN.read_bytes() == before


def test_two_writers_never_lose_a_save(capsys: pytest.CaptureFixture[str]) -> None:
    import fcntl

    drafted(capsys)
    before = PLAN.read_bytes()
    fd = os.open(PLANS, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH)
        assert "Another" in save(capsys, notes=["x"], code=1)
        plans(capsys, "start", "pay", "--run", "one", code=1)
    finally:
        os.close(fd)
    assert PLAN.read_bytes() == before and not Path(".dokimos/runs").exists()


def interrupted(action: str, target: str, *args: str) -> str:
    fail = """import os, sys
from dokimos.surface.cli import main
targets = sys.argv[1].split(",")
def interrupt(event, args):
    if not targets and sys.argv[1].endswith(",readonly") and event == "os.remove":
        raise OSError("read only")
    if targets == ["journal"] and event == "open" and "report.jsonl" in str(args[0]):
        targets.pop()
        with open(".dokimos/plans/pay.md", "w") as note:
            note.write("while starting")
        raise OSError("disk full")
    if targets == ["stage"]:
        if event == "os.rename" and args[1] != ".dokimos-staging":
            raise AssertionError("published before staging both files")
        if event == "open" and args[2] & os.O_EXCL and str(args[0]).endswith(".note"):
            targets.pop()
            raise OSError("disk full")
    elif event == "os.rename" and targets and targets[0] == "after:" + str(args[1]):
        targets.pop()
    elif event == "os.rename" and targets and args[1] == targets[0]:
        targets.pop(0)
        if targets == ["readonly"]:
            targets.pop()
        raise OSError("disk full")
def stop(frame, event, fn):
    if not targets and event == "c_return" and fn is os.rename:
        sys.setprofile(None)
        raise KeyboardInterrupt
sys.addaudithook(interrupt)
if sys.argv[1].startswith("after:"):
    sys.setprofile(stop)
try:
    status = main(argv=sys.argv[2:])
except KeyboardInterrupt:
    if not sys.argv[1].startswith("after:"):
        raise
    status = 1
else:
    if sys.argv[1].startswith("after:"):
        raise AssertionError("interruption lost")
sys.exit(2 if targets else status)
"""
    command = [sys.executable, "-B", "-c", fail, target, "plans", action, "pay", *args]
    result = subprocess.run(command, capture_output=True, text=True, timeout=30)  # noqa: S603 - this interpreter
    assert result.returncode == 1 and "Traceback" not in result.stderr, result.stdout + result.stderr
    return result.stderr


@pytest.mark.parametrize("cleanup", ["", ",readonly"])
def test_a_failed_recovery_warns_and_keeps_the_previous_files(
    capsys: pytest.CaptureFixture[str], cleanup: str
) -> None:
    drafted(capsys)
    NOTE.write_text("My own line\n")
    before = PLAN.read_bytes()
    error = interrupted("save", "pay.md,pay.plan.json" + cleanup, "--record", '{"notes":["new"]}')
    assert "could not restore" in error
    assert NOTE.read_text() == "My own line\n"
    assert any(path.read_bytes() == before for path in PLANS.iterdir())


@pytest.mark.parametrize(
    "target", ["stage", "pay.plan.json", "pay.md", "after:pay.plan.json", "after:pay.md"]
)
@pytest.mark.parametrize("action", ["save", "confirm", "start"])
def test_a_failed_replacement_keeps_both_plan_files(
    capsys: pytest.CaptureFixture[str], target: str, action: str
) -> None:
    drafted(capsys)
    if action == "confirm":
        save(capsys, cases=[case("C2", "R2", status="UNCONFIRMED", source="web:Checkout.tsx:9")])
    args = {
        "save": ["--record", '{"notes":["new"]}'],
        "confirm": ["--record", '[{"id":"C2","source":"yes","expected":"An error is shown"}]'],
        "start": ["--run", "one"],
    }
    NOTE.write_text("My own line\n")
    before = {path: path.read_bytes() for path in PLANS.iterdir()}
    interrupted(action, target, *args[action])
    assert {path: path.read_bytes() for path in PLANS.iterdir()} == before
    assert not Path(".dokimos/runs/one/report.jsonl").exists()


@pytest.mark.parametrize("target", ["pay.plan.json", "pay.md"])
def test_a_crash_while_saving_keeps_a_whole_plan(target: str, capsys: pytest.CaptureFixture[str]) -> None:
    drafted(capsys)
    old = ledger()
    crash("os.rename", target, "save", "pay", "--record", '{"notes":["kept"]}')
    assert ledger() == old | ({} if target == "pay.plan.json" else {"notes": ["kept"]})
    if NOTE.exists():
        assert ("kept" in NOTE.read_text()) == ("notes" in ledger())
    assert "pay.md" in plans(capsys)
    assert ("kept" in NOTE.read_text()) == (target == "pay.md")
    assert set(PLANS.iterdir()) == {PLAN, NOTE}


@pytest.mark.parametrize(
    ("event", "target"),
    [
        ("created", ".dokimos-staging.tmp"),
        ("short", ".dokimos-staging"),
        ("os.rename", ".dokimos-staging"),
        ("created", ".note"),
        ("os.rename", ".dokimos-save"),
    ],
)
def test_abandoned_drafts_are_removed_without_touching_other_files(
    capsys: pytest.CaptureFixture[str], event: str, target: str
) -> None:
    drafted(capsys)
    NOTE.write_text("my edits\n")
    unrelated = PLANS / ".0123456789abcdef.ledger"
    unrelated.write_bytes(PLAN.read_bytes())
    unrelated.chmod(0o600)
    before = {path: path.read_bytes() for path in PLANS.iterdir()}
    crash(event, target, "save", "pay", "--record", '{"notes":["private"]}')
    if event == "created":
        assert next(PLANS.glob(f"*{target}")).read_bytes() == b""
    if event == "short":
        assert next(PLANS.glob(f"{target}*")).stat().st_size == 20
    assert "pay.md" in plans(capsys)
    assert {path: path.read_bytes() for path in PLANS.iterdir()} == before


def test_abandoned_drafts_can_wait_for_writable_access_and_survive_another_stop(
    capsys: pytest.CaptureFixture[str],
) -> None:
    drafted(capsys)
    ledger_before = PLAN.read_bytes()
    crash("os.rename", ".dokimos-save", "save", "pay", "--record", '{"notes":["private"]}')
    NOTE.write_text("edited during recovery\n")
    before = {path: path.read_bytes() for path in PLANS.iterdir()}
    for args in (("start", "pay", "--emit-only"), ("check", "pay", "--no-sync")):
        assert "dokimos plans" in plans(capsys, *args)
    assert {path: path.read_bytes() for path in PLANS.iterdir()} == before
    crash("os.remove", ".note")
    plans(capsys, "check", "pay")
    assert {path: path.read_bytes() for path in PLANS.iterdir()} == {
        PLAN: ledger_before,
        NOTE: b"edited during recovery\n",
    }


@pytest.mark.parametrize("damage", ["link", "empty", "malformed", "multiple"])
def test_unverified_staging_keeps_all_drafts_for_inspection(
    capsys: pytest.CaptureFixture[str], damage: str
) -> None:
    drafted(capsys)
    crash("os.rename", ".dokimos-save", "save", "pay", "--record", '{"notes":["private"]}')
    if damage == "link":
        (draft,) = PLANS.glob("*.note")
        draft.rename("outside")
        draft.symlink_to(Path("outside").absolute())
    elif damage == "multiple":
        (PLANS / ".dokimos-staging.tmp").touch(mode=0o600)
    else:
        (PLANS / ".dokimos-staging").write_bytes(b"" if damage == "empty" else b"{")
    before = {path: path.read_bytes() for path in PLANS.iterdir()}
    plans(capsys, code=1)
    assert {path: path.read_bytes() for path in PLANS.iterdir()} == before


def test_recovery_can_be_interrupted_and_keeps_both_edits(capsys: pytest.CaptureFixture[str]) -> None:
    drafted(capsys)
    NOTE.write_text("before save\n")
    crash("os.rename", "pay.md", "start", "pay", "--run", "one", "--cases", "C2")
    assert ledger()["run_ids"] == ["one"] and not NOTE.exists()
    NOTE.write_text("after crash\n")
    crash("os.rename", "pay.md")
    assert "OK" in plans(capsys, str(NOTE))
    assert "## Latest batch\n- Selected: C2\n" in NOTE.read_text()
    copies = list(PLANS.glob("pay-edited-*.md"))
    assert sorted(copy.read_text() for copy in copies) == ["after crash\n", "before save\n"]
    assert all(stat.S_IMODE(copy.stat().st_mode) == 0o600 for copy in copies)
    assert not Path(".dokimos/runs/one/report.jsonl").exists()


def test_recovery_before_ledger_replacement_restores_the_edit(capsys: pytest.CaptureFixture[str]) -> None:
    drafted(capsys)
    NOTE.write_text("keep exactly\r\n")
    before = {path: path.read_bytes() for path in PLANS.iterdir()}
    crash("os.rename", "pay.plan.json", "save", "pay", "--record", '{"notes":["lost"]}')
    plans(capsys)
    assert {path: path.read_bytes() for path in PLANS.iterdir()} == before


def test_read_only_commands_report_an_interrupted_confirmation(capsys: pytest.CaptureFixture[str]) -> None:
    drafted(capsys)
    save(capsys, cases=[case("C2", "R2", status="UNCONFIRMED", source="web:Checkout.tsx:9")])
    answer = [{"id": "C2", "source": "yes", "expected": "An error is shown"}]
    crash("os.rename", "pay.md", "confirm", "pay", "--record", json.dumps(answer))
    before = {path: path.read_bytes() for path in PLANS.iterdir()}
    for args in (("start", "pay", "--emit-only"), ("check", "pay", "--no-sync")):
        assert "dokimos plans" in plans(capsys, *args, code=1)
    assert main(argv=["audit", "--detail"]) == 0
    audit = json.loads(capsys.readouterr().out)["plans"]
    assert audit["partial"] and audit["recovery_needed"]
    assert {path: path.read_bytes() for path in PLANS.iterdir()} == before
    plans(capsys, "check", "pay")
    assert "An error is shown" in NOTE.read_text()


@pytest.mark.parametrize("target", ["pay.plan.json", "pay.md"])
def test_an_interrupted_seed_can_be_opened_or_retried(
    target: str, capsys: pytest.CaptureFixture[str]
) -> None:
    crash("os.rename", target, "seed", "/checkout", "--name", "pay")
    assert not NOTE.exists()
    if target == "pay.plan.json":
        plans(capsys, "seed", "/checkout", "--name", "pay")
    else:
        plans(capsys, str(NOTE))
    assert set(PLANS.iterdir()) == {PLAN, NOTE}
    assert ledger()["target"] == "/checkout" and "/checkout" in NOTE.read_text()


@pytest.mark.parametrize("damage", ["link", "changed", "missing", "ledger", "path"])
def test_recovery_refuses_untrusted_files(damage: str, capsys: pytest.CaptureFixture[str]) -> None:
    drafted(capsys)
    crash("os.rename", "pay.md", "save", "pay", "--record", '{"notes":["recover me"]}')
    (draft,) = (p for p in PLANS.iterdir() if p != PLAN and b"recover me" in p.read_bytes())
    if damage == "link":
        draft.rename("outside")
        draft.symlink_to(Path("outside").absolute())
    elif damage == "changed":
        draft.write_text("something else")
    elif damage == "missing":
        draft.unlink()
    elif damage == "path":
        marker = PLANS / ".dokimos-save"
        marker.write_text(json.dumps(json.loads(marker.read_text()) | {"name": "../escape"}))
    else:
        PLAN.write_text("{}")
    before = {path: path.read_bytes() for path in PLANS.iterdir()}
    plans(capsys, code=1)
    assert {path: path.read_bytes() for path in PLANS.iterdir()} == before
    assert not Path(".dokimos/escape.md").exists()
    assert main(argv=["audit", "--detail"]) == 0
    assert json.loads(capsys.readouterr().out)["plans"]["partial"]


def test_rollback_protects_an_edit_during_run_start(capsys: pytest.CaptureFixture[str]) -> None:
    drafted(capsys)
    before = PLAN.read_bytes(), NOTE.read_bytes()
    interrupted("start", "journal", "--run", "one")
    assert (PLAN.read_bytes(), NOTE.read_bytes()) == before
    assert [p.read_text() for p in PLANS.glob("pay-edited-*.md")] == ["while starting"]


def test_retrying_cleanup_keeps_the_batch_when_ledgers_match(capsys: pytest.CaptureFixture[str]) -> None:
    drafted(capsys)
    plans(capsys, "start", "pay", "--run", "one", "--cases", "C2")
    before = {path: path.read_bytes() for path in PLANS.iterdir()}
    crash("os.rename", "pay.plan.json", "save", "pay", "--record", "{}")
    crash("os.remove", ".dokimos-save")
    plans(capsys)
    assert {path: path.read_bytes() for path in PLANS.iterdir()} == before


@pytest.mark.parametrize("missing", [True, False])
def test_recovery_checks_the_original_note_before_restoring_it(
    capsys: pytest.CaptureFixture[str], missing: bool
) -> None:
    drafted(capsys)
    NOTE.write_text("my edits")
    crash("os.rename", "pay.plan.json", "save", "pay", "--record", '{"notes":["new"]}')
    (original,) = (p for p in PLANS.iterdir() if p.read_bytes() == b"my edits")
    if missing:
        original.unlink()
    else:
        original.write_text("changed")
    before = {path: path.read_bytes() for path in PLANS.iterdir()}
    assert "Cannot recover" in plans(capsys, code=1)
    assert {path: path.read_bytes() for path in PLANS.iterdir()} == before


def test_a_crash_before_the_run_is_recorded_loses_neither(capsys: pytest.CaptureFixture[str]) -> None:
    """The link is saved first. A linked run without a journal ran nothing, so no case counts as done."""
    drafted(capsys)
    NOTE.write_text("before publish")
    crash("open", "report.jsonl", "start", "pay", "--run", "one")
    assert ledger()["run_ids"] == ["one"] and not Path(".dokimos/runs/one/report.jsonl").exists()
    waiting = plans(capsys, "start", "pay", "--emit-only", "--next-batch")
    assert '"selected":["C1","C2"]' in waiting and "Run one" in waiting
    assert "dokimos plans" in waiting
    assert main(argv=["audit", "--detail"]) == 0
    assert json.loads(capsys.readouterr().out)["plans"]["recovery_needed"]
    NOTE.write_text("after publish")
    plans(capsys)
    assert NOTE.read_text() == "after publish"
    assert [p.read_text() for p in PLANS.glob("pay-edited-*.md")] == ["before publish"]


def test_a_refused_run_leaves_the_plan_unlinked(capsys: pytest.CaptureFixture[str]) -> None:
    drafted(capsys)
    plans(capsys, "start", "pay", "--run", "one")
    data = PLAN.read_bytes()
    assert "in use" in plans(capsys, "start", "pay", "--run", "one", code=1)
    assert PLAN.read_bytes() == data
    plans(capsys, "seed", "/checkout", "--name", "other")
    update = {"obligations": [{"id": "A1", "text": "Pay", "origin": "ai"}], "cases": [case("C1", "A1")]}
    plans(capsys, "save", "other", "--record", json.dumps(update | {"rest": REST, "final": True}))
    plans(capsys, "start", "other", "--run", "one", code=1)
    assert "run_ids" not in json.loads((PLANS / "other.plan.json").read_text())


def test_a_run_that_fails_before_it_begins_is_not_linked(capsys: pytest.CaptureFixture[str]) -> None:
    drafted(capsys)
    NOTE.write_text(NOTE.read_text() + "My own line\n")
    (PLANS / "pay-edited-mine.md").write_text("kept")
    before = {path.name: path.read_bytes() for path in PLANS.iterdir()}
    Path(".dokimos/runs").mkdir(mode=0o500)
    plans(capsys, "start", "pay", "--run", "one", code=1)
    assert {path.name: path.read_bytes() for path in PLANS.iterdir()} == before


def test_a_handoff_names_a_bounded_list_of_outside_checks(capsys: pytest.CaptureFixture[str]) -> None:
    drafted(capsys)
    claims = [{"id": f"X{i}", "text": f"Load {i}", "origin": "ai"} for i in range(130)]
    outside = {"disposition": "outside_browser", "outside": "manual", "reason": "Needs load"}
    save(capsys, obligations=claims, dispositions=[outside | {"ids": [c["id"] for c in claims]}])
    shown = json.loads(plans(capsys, "start", "pay", "--run", "one").split("\n")[2])
    assert len(shown["outside_browser"]) == 100 and shown["outside_browser_omitted"] == 30


def test_bad_input_is_explained_without_repeating_it(capsys: pytest.CaptureFixture[str]) -> None:
    plans(capsys, "seed", "/checkout", "--name", "pay")
    saved = PLAN.read_bytes(), NOTE.read_bytes()
    key = {"secret - at `$.hunter2": 1}
    forged = {"secret` - at `$.cases[12345].id": 1}
    for action, data, location in (
        ("confirm", [key], "[0]"),
        ("save", key, "the JSON"),
        ("save", forged, "the JSON"),
    ):
        shown = plans(capsys, action, "pay", "--record", json.dumps(data), code=1)
        assert f"at {location}. Use only the documented fields." in shown and "hunter2" not in shown
    assert saved == (PLAN.read_bytes(), NOTE.read_bytes())
    for text in ('{"hunter2":1}', '{"cases":[{"id":"hunter2"}]}', '{"final":"hunter2"}', "hunter2", "[]"):
        shown = plans(capsys, "save", "pay", "--record", text, code=1)
        assert "hunter2" not in shown and "Invalid" in shown
    for name in ("../pay", ".dokimos/config.toml", ".dokimos/plans/sub/pay.md", "absent"):
        plans(capsys, "save", name, "--record", "{}", code=1)
    assert "name" in plans(capsys, "seed", "/checkout", "--name", "../x", code=1)


@pytest.mark.parametrize(
    ("change", "hint"),
    [
        ({"transition": "hunter2"}, "at cases[0].transition. Supply true or false."),
        ({"pages": "hunter2"}, "at cases[0].pages. Supply an array."),
        ({"intent": "hunter2"}, "REPRODUCE, VERIFY FIX, CHECK BEHAVIOR, UNCONFIRMED."),
        ({"hunter2": 1}, "at cases[0]. Use only the documented fields."),
    ],
)
def test_a_wrong_plan_value_names_what_belongs_there(
    capsys: pytest.CaptureFixture[str], change: dict[str, object], hint: str
) -> None:
    plans(capsys, "seed", "/checkout", "--name", "pay")
    case = {"id": "C1", "obligation_ids": ["A"], "status": "PLANNED", "intent": "REPRODUCE", "priority": "P1"}
    shown = plans(capsys, "save", "pay", "--record", json.dumps({"cases": [case | change]}), code=1)
    assert hint in shown and "hunter2" not in shown
    broken = '{"cases":[{"id":1}],"notes":hunter2}'
    assert "at cases[0].id. Supply a string" in plans(capsys, "save", "pay", "--record", broken, code=1)
    ruling = {"dispositions": [{"ids": ["A"], "disposition": "hunter2"}]}
    assert "Supply one of covered," in plans(capsys, "save", "pay", "--record", json.dumps(ruling), code=1)


def specs(count: int) -> dict[str, dict[str, Any]]:
    """Map `count` tests of /checkout and cite the assertion in each."""
    for i in range(count):
        Path(f"specs/pay{i:02}.spec.ts").write_text(
            "test('pays', async ({ page }) => {\n  await page.goto('/checkout')\n"
            "  await expect(page.getByRole('main')).toBeVisible()\n})\n"
        )
    cfg = load_config()
    with closing(db.connect(Path(".dokimos/state.db"))) as conn:
        sync_repos(conn, cfg.repos)
        found = read_inventory(conn, cfg, ["/checkout"])
    tests = [test for page in found.pages for test in page.tests if "pay" in test.file]
    assert len(tests) == count
    return {
        test.file: {
            "page": "web:/checkout",
            "file": test.file,
            "line": 3,
            "revision": test.revision,
            "declaration": test.line,
            "check": "expect(page.getByRole('main')).toBeVisible()",
        }
        for test in tests
    }


def test_automated_needs_the_exact_current_assertion(capsys: pytest.CaptureFixture[str]) -> None:
    (cited,) = specs(1).values()
    plans(capsys, "seed", "/checkout", "--name", "pay")
    seats = ids("seats max 8")[0]
    ruling = {"ids": [seats], "disposition": "automated", "citation": cited | {"line": 2}}
    assert "citation" in save(capsys, dispositions=[ruling], code=1)
    claim = {"id": "A1", "text": "Basket total", "origin": "ai", "page": "/basket"}
    elsewhere = ruling | {"ids": ["A1"], "citation": cited}
    assert "Page" in save(capsys, obligations=[claim], dispositions=[elsewhere], code=1)
    ruling["citation"] = cited
    assert "automated 1" in save(capsys, dispositions=[ruling], rest=REST, final=True)
    assert "citation" not in plans(capsys, "check", "pay")
    Path("specs/pay00.spec.ts").write_text("test('pays', async () => {})\n")
    assert "1 automated" in plans(capsys, "check", "pay")


def test_moving_a_claim_reopens_its_automated_decision(capsys: pytest.CaptureFixture[str]) -> None:
    (cited,) = specs(1).values()
    plans(capsys, "seed", "/checkout", "--name", "pay")
    rule = {"ids": ["R1"], "disposition": "automated", "citation": cited}
    moved = [CLAIM | {"page": "/basket"}]
    save(capsys, obligations=[CLAIM | {"page": "/checkout"}], dispositions=[rule], rest=REST)
    assert "automated 1" in save(capsys, obligations=[CLAIM | {"page": "/checkout/"}])
    assert "automated 0" in save(capsys, obligations=moved)
    assert "R1" in save(capsys, final=True, code=1)
    assert "Page" in save(capsys, dispositions=[rule], code=1)
    save(capsys, obligations=[CLAIM | {"page": "/checkout"}], dispositions=[rule], final=True)
    assert "R1" in save(capsys, obligations=moved, code=1)


def test_an_unopened_citation_is_reported_and_never_verified(capsys: pytest.CaptureFixture[str]) -> None:
    cited = {key: Citation(**value) for key, value in specs(21).items()}
    found = pwtest.verify_citations(Path(".dokimos/state.db"), cited)
    assert sorted(map(str, found.values())) == ["None"] + ["True"] * 20
    plans(capsys, "seed", "/checkout", "--name", "pay")
    names = [row["id"] for row in ledger()["obligations"]][:21]
    rulings = [
        {"ids": [name], "disposition": "automated", "citation": cite}
        for name, cite in zip(names, specs(21).values(), strict=True)
    ]
    shown = save(capsys, dispositions=rulings)
    assert "automated 20" in shown and "1 citation" in shown and "20 test files" in shown


def context(capsys: pytest.CaptureFixture[str], *args: str, code: int = 0) -> tuple[str, str]:
    capsys.readouterr()
    status = main(argv=["context", *args])
    out, err = capsys.readouterr()
    assert status == code and "Traceback" not in err, out + err
    return out, err


def jira(monkeypatch: pytest.MonkeyPatch, code: int = 0) -> Path:
    """Put a Jira command on PATH that notes each call and answers with one ticket, or fails."""
    issue = {"key": "PROJ-7", "fields": {"summary": "Pay for a basket", "description": "Pay on /checkout"}}
    calls, script = Path("calls").absolute(), Path("acli").absolute()
    calls.write_text("")
    script.write_text(f"#!/bin/sh\necho read >> '{calls}'\ncat '{calls}.json'\nexit {code}\n")
    Path("calls.json").write_text(json.dumps(issue))
    script.chmod(0o700)
    monkeypatch.setenv("PATH", f"{script.parent}:{os.environ['PATH']}")
    return calls


def test_one_lookup_briefs_a_ticket_and_seeds_its_plan(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = jira(monkeypatch)
    packet, _ = context(capsys, "PROJ-7")
    assert not PLANS.exists()
    alone = plans(capsys, "seed", "PROJ-7", "--name", "alone")
    calls.write_text("")
    shown, _ = context(capsys, "PROJ-7", "--seed", "pay")
    assert calls.read_text() == "read\n"
    stable = packet.rpartition("\nmap ")[0]
    assert "Pay for a basket" in stable and shown.startswith(stable)
    rows, limit = ledger()["obligations"], ids("seats max 8")[0]
    assert rows == json.loads((PLANS / "alone.plan.json").read_text())["obligations"]
    for text in (shown.removeprefix(stable), alone):
        (line,) = [line for line in text.splitlines() if line.startswith(limit)]
        assert "seats max 8" in line and line.endswith("try: max, above")
        assert all(row["id"] in text for row in rows if "parent" not in row)
    save(capsys, cases=[case("C1", limit, f"{limit}:above")], rest=REST, final=True)


@pytest.mark.parametrize("options", [(), ("--no-sync",)])
def test_an_unread_ticket_seeds_no_plan_but_keeps_its_packet(
    options: tuple[str, ...], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    context(capsys, "/checkout")
    jira(monkeypatch, code=1)
    out, err = context(capsys, "PROJ-7", "--seed", "pay", *options, code=1)
    assert "Jira read unavailable" in out and "No plan was seeded" in err
    assert not PLANS.exists() or not list(PLANS.iterdir())


def test_a_seeding_lookup_never_replaces_a_plan(capsys: pytest.CaptureFixture[str]) -> None:
    context(capsys, "/checkout", "--seed", "pay")
    before = PLAN.read_bytes(), NOTE.read_bytes()
    out, err = context(capsys, "PROJ-7", "--paste", "@ticket.md", "--seed", "pay", code=1)
    assert not out and "in use" in err
    assert (PLAN.read_bytes(), NOTE.read_bytes()) == before
    context(capsys, "PROJ-7", "--paste", "@ticket.md", "--no-sync", "--seed", "other")
    assert json.loads((PLANS / "other.plan.json").read_text())["pasted"]
    for bad in ("../x", ""):
        assert "plan name" in context(capsys, "/checkout", "--seed", bad, code=1)[1]
    with pytest.raises(SystemExit, match="2"):
        main(argv=["context", "/checkout", "--inventory", "--seed", "third"])


def test_a_seeded_diff_plan_remembers_its_base(capsys: pytest.CaptureFixture[str]) -> None:
    fixture_git(Path("web").absolute(), "add", ".")
    fixture_git(Path("web").absolute(), "commit", "-m", "Start")
    Path("web/Checkout.tsx").write_text(CHECKOUT.replace("max(8)", "max(12)"))
    context(capsys, "--diff", "main", "--seed", "pay")
    assert ids("seats max 12") and ledger()["base"] == "main"


@pytest.mark.parametrize("field", ["shared", "dependencies", "fix_components"])
def test_blocked_plan_requires_arrays_for_optional_ids(
    capsys: pytest.CaptureFixture[str], field: str
) -> None:
    plans(capsys, "seed", "/checkout", "--name", "pay")
    claim = {"id": "R1", "text": "A clerk can pay", "origin": "jira"}
    draft = case("C1", "R1", status="BLOCKED", reason="Waiting for access")
    before = PLAN.read_bytes()
    shown = save(capsys, code=1, obligations=[claim], cases=[draft | {field: False}])
    assert f"Invalid --record at cases[0].{field}. Supply an array. See skills/run/ledger.md." in shown
    assert PLAN.read_bytes() == before
    save(capsys, obligations=[claim], cases=[draft | {field: []}])
    assert ledger()["cases"][0]["status"] == "BLOCKED"


def test_inferred_goal_survives_save_and_report(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    jira(monkeypatch)
    fields = dict(summary="Pay", issuetype={"name": "Bug"}, status={"name": "Open"}, resolution=None)
    Path("calls.json").write_text(json.dumps({"fields": fields}))
    shown, _ = context(capsys, "PROJ-7", "--seed", "pay", "--goal", "auto")
    basis = "Inferred from Jira Bug (Open)"
    assert basis in shown
    save(
        capsys,
        obligations=[{"id": "AC1", "origin": "jira", "text": "Checkout opens"}],
        cases=[case("C1", "AC1", intent="UNCONFIRMED")],
        rest=REST,
        final=True,
    )
    assert "REPRODUCE" in NOTE.read_text() and basis in NOTE.read_text()
    save(capsys, cases=[case("C1", "AC1", intent="REPRODUCE", steps="Reopen /checkout")])
    assert "Reopen /checkout" in NOTE.read_text() and basis in NOTE.read_text()
    assert ledger()["cases"][0]["intent_basis"] == basis
    started = plans(capsys, "start", "pay", "--run", "whole", "--command", "test")
    assert "What is the goal" not in started
    assert main(argv=["report", "whole"]) == 0
    report = capsys.readouterr().out
    assert "C1 BLOCKED REPRODUCE" in report and basis in report


@pytest.mark.parametrize(
    ("kind", "status", "resolution", "revision", "goal", "expected", "basis"),
    [
        ("Task", "Open", "", False, "auto", "CHECK BEHAVIOR", "Jira Task"),
        ("Story", "Done", "Fixed", True, "auto", "CHECK BEHAVIOR", "Jira Story"),
        ("Bug", "In QA", "", True, "auto", "VERIFY FIX", "app.revision"),
        ("Defect", "Open", "Fixed", True, "auto", "VERIFY FIX", "Fixed"),
        ("Bug", "Ready for QA", "", False, "auto", "CHECK BEHAVIOR", "no version source"),
        ("Bug", "Not ready for QA", "", True, "auto", "CHECK BEHAVIOR", "Not ready for QA"),
        ("Bug", "Done", "", True, "REPRODUCE", "REPRODUCE", "User"),
        ("Bug", "Open", "", False, "VERIFY FIX", "VERIFY FIX", "User"),
        ("", "", "", False, "auto", "CHECK BEHAVIOR", "unknown"),
    ],
)
def test_ticket_goal(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    status: str,
    resolution: str,
    revision: bool,
    goal: str,
    expected: str,
    basis: str,
) -> None:
    jira(monkeypatch)
    fields = dict(
        summary="Please VERIFY FIX on /checkout",
        issuetype=kind,
        status=status,
        resolution={"name": resolution},
    )
    Path("calls.json").write_text(json.dumps({"fields": fields}))
    if revision:
        cfg = Path(".dokimos/config.toml")
        cfg.write_text(cfg.read_text().replace("[app]", '[app]\nrevision="r1"'))
    context(capsys, "PROJ-7", "--seed", "pay", "--goal", goal)
    citation = "Inferred from visible deployment r1"
    row1 = case("C1", ids("seats max 8")[0], intent="UNCONFIRMED")
    row2 = case("C2", ids("seats max 8")[0], intent="VERIFY FIX", intent_basis=citation)
    save(capsys, cases=[row1, row2])
    second = ledger()["cases"][1]
    assert second["intent_basis"] == (citation if goal == "auto" else "User command")
    assert second["intent"] == ("VERIFY FIX" if goal == "auto" else goal)
    row = ledger()["cases"][0]
    assert row["intent"] == expected and basis in row["intent_basis"]


@pytest.mark.parametrize(
    ("source", "subject"),
    [
        ("GitLab", "docs: PROJ-7"),
        ("Git", "fix: PROJ-7"),
        ("Git", "fix(pay): PROJ-7 checkout"),
        ("Git", "PROJ-7 fix checkout"),
        ("unrelated", "docs: PROJ-7"),
        ("unrelated", "fix: PROJ-9 search (related to PROJ-7)"),
    ],
)
def test_open_bug_requires_a_linked_fix(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    source: str,
    subject: str,
) -> None:
    from test_gitlab import merged, serve_versions

    jira(monkeypatch)
    fields = dict(summary="Pay on /checkout", issuetype="Bug", status="Open")
    Path("calls.json").write_text(json.dumps({"fields": fields}))
    serve_versions(tmp_path, monkeypatch)
    if source == "GitLab":
        Path("merges").write_text(json.dumps([merged("PROJ-7 Fix checkout")]))
    web = Path("web").resolve()
    fixture_git(web, "add", ".")
    fixture_git(web, "commit", "-m", subject)
    fixture_git(web, "commit", "--allow-empty", "-m", "docs: PROJ-7 follow-up")
    context(capsys, "PROJ-7", "--seed", "pay", "--goal", "auto")
    intent, basis = ledger()["default_goal"]
    if source == "unrelated":
        assert intent == "REPRODUCE"
    else:
        assert intent == "VERIFY FIX" and f"linked {source} " in basis


@pytest.mark.parametrize("abandoned,route", [(False, "/checkout"), (True, "/checkout"), (False, "/basket")])
def test_verified_ticket_and_code_keeps_a_seeded_defect_visible(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, abandoned: bool, route: str
) -> None:
    calls = jira(monkeypatch)
    expected = "Choose at most 8 seats"
    issue = {
        "key": "PROJ-7",
        "self": "https://jira.example.test/rest/api/3/issue/PROJ-7",
        "fields": {"description": "Open /checkout", "comment": [{"body": expected}, "A", "B", "C"]},
    }
    Path("calls.json").write_text(json.dumps(issue))
    plans(capsys, "seed", "PROJ-7", "--name", "pay")
    save(
        capsys,
        obligations=[{"id": "T1", "text": expected, "origin": "jira"}],
        cases=[
            case(
                "C1",
                "T1",
                ids("seats max 8")[0],
                status="UNCONFIRMED",
                expected=expected,
                source="Seat limit in form validation",
                infer=True,
            ),
            case("C2", ids("coupon regex")[0], status="UNCONFIRMED", source="Coupon pattern"),
        ],
        rest=REST,
        final=True,
    )
    plans(capsys, "start", "pay", "--run", "trial", "--command", "test")
    start = load_run("trial").start
    assert start.selected == ["C1"] and not start.questions and "lead" in start.advisories.values()
    source = ledger()["inferred"]["C1"]
    assert all(
        word in source for word in ("Ticket + Code", "PROJ-7", "comment", "Checkout.tsx", "seats max 8")
    )
    assert "Ticket + Code" in NOTE.read_text()
    if abandoned:
        decision = dict(
            kind="decision",
            case="C1",
            attempt=1,
            note="Initial check",
            rule="Ticket + Code",
            expected=expected,
            source=source,
            authorized=True,
            verified=True,
        )
        assert main(argv=["report", "trial", "--record", json.dumps(decision)]) == 0
        finish("trial", "C1", "contradiction", attempt=2, expected=expected)
    else:
        finish(
            "trial",
            "C1",
            "contradiction",
            rule="Ticket + Code",
            expected=expected,
            source=source,
            route=route,
        )
    if route == "/basket":
        assert load_run("trial").verdict("C1") == "BLOCKED"
        return
    assert load_run("trial").verdict("C1") == "FAIL"
    assert main(argv=["report", "trial"]) == 0
    report = capsys.readouterr().out
    assert "C1 FAIL" in report and source in report and expected in report
    heading = next(line for line in report.splitlines() if line.startswith("## C1 FAIL"))
    assert ("Ticket + Code" in heading) != abandoned
    assert calls.read_text().splitlines() == ["read", "read"]


_UNRELATED = {
    "identifier": "const basketSummary = data",
    "unavailable": "return <h2>Basket summary unavailable</h2>",
    "unrelated display": "return <h2>Basket charge summary</h2>",
}


@pytest.mark.parametrize(
    "variant",
    [
        *_UNRELATED,
        "partial comments",
        "earlier conflict",
        "display conflict",
        "contracted conflict",
        "struck",
        "status badge",
        "opposite",
        "unrelated",
        "stale",
        "missing",
        "missing steps",
        "strict",
        "source",
        "other page",
        "same file",
        "shared line",
        "rerouted",
        "refresh failed",
        "changed",
        "hide",
        "numeric",
        "dotfile",
    ],
)
def test_ticket_and_code_requires_both_current_sources(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, variant: str
) -> None:
    calls = jira(monkeypatch)
    expected = "Choose at most 8 seats"
    code = {}
    if variant not in ("opposite", "unrelated", "stale", "missing", "strict", "earlier conflict"):
        expected = "Display the basket summary"
        code = {
            "code": {"file": "web:Checkout.tsx", "line": 10, "text": "return <main><h2>Basket summary</h2>"}
        }
        if variant in _UNRELATED:
            code["code"]["text"] = _UNRELATED[variant]
            Path("web/Checkout.tsx").write_text(
                CHECKOUT.replace("return <main><h2>Basket summary</h2>", _UNRELATED[variant])
            )
        elif variant == "shared line":
            Path("web/Checkout.tsx").write_text(
                "export function Checkout(){return <main/>} export function Receipt(){\n"
                "  return <main><h2>Basket summary</h2>\n  </main>\n}"
            )
            code["code"]["line"] = 2
        elif variant == "same file":
            Path("web/Checkout.tsx").write_text(
                CHECKOUT.replace("Basket summary", "Total")
                + "export function Receipt(){\n  return <main><h2>Basket summary</h2>\n  </main>\n}"
            )
            code["code"]["line"] = len(CHECKOUT.splitlines()) + 2
        elif variant == "hide":
            expected = "Hide the basket summary"
        elif variant == "numeric":
            expected = "Display 2 basket summary rows"
        elif variant == "dotfile":
            Path("web/.hidden.tsx").write_text(CHECKOUT)
            code["code"]["file"] = "web:.hidden.tsx"
    elif variant == "opposite":
        expected = "Choose at least 8 seats"
    elif variant == "unrelated":
        expected = "Choose at most 8 coupons"
    page = "/basket" if variant == "other page" else "/checkout"
    issue: dict[str, Any] = {
        "key": "PROJ-7",
        "self": "https://jira.example.test/rest/api/3/issue/PROJ-7",
        "fields": {"description": f"Open {page}\n{expected}"},
    }
    if variant == "display conflict":
        issue["fields"]["comment"] = ["Hide the basket summary.", "B", "C", "D"]
    if variant == "contracted conflict":
        issue["fields"]["comment"] = [{"body": "Don’t display the basket summary."}]
    if variant in ("partial comments", "earlier conflict"):
        first = "Choose at most 9 seats" if variant == "earlier conflict" else "A"
        total = 4 if variant == "earlier conflict" else 5
        issue["fields"]["comment"] = {"total": total, "comments": [first, "B", "C", "D"]}
    Path("calls.json").write_text(json.dumps(issue))
    plans(capsys, "seed", "PROJ-7", "--name", "pay")
    links = [] if code else ids("seats max 8")
    save(
        capsys,
        obligations=[{"id": "T1", "text": expected, "origin": "jira"}],
        cases=[
            case(
                "C1",
                "T1",
                *links,
                status="UNCONFIRMED",
                expected=expected,
                infer=True,
                pages=[page],
                steps="" if variant == "missing steps" else f"Open {page}",
                source="Checked the form",
                **code,
            )
        ],
        rest=REST,
        final=True,
    )
    if variant == "strict":
        cfg = Path(".dokimos/config.toml")
        cfg.write_text(cfg.read_text().replace("[jira]", "[jira]\nstrict_confirmation=true"))
    if variant in ("struck", "status badge"):
        content: list[object] = [dict(type="text", text=expected, marks=[dict(type="strike")])]
        if variant == "status badge":
            content = [dict(type="status", attrs=dict(text="DO NOT")), dict(type="text", text=" " + expected)]
        issue["fields"]["description"] = "Open /checkout"
        issue["fields"]["comment"] = [
            dict(body=dict(type="doc", content=[dict(type="paragraph", content=content)]))
        ]
        Path("calls.json").write_text(json.dumps(issue))
    if variant == "missing":
        Path("calls.json").write_text("{}")
    if variant == "refresh failed":
        Path("web/.git").mkdir()
    if variant == "rerouted":
        routes = Path("web/shop_routes.tsx")
        routes.write_text(routes.read_text().replace("<Checkout/>", "<Basket/>"))
    if variant in ("stale", "changed"):
        Path("web/Checkout.tsx").write_text(CHECKOUT.replace("max(8)", "max(9)").replace("Basket", "Order"))
    output = plans(capsys, "start", "pay", "--run", "trial", "--command", "test")
    start = load_run("trial").start
    if variant == "missing steps":
        row = json.loads(output.splitlines()[2])["cases"][0]
        assert row["status"] == "BLOCKED" and "steps" in row["reason"]
        assert ledger()["cases"][0]["status"] == "UNCONFIRMED"
    if variant == "partial comments":
        assert calls.read_text().splitlines() == ["read", "read"]
    assert bool(start.questions) == (variant != "source")
    assert bool(ledger().get("inferred")) == (variant == "source")


def test_only_eligible_source_lines_count_towards_reported_limit(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    jira(monkeypatch)
    expected = "Display the basket summary"
    Path("calls.json").write_text(
        json.dumps(
            {
                "key": "PROJ-7",
                "self": "https://jira.example.test/rest/api/3/issue/PROJ-7",
                "fields": {"description": "Open /checkout\n" + expected},
            }
        )
    )
    plans(capsys, "seed", "PROJ-7", "--name", "pay")
    save(
        capsys,
        obligations=[{"id": "T1", "text": expected, "origin": "jira"}],
        cases=[
            case(
                f"C{i}",
                "T1",
                status="UNCONFIRMED",
                expected=expected,
                infer=True,
                code=dict(
                    file="web:.hidden.tsx" if i == 2 else "web:Checkout.tsx",
                    line=10,
                    text="let basketSummary" if i == 1 else "return <main><h2>Basket summary</h2>",
                ),
            )
            for i in range(1, 24)
        ],
        rest=REST,
        final=True,
    )
    output = plans(capsys, "start", "pay", "--run", "trial", "--command", "test")
    assert set(ledger()["inferred"]) == {f"C{i}" for i in range(3, 23)}
    assert "Gap" in output and "20 source lines" in output


@pytest.mark.parametrize(
    "changes", [dict(status="BLOCKED", reason="No admin account"), dict(status="UNCONFIRMED", steps="")]
)
def test_ticket_keeps_blocked_cases_but_refuses_their_batches(
    capsys: pytest.CaptureFixture[str], changes: dict[str, str]
) -> None:
    plans(capsys, "seed", "PROJ-7", "--paste", "@ticket.md", "--name", "pay")
    claims = [dict(id="R1", text="Total", origin="jira"), dict(id="R2", text="Details", origin="jira")]
    save(
        capsys,
        obligations=claims,
        cases=[case("C1", "R1"), case("C2", "R2", **changes)],
        rest=REST,
        final=True,
    )
    started = plans(capsys, "start", "pay", "--run", "whole", "--command", "test")
    assert "C2 is BLOCKED" in started and load_run("whole").start.selected == ["C1", "C2"]
    finish("whole", "C1")
    key = dict(case="C2", attempt=1)
    decision = dict(kind="decision", **key, note="Read", rule="Current", expected="AC", source="User")
    pair = [
        decision | dict(authorized=True, verified=True),
        dict(kind="batch", **key, record="row", revision="r1"),
    ]
    assert main(argv=["report", "whole", "--record", json.dumps(pair)]) == 1
    assert "BLOCKED" in capsys.readouterr().err
    assert main(argv=["report", "whole"]) == 0
    report = capsys.readouterr().out
    assert "C1 PASS" in report and "C2 BLOCKED" in report


@pytest.mark.parametrize("required", [False, True])
def test_named_run_keeps_other_cases_visible_without_requiring_them(
    capsys: pytest.CaptureFixture[str], required: bool
) -> None:
    drafted(capsys, 3)
    gaps = [{"text": row["text"], "advisory": "mapping"} for row in ledger()["gaps"]]
    if required:
        gaps.append({"text": "No verified role"})
    save(capsys, cases=[case("C3", "R3", status="BLOCKED", reason="No admin")], gaps=gaps)
    plans(capsys, "start", "pay", "--run", "one", "--cases", "C1")
    finish("one", "C1")
    capsys.readouterr()
    assert main(argv=["report", "one"]) == 0
    report = capsys.readouterr().out
    assert "not in the requested cases: C2" in report and "C3 is BLOCKED: No admin" in report
    assert ("Execution Scope BLOCKED" if required else "Execution Scope PASS") in report, report


def test_check_flags_only_the_page_that_lost_a_shared_rule(capsys: pytest.CaptureFixture[str]) -> None:
    plans(capsys, "seed", "web:Panel.tsx", "--name", "pay")
    owner = ids("Panel displays owner")[0]
    cases = [case("C1", owner), case("C2", owner, pages=["/basket"])]
    save(capsys, cases=cases, rest=REST, final=True)
    Path("web/Checkout.tsx").write_text(CHECKOUT.split("\n", 1)[1].replace("<Panel/>", "null"))
    shown = plans(capsys, "check", "pay")
    assert "Stale Case C1" in shown and "Stale Case C2" not in shown, shown


def test_ticket_report_matches_the_saved_claim_by_page(capsys: pytest.CaptureFixture[str]) -> None:
    plans(capsys, "seed", "PROJ-7", "--paste", "@ticket.md", "--name", "pay")
    save(
        capsys,
        obligations=[CLAIM | {"page": "/orders/:order/"}],
        cases=[case("C1", "R1", pages=["/orders/:id"])],
        rest=REST,
        gaps=[{"text": row["text"], "advisory": "mapping"} for row in ledger()["gaps"]],
        final=True,
    )
    plans(capsys, "start", "pay", "--run", "whole", "--command", "test")
    finish("whole", "C1", route="/orders/:id")
    capsys.readouterr()
    assert main(argv=["report", "whole"]) == 0
    report = capsys.readouterr().out
    assert "Ticket verdict PASS" in report, report


def test_affected_views_shows_only_the_cases_on_each_page(capsys: pytest.CaptureFixture[str]) -> None:
    drafted(capsys, 1)
    save(capsys, cases=[case("C2", "R1", pages=["/basket"])])
    views = [line for line in NOTE.read_text().splitlines() if line.startswith("| Claim 1 |")]
    assert views == ["| Claim 1 | /checkout |  | C1 |", "| Claim 1 | /basket |  | C2 |"]
