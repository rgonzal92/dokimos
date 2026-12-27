"""`dokimos plans` from a real saved map to a recorded run, through the command line and its private files."""

import json
import os
import re
import stat
from contextlib import closing
from pathlib import Path
from typing import Any

import msgspec
import pytest

import interrupted_saves
from dokimos.codemap import pwtest
from dokimos.codemap.sync import sync_repos
from dokimos.core.config import load_config
from dokimos.core.plan import Citation
from dokimos.core.report import DEFAULT_ENV, load_run
from dokimos.store import db
from dokimos.surface.cli import main
from recorded_checks import clock, run_check
from sample_code import command_reads, fixture_git, read_inventory
from test_inventory import CHECKOUT, ROUTES, listed, read, shop

PLANS = Path(".dokimos/plans")
PLAN = PLANS / "pay.plan.json"
NOTE = PLANS / "pay.md"
REST = [{"disposition": "uncovered", "reason": "Outside this ticket"}]
TICKET = "PROJ-7\nPay for a basket\n\nAcceptance Criteria:\n1. A clerk can pay on /checkout\n"
PROGRAM = """
from dokimos.surface.cli import main
def run(args):
    return main(argv=["plans", *args])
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
    interrupted_saves.crash(PROGRAM, event, target, *args)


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


@pytest.mark.parametrize("other", ["North  Gate", "North   Gate"])
def test_spaced_choices_stay_distinct_in_a_saved_and_finalized_plan(
    capsys: pytest.CaptureFixture[str], other: str
) -> None:
    Path("web/Checkout.tsx").write_text(
        f'export function Checkout({{ plan }}: {{ plan: "North Gate" | "{other}" }}) '
        "{ return <p>{plan}</p> }"
    )
    plans(capsys, "seed", "/checkout", "--name", "pay")
    rows = ledger()["obligations"]
    save(capsys, notes=["Review values"])
    assert ledger()["obligations"] == rows
    assert len({row["id"] for row in rows}) == len(rows) == 5
    rule = ids(f"plan enum North Gate|{other}")[0]
    choices = {row["digest"]: row for row in rows if row.get("parent") == rule}
    first, second = choices["North Gate"]["id"], choices[other]["id"]
    assert choices[other]["text"].endswith(f"valid:{other} {other}")
    save(capsys, cases=[case("C1", second)])
    available = {r["id"]: r.get("disposition") for r in ledger()["obligations"]}
    assert available[first] == "needs_confirmation" and available[second] == "covered"
    save(capsys, cases=[case("C2", first), case("C3", rule)], rest=REST, final=True)
    saved = ledger()
    assert saved["final"]
    assert {c["id"]: c["obligation_ids"] for c in saved["cases"]} == {
        "C1": [second],
        "C2": [first],
        "C3": [rule],
    }
    assert "Stale Case" not in plans(capsys, "check", "pay")
    checkout = Path("web/Checkout.tsx")
    checkout.write_text(checkout.read_text().replace(other, other.replace("Gate", " Gate")))
    checked = plans(capsys, "check", "pay")
    assert "Stale Case C3" in checked and "Stale Case C2" not in checked


def seed_choices(capsys: pytest.CaptureFixture[str], count: int) -> None:
    labels = ["more", *"abcdefghijklmnopqrstu"][:count]
    options = "".join(f"<option>{value}</option>" for value in labels)
    Path("web/Checkout.tsx").write_text(
        'export function Checkout(){ return <select name="tab">' + options + "</select> }"
    )
    plans(capsys, "seed", "/checkout", "--name", "pay")


@pytest.mark.parametrize("count", [20, 21, 22])
def test_saving_notes_keeps_the_more_choice_and_its_case_separate_from_overflow(
    capsys: pytest.CaptureFixture[str], count: int
) -> None:
    seed_choices(capsys, count)
    rows = ledger()["obligations"]
    assert len(rows) == (22 if count == 20 else 23)
    save(capsys, notes=["Review values"])
    assert ledger()["obligations"] == rows
    more = next(row["id"] for row in rows if row["text"].endswith("valid:more more"))
    assert more.endswith(":valid:more")
    overflow = [row["id"] for row in rows if row["text"].endswith("more listed values")]
    assert len(overflow) == int(count > 20)
    decision = {"ids": overflow, "disposition": "deferred", "reason": "Review later"}
    save(capsys, cases=[case("C1", more)], dispositions=[decision] if overflow else [])
    decided = ledger()
    save(capsys, notes=["Reviewed"])
    saved = ledger()
    assert saved["obligations"] == decided["obligations"]
    assert saved["cases"][0]["obligation_ids"] == [more]
    assert [r["id"] for r in saved["obligations"] if r.get("disposition") == "covered"] == [more]
    assert [r["id"] for r in saved["obligations"] if r.get("disposition") == "deferred"] == overflow


def test_save_refuses_a_legacy_draft_with_colliding_more_ids(capsys: pytest.CaptureFixture[str]) -> None:
    seed_choices(capsys, 21)
    draft = ledger()
    summary = next(row for row in draft["obligations"] if row["text"].endswith("more listed values"))
    summary["id"] = summary["parent"] + ":valid:more"
    summary["text"] = summary["text"].replace("try overflow", "try valid:more")
    PLAN.write_text(json.dumps(draft))
    before = PLAN.read_bytes(), NOTE.read_bytes()
    assert "same ID" in save(capsys, code=1, notes=["Review values"])
    assert (PLAN.read_bytes(), NOTE.read_bytes()) == before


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


def test_expected_http_error_blocks_planning_and_selection(capsys: pytest.CaptureFixture[str]) -> None:
    drafted(capsys, count=1)
    patch = dict(method="PATCH", path="/orders", status=422)
    invalid = case("C1", "R1", steps="Save invalid quantity", api=patch)
    assert "HTTP 422" in save(capsys, cases=[invalid], final=True, code=1)
    save(capsys, cases=[invalid | dict(status="BLOCKED", reason="Check validation separately")])
    error = plans(capsys, "start", "pay", "--run", "invalid", "--cases", "C1", code=1)
    assert "HTTP 422" in error and not Path(".dokimos/runs").exists()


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


@pytest.mark.parametrize(
    ("field", "quotes", "spacing"),
    [
        ("steps", '""', "  "),
        ("expected", '""', "  "),
        ("proof", '""', "  "),
        ("steps", "“”", "  "),
        ("expected", "‘’", "  "),
        ("steps", '""', "\t"),
        ("expected", '""', "\t"),
        ("expected", '""', "\u00a0"),
    ],
)
def test_save_keeps_quoted_spaces_and_links_for_each_selected_case(
    capsys: pytest.CaptureFixture[str], field: str, quotes: str, spacing: str
) -> None:
    plans(capsys, "seed", "/checkout", "--name", "pay")
    claims = [
        {"id": "R1", "origin": "ai", "text": "Preserve the original spacing"},
        {"id": "R2", "origin": "ai", "text": "Preserve one space"},
    ]
    verb = "Enter" if field == "steps" else "Shows"
    first = f"{verb} {quotes[0]}AB{spacing}CD{quotes[1]}"
    second = f"{verb} {quotes[0]}AB CD{quotes[1]}"
    cases = [
        case("C1", "R1", steps="Submit", expected="Unchanged") | {field: first},
        case("C2", "R2", steps="Submit", expected="Unchanged") | {field: second},
    ]
    saved = save(capsys, obligations=claims, cases=cases, rest=REST, final=True)
    assert "PLANNED 2" in saved
    note = NOTE.read_text()
    assert first in note and second in note
    start = plans(capsys, "start", "pay", "--run", "both", "--cases", "C1", "C2")
    if field == "expected":
        assert load_run("both").start.criteria == [first, second]
    for record in (ledger(), json.loads(start.splitlines()[2])):
        assert [(c["id"], c[field], c["obligation_ids"]) for c in record["cases"]] == [
            ("C1", first, ["R1"]),
            ("C2", second, ["R2"]),
        ]


@pytest.mark.parametrize("quotes", ['""', "''", "``", "“”", "‘’"])
def test_save_merges_spacing_only_outside_quoted_values_and_still_masks_secrets(
    capsys: pytest.CaptureFixture[str], quotes: str
) -> None:
    drafted(capsys)
    values = r"""'  '`A\`  B`, "C\"  D" or 'don't  trim'"""
    steps = f"Don't enter {values}"
    private = f"token={quotes[0]}BOGUS  VALUE{quotes[1]}"
    cases = [
        case("C1", "R1", steps=f" Don't  enter\n{values} ", expected=private),
        case("C2", "R2", steps=steps, expected=private),
    ]
    assert "Merged C2 into C1" in save(capsys, cases=cases)
    (only,) = ledger()["cases"]
    assert (only["steps"], only["expected"]) == (steps, "[masked]")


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


@pytest.mark.parametrize("field", ["prerequisites", "proof", "text"])
def test_resume_rechecks_only_spacing_inside_a_quoted_value(
    capsys: pytest.CaptureFixture[str], field: str
) -> None:
    def revise(value: str) -> None:
        if field == "text":
            save(capsys, obligations=[CLAIM | {"text": value}])
        else:
            update = {field: [value] if field == "prerequisites" else value}
            save(capsys, cases=[case("C1", "R1") | update])

    drafted(capsys)
    revise('Account "A B"')
    plans(capsys, "start", "pay", "--run", "first")
    finish("first", "C1")
    preview = "start", "pay", "--emit-only", "--next-batch"
    revise('Account  "A B"')
    assert json.loads(plans(capsys, *preview).splitlines()[1])["selected"] == ["C2"]

    changed = 'Account "A  B"'
    revise(changed)
    assert json.loads(plans(capsys, *preview).splitlines()[1])["selected"] == ["C1", "C2"]
    start = plans(capsys, "start", "pay", "--run", "second", "--next-batch")
    recorded = load_run("second").start.cases[0]
    if field == "text":
        assert recorded.criteria == [changed]
    elif field == "prerequisites":
        assert recorded.prerequisites == [changed]
    else:
        assert json.loads(start.splitlines()[2])["cases"][0]["proof"] == changed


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


@pytest.mark.parametrize("duplicate", [False, True])
def test_a_planned_case_must_name_a_page_with_the_mapped_rule(
    capsys: pytest.CaptureFixture[str], duplicate: bool
) -> None:
    plans(capsys, "seed", "/checkout", "--name", "pay")
    coupon = ids("coupon required")[0]
    wrong = case("C1", coupon, pages=["/basket"], steps="Open /basket", expected="Basket is shown")
    if duplicate:
        claim = {"id": "R1", "origin": "jira", "text": "Basket is shown", "page": "/basket"}
        save(capsys, obligations=[claim], cases=[wrong | {"id": "C2", "obligation_ids": ["R1"]}])
    error = save(capsys, cases=[wrong], rest=REST, final=True, code=1)
    assert all(part in error for part in ("C1", coupon, "coupon required", "/checkout"))
    expected = "covered 2" if duplicate else "covered 1"
    assert expected in save(capsys, cases=[case("C1", coupon)], rest=REST, final=True)
    assert "| coupon required | /checkout | web:Checkout.tsx:2 | C1 |" in NOTE.read_text()


def test_check_names_a_mapped_link_saved_on_the_wrong_page(capsys: pytest.CaptureFixture[str]) -> None:
    plans(capsys, "seed", "/checkout", "--name", "pay")
    coupon = ids("coupon required")[0]
    save(capsys, cases=[case("C1", coupon)], rest=REST, final=True)
    old = ledger()
    old["cases"][0]["pages"] = ["/basket"]
    PLAN.write_text(json.dumps(old))
    before = PLAN.read_bytes(), NOTE.read_bytes()
    shown = plans(capsys, "check", "pay")
    assert all(part in shown for part in ("C1", coupon, "coupon required", "/checkout")), shown
    assert (PLAN.read_bytes(), NOTE.read_bytes()) == before


def test_confirming_a_mismatched_map_lead_keeps_it_unconfirmed(capsys: pytest.CaptureFixture[str]) -> None:
    plans(capsys, "seed", "/checkout", "--name", "pay")
    coupon = ids("coupon required")[0]
    lead = case("C1", coupon, status="UNCONFIRMED", pages=["/basket"])
    assert "covered 0" in save(capsys, cases=[lead], rest=REST, final=True)
    assert "C1" not in plans(capsys, "check", "pay")
    answer = [{"id": "C1", "source": "User", "expected": "Enter a coupon"}]
    error = plans(capsys, "confirm", "pay", "--record", json.dumps(answer), code=1)
    assert "C1" in error and coupon in error and "Page" in error
    assert ledger()["cases"][0]["status"] == "UNCONFIRMED"


def test_a_shared_rule_counts_on_its_other_page_with_a_renamed_id(capsys: pytest.CaptureFixture[str]) -> None:
    Path("web/shop_routes.tsx").write_text(ROUTES.replace("/checkout", "/checkout/:id"))
    plans(capsys, "seed", "web:Panel.tsx", "--name", "pay")
    owner = ids("Panel displays owner")[0]
    secondary = case("C1", owner, pages=["/checkout/:order/"])
    assert "covered 1" in save(capsys, cases=[secondary], rest=REST, final=True)
    note = NOTE.read_text()
    assert "| Panel displays owner | /basket | web:Panel.tsx:1 | None |" in note
    assert "| Panel displays owner | /checkout/:id | web:Panel.tsx:1 | C1 |" in note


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


def test_resume_keeps_a_pass_after_only_a_mapped_id_rename(capsys: pytest.CaptureFixture[str]) -> None:
    Path("web/shop_routes.tsx").write_text(ROUTES.replace("/checkout", "/checkout/:id"))
    plans(capsys, "seed", "web:Panel.tsx", "--name", "pay")
    owner = ids("Panel displays owner")[0]
    first = case("C1", owner, pages=["/checkout/:id"])
    cases = [first, case("C2", owner, pages=["/basket"])]
    save(capsys, cases=cases, rest=REST, final=True)
    plans(capsys, "start", "pay", "--run", "one", "--cases", "C1")
    finish("one", "C1", route="/checkout/:id")
    save(capsys, cases=[first | {"pages": ["/checkout/:order/"]}])
    shown = plans(capsys, "start", "pay", "--emit-only", "--next-batch")
    assert json.loads(shown.splitlines()[1])["selected"] == ["C2"]


def test_resume_rechecks_a_mapped_rule_that_changed_pages(capsys: pytest.CaptureFixture[str]) -> None:
    Path("ticket.md").write_text(TICKET + "2. Open /basket\n")
    paste = "--paste", "@ticket.md"
    plans(capsys, "seed", "PROJ-7", *paste, "--name", "pay")
    seats = case(
        "C1",
        ids("seats max 8")[0],
        pages=["/checkout", "/basket"],
        steps="Open the form on the Page with the seats field",
        expected="Maximum of eight seats",
    )
    cases = [seats, case("C2", "R1")]
    record = json.dumps({"obligations": [CLAIM], "cases": cases, "rest": REST, "final": True})
    plans(capsys, "save", "pay", "--record", record)
    plans(capsys, "start", "pay", "--run", "one", "--cases", "C1")
    finish("one", "C1")
    assert main(argv=["report", "one", "--finish"]) == 0

    def resume(name: str) -> list[str]:
        plans(capsys, "seed", "PROJ-7", *paste, "--name", name)
        plans(capsys, "save", name, "--record", record)
        shown = plans(capsys, "start", name, "--emit-only", "--prior-runs", "one")
        selected: list[str] = json.loads(shown.splitlines()[1])["selected"]
        return selected

    assert resume("same") == ["C2"]
    swapped = ROUTES.replace("/checkout", "/temp").replace("/basket", "/checkout").replace("/temp", "/basket")
    Path("web/shop_routes.tsx").write_text(swapped)
    shown = plans(capsys, "check", "pay", *paste)
    assert "Stale Case C1" in shown and "no longer on /checkout" in shown
    assert resume("other") == ["C1", "C2"]
    assert load_run("one").verdict("C1") == "PASS"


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


def pass_first_case(capsys: pytest.CaptureFixture[str], **update: Any) -> str:
    record = json.dumps({"rest": REST, "final": True, **update})
    plans(capsys, "save", "pay", "--record", record)
    plans(capsys, "start", "pay", "--run", "one", "--cases", "C1")
    finish("one", "C1")
    assert main(argv=["report", "one", "--finish"]) == 0
    return record


def resume_checkout(capsys: pytest.CaptureFixture[str], name: str, record: str) -> list[str]:
    plans(capsys, "seed", "/checkout", "--name", name)
    plans(capsys, "save", name, "--record", record)
    shown = plans(capsys, "start", name, "--emit-only", "--prior-runs", "one")
    selected: list[str] = json.loads(shown.splitlines()[1])["selected"]
    return selected


@pytest.mark.parametrize(
    ("bound", "before", "after"),
    [
        ("max", 'type="number" max="8"', 'type="text" maxLength={8}'),
        ("min", 'type="text" minLength={8}', 'type="number" min="8"'),
    ],
)
def test_resume_rechecks_a_limit_only_when_its_measure_changes(
    capsys: pytest.CaptureFixture[str], bound: str, before: str, after: str
) -> None:
    def checkout(attributes: str) -> None:
        source = f'export function Checkout() {{ return <input name="seats" {attributes}/> }}'
        Path("web/Checkout.tsx").write_text(source)

    checkout(before)
    plans(capsys, "seed", "/checkout", "--name", "pay")
    parent = ids(f"seats {bound} 8")[0]
    seats = case("C1", parent, steps="Enter 12 seats", expected="Reject the value")
    record = pass_first_case(capsys, obligations=[CLAIM], cases=[seats, case("C2", "R1")])
    for name, attributes, remaining in (("moved", before, ["C2"]), ("other", after, ["C1", "C2"])):
        checkout(f"\n  {attributes}")
        assert resume_checkout(capsys, name, record) == remaining
        check = plans(capsys, "check", "pay")
        assert ("Stale Case C1" in check) == ("C1" in remaining)
    assert load_run("one").verdict("C1") == "PASS"


def test_check_tracks_seat_limits_and_suggestions_by_form(capsys: pytest.CaptureFixture[str]) -> None:
    def checkout(*shows: tuple[str, int]) -> None:
        forms = "".join(
            f'<form id="{show}"><input type="number" name="seats" max="{limit}"/></form>'
            for show, limit in shows
        )
        Path("web/Checkout.tsx").write_text(f"export function Checkout() {{ return <>{forms}</> }}")

    checkout(("matinee", 3), ("evening", 5))
    plans(capsys, "seed", "/checkout", "--name", "pay")
    matinee, evening = ids("seats max 3")[0], ids("seats max 5")[0]
    cases = [
        case("C1", matinee, matinee + ":above", expected="Reject four matinee seats"),
        case("C2", evening, expected="Accept four evening seats"),
        case("Above", matinee + ":above"),
        case("At", evening + ":max"),
    ]
    record = pass_first_case(capsys, cases=cases)
    checkout(("evening", 5), ("matinee", 3))
    assert "Stale Case" not in plans(capsys, "check", "pay")
    assert set(resume_checkout(capsys, "moved", record)) == {"C2", "Above", "At"}
    Path("web/Checkout.tsx").write_text(
        'export function Checkout() { return <><form id="matinee"/><form id="evening">'
        '<input form="matinee" name="seats" type="number" max="3"/>'
        '<input name="seats" type="number" max="5"/></form></> }'
    )
    assert "Stale Case" not in plans(capsys, "check", "pay")
    for limit in (4, 5):
        checkout(("matinee", limit), ("evening", 5))
        assert set(re.findall(r"Stale Case (\w+)", plans(capsys, "check", "pay"))) == {"C1", "Above"}
    swapped = (("matinee", 5), ("evening", 3))
    for shows in (swapped, swapped[::-1]):
        checkout(*shows)
        shown = plans(capsys, "check", "pay")
        assert set(re.findall(r"Stale Case (\w+)", shown)) == {"C1", "C2", "Above", "At"}
    assert set(resume_checkout(capsys, "swapped", record)) == {"C1", "C2", "Above", "At"}


def test_check_uses_only_known_form_owners(capsys: pytest.CaptureFixture[str]) -> None:
    def checkout(form: str, field: str = "") -> None:
        control = f'<form {form}><input {field} name="seats" max="3"/></form>'
        Path("web/Checkout.tsx").write_text(f"export function Checkout() {{ return {control} }}")

    checkout("")
    plans(capsys, "seed", "/checkout", "--name", "pay")
    save(capsys, cases=[case("C1", ids("seats max 3")[0])], rest=REST, final=True)
    for attributes in (
        ('id="private-token"', ""),
        ("id={slot}", ""),
        ('id="matinee" {...props}', ""),
        ('id="matinee"', "{...props}"),
        ('id="matinee"', "form={slot}"),
    ):
        checkout(*attributes)
        check = plans(capsys, "check", "pay")
        assert "Stale Case" not in check and "private-token" not in check
    checkout('id="matinee"')
    assert "Stale Case C1" in plans(capsys, "check", "pay")


@pytest.mark.parametrize(("before", "after"), [("AB  CD", "AB CD"), ("AB CD", "AB  CD"), (" 42 ", "42")])
def test_check_flags_only_the_pattern_whose_literal_spaces_changed(
    capsys: pytest.CaptureFixture[str], before: str, after: str
) -> None:
    path = Path("web/Checkout.tsx")
    source = f"""export function Checkout() {{
  return <><input name="code" pattern="{before}"/><input name="other" pattern="XY  Z"/></>
}}"""
    path.write_text(source)
    plans(capsys, "seed", "/checkout", "--name", "pay")
    code, other = ids("code pattern")[0], ids("other pattern")[0]
    cases = [case("C1", code, steps=f'Enter "{before}"'), case("C2", other)]
    save(capsys, cases=cases, rest=REST, final=True)
    moved = "\n" + source.replace(" pattern=", "\n      pattern = ")
    path.write_text(moved)
    assert "Stale Case" not in plans(capsys, "check", "pay")
    path.write_text(moved.replace(before, after))
    shown = plans(capsys, "check", "pay")
    assert "Stale Case C1" in shown and "Stale Case C2" not in shown
    assert "→ removed" not in shown and "New since the plan" not in shown


def booking_property(declaration: str) -> None:
    Path("api/Booking.cs").write_text(f"""
[Route("api")] class PayController {{
    [HttpPost("pay")] public IActionResult Pay(Booking input) => Ok();
}}
class Booking {{ {declaration} }}
""")


@pytest.mark.parametrize(
    "arguments",
    ['"^(?=.*[0-9])[A-Z0-9]+$", ErrorMessage="Code format"', '"^A=B$"', '"^MinimumLength=8$"'],
)
def test_csharp_pattern_equals_reaches_checkout_and_plan(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], arguments: str
) -> None:
    booking_property(f'[Required][RegularExpression({arguments})] public string Code {{ get; set; }} = "";')
    rules = listed(read(tmp_path, load_config()))
    plans(capsys, "seed", "/checkout", "--name", "pay")
    rows = ledger()["obligations"]
    expected = {"Code required": ["empty"], "Code regex [withheld]": ["match", "fail"]}
    assert {text for text in rules if text.startswith("Code ")} == expected.keys()
    for text, cases in expected.items():
        rule = rules[text]
        assert [seed.case for seed in rule.seeds] == cases
        assert [row["id"] for row in rows if row.get("parent") == rule.id] == [
            f"{rule.id}:{case}" for case in cases
        ]


def booking_range(flags: str) -> None:
    booking_property(f"[Range(1, 8{flags})] public int Seats {{ get; set; }}")


def test_exclusive_csharp_range_suggests_the_rejected_values(tmp_path: Path) -> None:
    booking_range(", MaximumIsExclusive=true, MinimumIsExclusive=true")
    rules = listed(read(tmp_path, load_config()))
    for text, boundary in [("Seats GreaterThan 1", "1"), ("Seats LessThan 8", "8")]:
        seeds = rules[text].seeds
        assert [(s.case, s.value, s.status) for s in seeds] == [("limit", boundary, "UNCONFIRMED")]


@pytest.mark.parametrize("strict", [False, True])
def test_check_flags_only_changed_csharp_range_bounds(
    capsys: pytest.CaptureFixture[str], strict: bool
) -> None:
    minimum = ", MinimumIsExclusive = true"
    maximum = ", MaximumIsExclusive = true"
    booking_range(minimum + maximum if strict else "")
    plans(capsys, "seed", "/checkout", "--name", "pay")
    lower = ids("Seats GreaterThan 1" if strict else "Seats min 1")[0]
    upper = ids("Seats LessThan 8" if strict else "Seats max 8")[0]
    save(capsys, cases=[case("C1", lower), case("C2", upper)], rest=REST, final=True)
    for flags, exclusive in [
        ("", set()),
        (", MinimumIsExclusive=false, MaximumIsExclusive=false", set()),
        (minimum, {"C1"}),
        (maximum, {"C2"}),
        (minimum + maximum, {"C1", "C2"}),
    ]:
        booking_range(flags)
        shown = plans(capsys, "check", "pay")
        expected = {"C1", "C2"} - exclusive if strict else exclusive
        assert set(re.findall(r"Stale Case (\w+)", shown)) == expected, shown


def test_check_keeps_the_suggestions_for_a_moved_limit(capsys: pytest.CaptureFixture[str]) -> None:
    def checkout(*limits: int) -> None:
        inputs = "\n".join(f'<input name="seats" type="number" max={{{limit}}}/>' for limit in limits)
        Path("web/Checkout.tsx").write_text(f"export function Checkout() {{ return <>{inputs}</> }}")

    checkout(8, 12)
    plans(capsys, "seed", "/checkout", "--name", "pay")
    cases = []
    for limit in (8, 12):
        parent = ids(f"seats max {limit}")[0]
        for i, suffix in enumerate(("", ":max", ":above")):
            cases.append(case(f"C{limit}_{i}", parent + suffix))
    save(capsys, cases=cases, rest=REST, final=True)
    checkout(12, 14)
    shown = plans(capsys, "check", "pay")
    assert set(re.findall(r"Stale Case (\w+)", shown)) == {"C8_0", "C8_1", "C8_2"}
    assert shown.count("→ removed") == 3
    assert "New since the plan (3)" in shown
    assert "seats max 14 → try max 14" in shown and "seats max 14 → try above 15" in shown


@pytest.mark.parametrize("insert", [True, False])
def test_check_keeps_same_limit_when_another_step_appears_or_goes(
    capsys: pytest.CaptureFixture[str], insert: bool
) -> None:
    def checkout(both: bool) -> None:
        fields = "".join(
            f'<input name="seats" type="number" max="20" step="{step}"/>'
            for step in ((5, 1) if both else (1,))
        )
        Path("web/Checkout.tsx").write_text(f"export function Checkout() {{ return <>{fields}</> }}")

    checkout(not insert)
    plans(capsys, "seed", "/checkout", "--name", "pay")
    cases = []
    for row in ledger()["obligations"]:
        if "try above" in row["text"]:
            name = "Original" if "above 21" in row["text"] else "Other"
            cases.append(case(name, row["parent"], row["id"]))
    save(capsys, cases=cases, rest=REST, final=True)
    checkout(insert)
    shown = plans(capsys, "check", "pay")
    assert "Stale Case Original" not in shown and "above 21" not in shown
    assert "above 25" in shown
    assert ("Stale Case Other" in shown) != insert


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
    plans(capsys, "seed", "/checkout")
    plans(capsys, "seed", "/checkout")
    assert len(list(PLANS.glob("*.plan.json"))) == 3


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


@pytest.mark.parametrize("action", ["save", "confirm", "start"])
def test_a_command_stopped_while_saving_keeps_both_plan_files(
    capsys: pytest.CaptureFixture[str], action: str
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
    interrupted_saves.interrupted(PROGRAM, "after:pay.md", action, "pay", *args[action])
    assert {path: path.read_bytes() for path in PLANS.iterdir()} == before
    assert not Path(".dokimos/runs/one/report.jsonl").exists()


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


def test_plans_and_audit_refuse_a_recovery_they_cannot_verify(capsys: pytest.CaptureFixture[str]) -> None:
    drafted(capsys)
    crash("os.rename", "pay.md", "save", "pay", "--record", '{"notes":["recover me"]}')
    PLAN.write_text("{}")
    assert "Cannot recover" in plans(capsys, code=1)
    assert main(argv=["audit", "--detail"]) == 0
    assert json.loads(capsys.readouterr().out)["plans"]["partial"]


def test_rollback_protects_an_edit_during_run_start(capsys: pytest.CaptureFixture[str]) -> None:
    drafted(capsys)
    before = PLAN.read_bytes(), NOTE.read_bytes()
    interrupted_saves.interrupted(PROGRAM, "journal", "start", "pay", "--run", "one")
    assert (PLAN.read_bytes(), NOTE.read_bytes()) == before
    assert [p.read_text() for p in PLANS.glob("pay-edited-*.md")] == ["while starting"]


def test_a_crash_before_the_run_is_recorded_loses_neither(capsys: pytest.CaptureFixture[str]) -> None:
    """The link is saved first. A linked run without a journal ran nothing, so no case counts as done."""
    drafted(capsys)
    NOTE.write_text("before publish")
    crash("open", "report.jsonl", "start", "pay", "--run", "one")
    assert ledger()["run_ids"] == ["one"] and not Path(".dokimos/runs/one/report.jsonl").exists()
    waiting = plans(capsys, "start", "pay", "--emit-only", "--next-batch")
    assert '"selected":["C1","C2"]' in waiting and "Run one" in waiting
    assert "dokimos plans" in waiting
    assert "dokimos plans" in plans(capsys, "check", "pay", "--no-sync")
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
        ("confirm", [key], "[0]. Use only id, source,"),
        ("save", key, "the JSON. Use only obligations, cases,"),
        ("save", forged, "the JSON. Use only obligations, cases,"),
    ):
        shown = plans(capsys, action, "pay", "--record", json.dumps(data), code=1)
        assert f"Remove unknown field #1 from {location}" in shown and "hunter2" not in shown
    assert saved == (PLAN.read_bytes(), NOTE.read_bytes())
    for text in ('{"hunter2":1}', '{"cases":[{"id":"hunter2"}]}', '{"final":"hunter2"}', "hunter2", "[]"):
        shown = plans(capsys, "save", "pay", "--record", text, code=1)
        assert "hunter2" not in shown and "See skills/run/ledger.md." in shown
    for name in ("../pay", ".dokimos/config.toml", ".dokimos/plans/sub/pay.md", "absent"):
        plans(capsys, "save", name, "--record", "{}", code=1)
    assert "name" in plans(capsys, "seed", "/checkout", "--name", "../x", code=1)


@pytest.mark.parametrize(
    ("change", "hint"),
    [
        ({"transition": "hunter2"}, "at cases[0].transition. Supply true or false."),
        ({"pages": "hunter2"}, "at cases[0].pages. Supply an array."),
        ({"intent": "hunter2"}, "REPRODUCE, VERIFY FIX, CHECK BEHAVIOR, UNCONFIRMED."),
        ({"hunter2": 1}, "Remove unknown field #6 from cases[0]. Use only id, obligation_ids,"),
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
    assert "JSON at line 1, column 29. Supply" in plans(capsys, "save", "pay", "--record", broken, code=1)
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
    assert "automated 1" in save(capsys, notes=["Checked"])
    saved = PLAN.read_bytes(), NOTE.read_bytes()
    Path("specs/pay00.spec.ts").write_text("test('pays', async () => {})\n")
    assert "1 automated" in plans(capsys, "check", "pay")
    for update in ({"notes": ["Review"]}, {"dispositions": [ruling]}):
        refused = save(capsys, code=1, **update)
        assert seats in refused and "current assertion" in refused
        assert (PLAN.read_bytes(), NOTE.read_bytes()) == saved


@pytest.mark.parametrize("change", ["removed", "changed", "skipped"])
def test_final_save_rechecks_automated_rules_and_claims(
    capsys: pytest.CaptureFixture[str], change: str
) -> None:
    old, current = sorted(specs(2).values(), key=lambda cite: cite["file"])
    plans(capsys, "seed", "/checkout", "--name", "pay")
    seats = ids("seats max 8")[0]
    claims = [CLAIM | {"id": key, "page": "/checkout"} for key in ("R1", "R2")]
    rule = {"ids": [seats, "R1"], "disposition": "automated", "citation": old}
    kept = rule | {"ids": ["R2"], "citation": current}
    save(capsys, obligations=claims, dispositions=[rule, kept], rest=REST)
    draft = PLAN.read_bytes(), NOTE.read_bytes()
    spec = Path("specs/pay00.spec.ts")
    source = spec.read_text()
    spec.write_text(
        {
            "removed": "test('pays', async () => {})\n",
            "changed": source.replace("toBeVisible", "toBeHidden"),
            "skipped": source.replace("test(", "test.skip("),
        }[change]
    )
    for update in ({}, {"dispositions": [rule]}):
        refused = save(capsys, final=True, code=1, **update)
        assert seats in refused and "R1" in refused and "R2" not in refused
        assert "current assertion" in refused
        assert (PLAN.read_bytes(), NOTE.read_bytes()) == draft

    replacement = kept | {"ids": [seats]}
    changed = REST[0] | {"ids": ["R1"]}
    record = json.dumps({"final": True, "dispositions": [replacement, changed]})
    output, reads = command_reads(".spec.ts", "plans", "save", "pay", "--record", record)
    assert "(final)" in output and "automated 2" in output
    assert len(reads) == 1 and reads[0].endswith("pay01.spec.ts")


@pytest.mark.parametrize(
    "modifier",
    [
        "test.skip(true, 'later')",
        "test.fixme(true, 'later')",
        "test . skip(true)",
        "test/*note*/.fixme(true)",
        "test['skip'](true)",
        "test.skip(pending, 'later')",
        "test.fixme(({browserName}) => browserName === 'webkit', 'later')",
        "if (pending) test.skip()",
    ],
)
def test_automated_excludes_skipped_suites_and_keeps_enabled_siblings(
    capsys: pytest.CaptureFixture[str], modifier: str
) -> None:
    check = "expect(page.getByRole('main')).toBeVisible()"
    action = f"async ({{page}}) => {{ await page.goto('/checkout'); await {check} }}"
    Path("specs/pay.spec.ts").write_text(f"""test.describe('later', () => {{
  {modifier}
  test('pay', {action})
  test.describe('nested', () => test('receipt', {action}))
}})
test.describe('now', () => {{
  test.skip(false, 'ready')
  test('basket', {action})
}})
""")
    plans(capsys, "seed", "/checkout", "--name", "pay")
    with closing(db.connect(Path(".dokimos/state.db"))) as conn:
        inventory = read_inventory(conn, load_config(), ["/checkout"])
    tests = [test for page in inventory.pages if page.route == "/checkout" for test in page.tests]
    active = next(test for test in tests if test.title == "basket")
    rule = {"ids": [ids("seats max 8")[0]], "disposition": "automated"}
    for line in (3, 4, 8):
        cite = Citation("web:/checkout", active.file, line, active.revision, line, check)
        decision = rule | {"citation": msgspec.to_builtins(cite)}
        enabled = line == 8
        result = save(capsys, dispositions=[decision], rest=REST, final=True, code=0 if enabled else 1)
        assert ("automated 1" if enabled else "citation") in result
    assert [test.title for test in tests] == ["basket"]


def checkout_citation(
    capsys: pytest.CaptureFixture[str], exact: str
) -> tuple[Path, Citation, tuple[str, ...]]:
    Path("specs/main.spec.ts").write_text(
        "test('total', async ({page}) => {\n  await page.goto('/checkout')\n  " + exact + "\n})\n"
    )
    plans(capsys, "seed", "/checkout", "--name", "pay")
    path = Path(".dokimos/state.db")
    with closing(db.connect(path)) as conn:
        inventory = read_inventory(conn, load_config(), ["/checkout"])
    (test,) = [t for page in inventory.pages if page.route == "/checkout" for t in page.tests]
    return path, Citation("web:/checkout", test.file, 3, test.revision, 1, exact), test.checks


@pytest.mark.parametrize(
    ("title", "actual"),
    [
        ("'Order  details'", "await page.title()"),
        ('"Order\tdetails"', "await page.title()"),
        ("`Order\u00a0details`", "await page.title()"),
        ("`Order\ndetails`", "await page.title()"),
        ('"Order  details"', """(await page.title()).replace(/"/g, '')"""),
    ],
)
def test_automated_preserves_quoted_whitespace_in_summary_and_saved_citation(
    capsys: pytest.CaptureFixture[str], title: str, actual: str
) -> None:
    exact = f"expect({actual}).toBe({title})"
    wrapped = f"expect(\n    {actual.replace('await ', 'await  ')},\n  ).toBe(\n    {title},\n  )"
    path, citation, checks = checkout_citation(capsys, exact)
    wrong = msgspec.structs.replace(citation, check=" ".join(exact.split()))
    formatted = msgspec.structs.replace(citation, check=wrapped)
    cited = {"exact": citation, "wrapped": formatted, "wrong": wrong}
    assert pwtest.verify_citations(path, cited) == {"exact": True, "wrapped": True}
    single_line = exact.replace("\n", r"\n")
    assert checks == (single_line,)
    rule = {"ids": [ids("seats max 8")[0]], "disposition": "automated"}
    assert "citation" in save(capsys, dispositions=[rule | {"citation": msgspec.to_builtins(wrong)}], code=1)
    save(capsys, dispositions=[rule | {"citation": msgspec.to_builtins(formatted)}])
    (saved,) = [row["citation"] for row in ledger()["obligations"] if "citation" in row]
    assert saved["check"] == single_line
    assert "1 automated" not in plans(capsys, "check", "pay")


@pytest.mark.parametrize(
    ("value", "different"),
    [
        ("`Order\u2028details`", "`Order\ndetails`"),
        ("String.raw`Order\ndetails`", r"String.raw`Order\ndetails`"),
        (r"String.raw`Order\ndetails`", "String.raw`Order\ndetails`"),
    ],
)
def test_automated_cannot_substitute_another_line_separator(
    capsys: pytest.CaptureFixture[str], value: str, different: str
) -> None:
    exact = f"expect(await page.title()).toBe({value})"
    path, citation, _ = checkout_citation(capsys, exact)
    wrong = msgspec.structs.replace(citation, check=exact.replace(value, different))
    assert not pwtest.verify_citations(path, {"wrong": wrong})


@pytest.mark.parametrize(("separator", "second"), [(" ", 1), ("\n", 2)])
def test_automated_cannot_borrow_a_check_from_another_test(
    capsys: pytest.CaptureFixture[str], separator: str, second: int
) -> None:
    total = "expect(page.getByText('Total')).toBeVisible()"
    refund = "expect(page.getByText('Refund')).toBeVisible()"
    Path("specs/main.spec.ts").write_text(
        f"test('pay', async ({{page}}) => {{ await page.goto('/checkout'); await {total} }});{separator}"
        f"test('cart', async ({{page}}) => {{ await page.goto('/basket'); await {refund} }});"
    )
    plans(capsys, "seed", "/checkout", "--name", "pay")
    path = Path(".dokimos/state.db")
    with closing(db.connect(path)) as conn:
        inventory = read_inventory(conn, load_config(), ["/checkout", "/basket"])
    tests = {page.route: test for page in inventory.pages for test in page.tests}
    pay, cart = tests["/checkout"], tests["/basket"]
    assert (pay.checks, cart.checks) == ((total,), (refund,))
    checkout = Citation("web:/checkout", pay.file, 1, pay.revision, 1, total)
    basket = Citation("web:/basket", cart.file, second, cart.revision, second, refund)
    borrowed = msgspec.structs.replace(checkout, line=second, check=refund)
    reverse = msgspec.structs.replace(basket, line=1, check=total)
    cited = {"pay": checkout, "cart": basket, "borrowed": borrowed, "reverse": reverse}
    rule = {"ids": [ids("seats max 8")[0]], "disposition": "automated"}
    wrong = rule | {"citation": msgspec.to_builtins(borrowed)}
    assert "citation" in save(capsys, dispositions=[wrong], rest=REST, final=True, code=1)
    assert pwtest.verify_citations(path, cited) == ({} if second == 1 else {"pay": True, "cart": True})
    if second == 2:
        valid = rule | {"citation": msgspec.to_builtins(checkout)}
        assert "automated 1" in save(capsys, dispositions=[valid], rest=REST, final=True)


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
    files = specs(21)
    cited = {key: Citation(**value) for key, value in files.items()}
    found = pwtest.verify_citations(Path(".dokimos/state.db"), cited)
    assert sorted(map(str, found.values())) == ["None"] + ["True"] * 20
    plans(capsys, "seed", "/checkout", "--name", "pay")
    names = [row["id"] for row in ledger()["obligations"]][:21]
    rulings = [
        {"ids": [name], "disposition": "automated", "citation": files[file]}
        for name, file in zip(names, sorted(files), strict=True)
    ]
    shown = save(capsys, dispositions=rulings)
    assert "automated 20" in shown and "1 citation" in shown and "20 test files" in shown
    save(capsys, dispositions=rulings[-1:], rest=REST)
    over_limit = save(capsys, final=True, code=1)
    assert f"not checked for {names[-1]}" in over_limit and "current assertion" not in over_limit
    Path("specs/pay00.spec.ts").write_text("test('pays', async () => {})\n")
    refused = save(capsys, final=True, code=1)
    assert f"current assertion for {names[0]}" in refused
    assert f"not checked for {names[-1]}" in refused and "20 test files" in refused
    replace = rulings[1] | {"ids": [names[0], names[-1]]}
    assert "automated 21" in save(capsys, final=True, dispositions=[replace])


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
    ("status", "goal", "expected", "basis"),
    [
        ("In QA", "auto", "VERIFY FIX", "app.revision"),
        ("Done", "REPRODUCE", "REPRODUCE", "User"),
        ("Open", "VERIFY FIX", "VERIFY FIX", "User"),
    ],
)
def test_the_chosen_goal_fills_and_overrides_saved_cases(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    status: str,
    goal: str,
    expected: str,
    basis: str,
) -> None:
    jira(monkeypatch)
    fields = dict(summary="Please VERIFY FIX on /checkout", issuetype="Bug", status=status)
    Path("calls.json").write_text(json.dumps({"fields": fields}))
    cfg = Path(".dokimos/config.toml")
    cfg.write_text(cfg.read_text().replace("[app]", '[app]\nrevision="r1"'))
    fixture_git(Path("web").resolve(), "commit", "--allow-empty", "-m", "PROJ-7 fix rolled back")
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
        ("GitLab", "PROJ-7 fix deferred"),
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


GIT_FIX = "fix(pay): PROJ-7 checkout"
GIT_REVERT = f'Revert "{GIT_FIX}"'


@pytest.mark.parametrize(
    ("subjects", "expected"),
    [
        (("PROJ-7 fix deferred to next release",), "REPRODUCE"),
        (("PROJ-7 fix not included",), "REPRODUCE"),
        (("PROJ-7 fix rolled back",), "REPRODUCE"),
        (("fix(pay): PROJ-7 deferred loading",), "VERIFY FIX"),
        (("fix(rollback): PROJ-7 payment",), "VERIFY FIX"),
        ((GIT_FIX, "PROJ-7 fix rolled back"), "REPRODUCE"),
        ((GIT_FIX, GIT_REVERT), "REPRODUCE"),
        ((GIT_FIX, GIT_REVERT, "PROJ-7 fix payment"), "VERIFY FIX"),
        ((GIT_FIX, GIT_REVERT, f'Revert "{GIT_REVERT}"'), "VERIFY FIX"),
        ((GIT_FIX, GIT_REVERT, f'Reapply "{GIT_FIX}"'), "VERIFY FIX"),
        ((GIT_FIX, 'Revert "docs: PROJ-7 checkout"'), "VERIFY FIX"),
        ((GIT_FIX, 'Revert "fix: PROJ-70 (see PROJ-7)"'), "VERIFY FIX"),
        (("fix: PROJ-70 (see PROJ-7)",), "REPRODUCE"),
    ],
)
def test_local_fix_history_keeps_affected_pages_when_the_fix_is_absent(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    subjects: tuple[str, ...],
    expected: str,
) -> None:
    jira(monkeypatch)
    fields = dict(summary="Payment issue", issuetype="Bug", status="Open")
    Path("calls.json").write_text(json.dumps({"fields": fields}))
    cfg = Path(".dokimos/config.toml")
    cfg.write_text(cfg.read_text().replace("[app]", '[app]\nrevision="v2"'))
    web = Path("web").resolve()
    fixture_git(web, "add", "Checkout.tsx")
    for subject in subjects:
        fixture_git(web, "commit", "--allow-empty", "-m", subject)
    context(capsys, "PROJ-7", "--seed", "pay", "--goal", "auto")
    intent, basis = ledger()["default_goal"]
    assert intent == expected
    assert ("linked Git fix" in basis) == (expected == "VERIFY FIX")
    assert ids("seats max 8")


@pytest.mark.parametrize(
    ("changes", "subject", "goal", "looks"),
    [
        ({}, "Start", "auto", True),
        ({}, "Start", "REPRODUCE", False),
        ({"issuetype": "Task"}, "Start", "auto", False),
        ({"status": "In QA"}, "Start", "auto", False),
        ({"resolution": {"name": "Fixed"}}, "Start", "auto", False),
        ({}, "fix: PROJ-7", "auto", False),
    ],
)
def test_gitlab_is_read_only_when_nothing_else_settles_the_goal(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    changes: dict[str, object],
    subject: str,
    goal: str,
    looks: bool,
) -> None:
    from test_gitlab import serve_versions

    jira(monkeypatch)
    fields = {"summary": "Pay on /checkout", "issuetype": "Bug", "status": "Open"} | changes
    Path("calls.json").write_text(json.dumps({"fields": fields}))
    serve_versions(tmp_path, monkeypatch)
    glab = Path("glab")
    glab.write_text(glab.read_text().replace("#!/bin/sh\n", f"#!/bin/sh\necho read >> '{tmp_path}/looked'\n"))
    fixture_git(Path("web").resolve(), "add", ".")
    fixture_git(Path("web").resolve(), "commit", "-m", subject)
    context(capsys, "PROJ-7", "--seed", "pay", "--goal", goal)
    assert ledger()["default_goal"] and Path("looked").exists() == looks


@pytest.mark.parametrize(
    ("rule", "expected", "control", "numeric"),
    [
        ("seats max 8", "Choose at most 8 seats", '<input type="text" name="seats" maxLength={8}/>', False),
        ("seats min 8", "Choose at least 8 seats", '<textarea name="seats" minLength={8}/>', False),
        ("seats max 8", "seats max 8", '<textarea name="seats" maxLength={8}/>', False),
        ("seats min 0", "Choose at least 0 seats", '<input name="seats" min="0"/>', False),
        ("seats max 8", "Choose at most 8 seats", '<input type="number" name="seats" max="8"/>', True),
        ("seats min 8", "Choose at least 8 seats", '<input type="number" name="seats" min="8"/>', True),
        *(
            (f"{name} max 8", f"{name} max 8", f'<input type="text" name="{name}" maxLength={{8}}/>', False)
            for name in ("seat count", "seat-count", "seats.total")
        ),
        ("seat count max 8", "seat count max 8", '<input type="number" name="seat count" max="8"/>', True),
    ],
)
def test_ticket_and_code_requires_a_current_numeric_seat_limit(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    rule: str,
    expected: str,
    control: str,
    numeric: bool,
) -> None:
    def checkout(field: str) -> None:
        Path("web/Checkout.tsx").write_text(f"export function Checkout() {{ return {field} }}")

    jira(monkeypatch)
    issue = {
        "key": "PROJ-7",
        "self": "https://jira.example.test/rest/api/3/issue/PROJ-7",
        "fields": {"description": f"Open /checkout\n{expected}"},
    }
    Path("calls.json").write_text(json.dumps(issue))
    checkout(control)
    plans(capsys, "seed", "PROJ-7", "--name", "pay")
    claim = {"id": "T1", "text": expected, "origin": "jira"}
    link = ids(rule)[0]
    row = case("C1", "T1", link, status="UNCONFIRMED", expected=expected, infer=True)
    save(capsys, obligations=[claim], cases=[row], rest=REST, final=True)
    if numeric:
        plans(capsys, "start", "pay", "--run", "first", "--command", "test")
        assert not load_run("first").start.questions
        source = ledger()["inferred"]["C1"]
        assert all(s in source for s in ("Ticket + Code", "PROJ-7", "description", "Checkout.tsx", rule))
        finish("first", "C1", rule="Ticket + Code", source=source, expected=expected)
        assert load_run("first").verdict("C1") == "PASS"
        checkout(control.replace('type="number"', 'type="text"').replace('="8"', 'Length="8"'))
    plans(capsys, "start", "pay", "--run", "trial", "--command", "test")
    assert load_run("trial").start.questions
    assert not ledger().get("inferred")


@pytest.mark.parametrize("source", ["description", "comment"])
@pytest.mark.parametrize(
    "opening,closing",
    [("", ""), ("```", "```"), ("~~~text", "~~~~"), ("{code}", "{code}"), ("Log: {code:json}", "end{code}")],
)
def test_ticket_and_code_needs_prose_outside_a_code_block(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    source: str,
    opening: str,
    closing: str,
) -> None:
    jira(monkeypatch)
    expected = "Choose at most 8 seats"
    route = "Open /checkout"

    def ticket(before: str, after: str) -> None:
        sample = f"Sample output\n{expected}"
        body: object
        if opening:
            body = f"{before}\n{opening}\n{sample}\n{closing}\n{after}".replace("\n", "\r\n")
        else:
            blocks = [("paragraph", before), ("codeBlock", sample), ("paragraph", after)]
            content = [dict(type=kind, content=[dict(type="text", text=text)]) for kind, text in blocks]
            body = dict(type="doc", version=1, content=content)
        fields: dict[str, object] = {"description": route}
        fields[source] = body if source == "description" else [dict(body=body)]
        issue = dict(key="PROJ-7", self="https://jira.example.test/rest/api/3/issue/PROJ-7", fields=fields)
        Path("calls.json").write_text(json.dumps(issue))

    ticket(route, "Continue to payment")
    packet, _ = context(capsys, "PROJ-7", "--seed", "pay")
    assert all(text in packet for text in (route, "Sample output", expected, "Continue to payment"))
    claim = {"id": "T1", "text": expected, "origin": "jira"}
    row = case("C1", "T1", ids("seats max 8")[0], status="UNCONFIRMED", expected=expected, infer=True)
    save(capsys, obligations=[claim], cases=[row], rest=REST, final=True)
    plans(capsys, "start", "pay", "--run", "example", "--command", "test")
    assert load_run("example").start.questions and not ledger().get("inferred")

    for before, after, line in [(expected, route, 1), (route, expected, 6 if opening else 4)]:
        ticket(before, after)
        run = f"prose-{line}"
        plans(capsys, "start", "pay", "--run", run, "--command", "test")
        assert not load_run(run).start.questions
        assert f"{source} line {line}" in ledger()["inferred"]["C1"]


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


@pytest.mark.parametrize(
    "variant",
    [
        "partial comments",
        "earlier conflict",
        "display conflict",
        "contracted conflict",
        "struck",
        "status badge",
        "opposite",
        "stale",
        "missing",
        "strict",
        "source",
        "same file",
        "shared line",
        "rerouted",
        "refresh failed",
        "changed",
        "dotfile",
    ],
)
def test_ticket_and_code_requires_both_current_sources(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, variant: str
) -> None:
    calls = jira(monkeypatch)
    expected = "Choose at most 8 seats"
    code = {}
    if variant not in ("opposite", "stale", "missing", "strict", "earlier conflict"):
        expected = "Display the basket summary"
        code = {
            "code": {"file": "web:Checkout.tsx", "line": 10, "text": "return <main><h2>Basket summary</h2>"}
        }
        if variant == "shared line":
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
        elif variant == "dotfile":
            Path("web/.hidden.tsx").write_text(CHECKOUT)
            code["code"]["file"] = "web:.hidden.tsx"
    elif variant == "opposite":
        expected = "Choose at least 8 seats"
    issue: dict[str, Any] = {
        "key": "PROJ-7",
        "self": "https://jira.example.test/rest/api/3/issue/PROJ-7",
        "fields": {"description": f"Open /checkout\n{expected}"},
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
                steps="Open /checkout",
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
    plans(capsys, "start", "pay", "--run", "trial", "--command", "test")
    start = load_run("trial").start
    if variant == "partial comments":
        assert calls.read_text().splitlines() == ["read", "read"]
    assert bool(start.questions) == (variant != "source")
    assert bool(ledger().get("inferred")) == (variant == "source")


@pytest.mark.parametrize(
    ("comments", "complete"),
    [
        ([("10", "A"), ("10", "A")], False),
        ([("10", "A"), ("10", "Edited"), ("20", "A")], False),
        ([("10", "A"), ("10", "A"), ("20", "A")], True),
    ],
)
def test_plan_start_requires_distinct_consistent_jira_comments(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    comments: list[tuple[str, str]],
    complete: bool,
) -> None:
    calls = jira(monkeypatch)
    expected = "Choose at most 8 seats"
    page = dict(total=2, comments=[dict(id=ident, body=body) for ident, body in comments])
    issue = {
        "key": "PROJ-7",
        "self": "https://jira.example.test/rest/api/3/issue/PROJ-7",
        "fields": {"description": f"Open /checkout\n{expected}", "comment": page},
    }
    Path("calls.json").write_text(json.dumps(issue))
    plans(capsys, "seed", "PROJ-7", "--name", "pay")
    claim = {"id": "T1", "text": expected, "origin": "jira"}
    row = case("C1", "T1", ids("seats max 8")[0], status="UNCONFIRMED", expected=expected, infer=True)
    save(capsys, obligations=[claim], cases=[row], rest=REST, final=True)
    plans(capsys, "start", "pay", "--run", "trial", "--command", "test")
    assert bool(load_run("trial").start.questions) != complete
    assert bool(ledger().get("inferred")) == complete
    assert calls.read_text().splitlines() == ["read", "read"]


def test_a_run_start_saves_criteria_and_matches_from_one_ticket_read(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = jira(monkeypatch)
    cfg = Path(".dokimos/config.toml")
    trusted = 'trusted_criteria_site="https://jira.example.test"\ntrusted_criteria=["section"]'
    cfg.write_text(cfg.read_text().replace("[jira]", f"[jira]\n{trusted}"))
    issue = {
        "key": "PROJ-7",
        "self": "https://jira.example.test/rest/api/3/issue/PROJ-7",
        "fields": {"description": "Open /checkout\nDisplay the basket summary"},
    }
    Path("calls.json").write_text(json.dumps(issue))
    plans(capsys, "seed", "PROJ-7", "--name", "pay")
    row = case("C1", "T1", status="UNCONFIRMED", expected="Display the basket summary", infer=True)
    code = {"file": "web:Checkout.tsx", "line": 10, "text": "return <main><h2>Basket summary</h2>"}
    claim = {"id": "T1", "text": "Display the basket summary", "origin": "jira"}
    save(capsys, obligations=[claim], cases=[row | {"code": code}], rest=REST, final=True)
    calls.write_text("")
    plans(capsys, "start", "pay", "--run", "trial", "--command", "test")
    assert calls.read_text() == "read\n"
    saved = load_run("trial").start.jira
    assert saved and set(saved.inferred) == {"C1"}


def test_the_source_line_limit_reaches_the_report_and_handoff_without_blocking(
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
    gap = "Gap: checked 20 source lines. Further source checks need confirmation."
    summary, _, body, _ = output.splitlines()
    shown, start = json.loads(body), load_run("trial").start
    assert summary.startswith("Started trial") and gap in shown["gaps"] and gap in start.gaps
    key = f"g{start.gaps.index(gap) + 1}"
    assert shown["advisories"][key] == start.advisories[key] == "lead"
    source = ledger()["inferred"]["C3"]
    finish("trial", "C3", rule="Ticket + Code", expected=expected, source=source)
    assert load_run("trial").verdict("C3") == "PASS"
    capsys.readouterr()
    assert main(argv=["report", "trial"]) == 0
    report = capsys.readouterr().out
    assert f'"{key} lead":"{gap}"' in report and report.count(gap) == 1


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


@pytest.mark.parametrize(
    ("before", "after", "selected"),
    [
        (["/basket/:id"], ["/basket/:order/"], ["C1"]),
        (["/basket/:id", "/summary"], ["/basket/:order/", "/summary"], ["C1"]),
        (["web:/basket/:id"], ["other:/basket/:id"], ["C1", "C2"]),
    ],
)
def test_resume_rechecks_only_changed_pages_of_a_shared_rule(
    capsys: pytest.CaptureFixture[str], before: list[str], after: list[str], selected: list[str]
) -> None:
    Path("web/shop_routes.tsx").write_text(ROUTES.replace("/basket", "/basket/:id"))
    plans(capsys, "seed", "web:Panel.tsx", "--name", "pay")
    owner = ids("Panel displays owner")[0]
    cases = [
        case("C1", owner, pages=["/checkout", "/basket/:id"]),
        case("C2", owner, pages=before, steps="Verify the basket owner"),
    ]
    save(capsys, cases=cases, rest=REST, final=True)
    plans(capsys, "start", "pay", "--run", "one")
    finish("one", "C1")
    finish("one", "C2", first=2, route="/basket/:id")
    Path("web/Checkout.tsx").write_text(CHECKOUT.split("\n", 1)[1].replace("<Panel/>", "null"))
    plans(capsys, "seed", "web:Panel.tsx", "--name", "other")
    cases[1]["pages"] = after
    update = {"cases": cases, "rest": REST, "final": True}
    plans(capsys, "save", "other", "--record", json.dumps(update))
    shown = plans(capsys, "start", "other", "--emit-only", "--prior-runs", "one")
    assert json.loads(shown.splitlines()[1])["selected"] == selected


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
