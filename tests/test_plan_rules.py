"""Pure Test Plan rules, tested in memory: Case Intent, Ticket + Code evidence and the runner handoff."""

from collections.abc import Callable
from typing import Any, Literal

import msgspec
import pytest

from dokimos.core import SettingsError
from dokimos.core.config import App, GitLab, GitLabComponent, SourceLine, WorkspaceConfig
from dokimos.core.plan import (
    BatchRequest,
    CoverageLedger,
    Inference,
    TicketFacts,
    case_intent,
    match_evidence,
    runner_handoff,
    select_batch,
)
from dokimos.core.report import Intent, RecordResult
from test_plan_ledger import case, inventory, planned, rule, save, seeded

SITE = "https://app.example.test"


def workspace(revision: str = "", *, gitlab: bool = False) -> WorkspaceConfig:
    components = (GitLabComponent("web", "gitlab.example.test", "team/web", "staging"),) if gitlab else ()
    return WorkspaceConfig(App(SITE, revision=revision), gitlab=GitLab(components=components))


@pytest.mark.parametrize(
    ("kind", "status", "resolution", "revision", "goal", "expected", "basis"),
    [
        ("Task", "Open", "", "", "auto", "CHECK BEHAVIOR", "Inferred from Jira Task (Open)"),
        ("Story", "Done", "Fixed", "r1", "auto", "CHECK BEHAVIOR", "Inferred from Jira Story (Done)"),
        (
            "Bug",
            "In QA",
            "",
            "r1",
            "auto",
            "VERIFY FIX",
            "Inferred from Jira Bug (In QA), app.revision configured",
        ),
        (
            "Defect",
            "Open",
            "Fixed",
            "r1",
            "auto",
            "VERIFY FIX",
            "Inferred from Jira Defect (Open), resolution Fixed, app.revision configured",
        ),
        (
            "Bug",
            "Ready for QA",
            "",
            "",
            "auto",
            "CHECK BEHAVIOR",
            "Inferred from Jira Bug (Ready for QA), no version source",
        ),
        (
            "Bug",
            "Not ready for QA",
            "",
            "r1",
            "auto",
            "CHECK BEHAVIOR",
            "Inferred from Jira Bug (Not ready for QA), unfamiliar status",
        ),
        ("Bug", "Open", "", "r1", "auto", "REPRODUCE", "Inferred from Jira Bug (Open)"),
        ("Bug", "Done", "", "r1", "REPRODUCE", "REPRODUCE", "User command"),
        ("Bug", "Open", "", "", "VERIFY FIX", "VERIFY FIX", "User command"),
        ("", "", "", "", "auto", "CHECK BEHAVIOR", "Inferred from Jira unknown type (unknown status)"),
    ],
)
def test_ticket_metadata_chooses_the_goal(
    kind: str, status: str, resolution: str, revision: str, goal: str, expected: str, basis: str
) -> None:
    facts = TicketFacts("PROJ-7", kind, status, resolution)
    chosen = msgspec.convert(goal, Intent | Literal["auto"])
    assert case_intent(facts, chosen, workspace(revision)) == (expected, basis)


def test_a_linked_fix_turns_an_open_bug_into_a_fix_check() -> None:
    bug = TicketFacts("PROJ-7", "Bug", "Open")
    linked = "linked GitLab deployment web abc"
    basis = f"Inferred from Jira Bug (Open), {linked}"
    assert case_intent(bug, "auto", workspace(gitlab=True), linked) == (
        "VERIFY FIX",
        f"{basis}, GitLab configured",
    )
    assert case_intent(bug, "auto", workspace(), linked) == ("CHECK BEHAVIOR", f"{basis}, no version source")


@pytest.mark.parametrize("goal", ["auto", "REPRODUCE"])
def test_a_goal_needs_a_ticket(goal: Literal["auto", "REPRODUCE"]) -> None:
    with pytest.raises(SettingsError, match="Use --goal with a ticket key"):
        case_intent(TicketFacts("", "Bug", "Open"), goal, workspace())


@pytest.mark.parametrize(
    ("facts", "wanted"),
    [
        (("PROJ-7", "Bug", "Open"), True),
        (("PROJ-7", "Defect", "Parked"), True),
        (("PROJ-7", "Task", "Open"), False),
        (("PROJ-7", "Bug", "In QA"), False),
        (("PROJ-7", "Bug", "Open", "Fixed"), False),
        (("", "Bug", "Open"), False),
    ],
)
def test_only_an_unsettled_bug_wants_a_linked_deployment(facts: tuple[str, ...], wanted: bool) -> None:
    assert TicketFacts(*facts).needs_fix_link() is wanted


SEATS, LIMIT = rule("seats", "max", "8"), "Choose at most 8 seats"
LABEL, SHOWN = "return <main><h2>Basket summary</h2>", "Display the basket summary"
SKIPPED = "Gap: checked 20 source lines. Further source checks need confirmation."


def cited(count: int = 1, claim: str = SHOWN, text: str = LABEL, **changes: Any) -> CoverageLedger:
    """A plan whose cases each pair one ticket line with one source line."""
    options = {"status": "UNCONFIRMED", "pages": ["/checkout"], "expected": claim, "infer": True} | changes
    code = {"file": "web:Checkout.tsx", "line": 10, "text": text}
    cases = [case(f"C{i}", "T1", **options, code=code) for i in range(1, count + 1)]
    return save(seeded(), obligations=[{"id": "T1", "text": claim, "origin": "jira"}], cases=cases)[0]


def matched(
    ledger: CoverageLedger,
    claim: str = SHOWN,
    current: Callable[[SourceLine, int], bool | None] | None = None,
) -> Inference:
    return match_evidence(
        ledger, inventory(), {claim: "PROJ-7 description line 2"}, current or (lambda *_: True)
    )


def test_a_mapped_rule_supports_only_the_exact_current_ticket_line() -> None:
    claims = [{"id": "T1", "text": LIMIT, "origin": "jira"}]
    row = case("C1", "T1", SEATS.id, status="UNCONFIRMED", pages=["/checkout"], expected=LIMIT, infer=True)
    ledger, _ = save(seeded(SEATS), obligations=claims, cases=[row])
    lines = {LIMIT: "PROJ-7 comment line 1"}
    citation = f"Ticket + Code · PROJ-7 comment line 1 · web:Checkout.tsx:1 · seats max 8 ({SEATS.digest})"

    def found(today: Any, said: dict[str, str]) -> dict[str, tuple[str, str]]:
        return match_evidence(ledger, today, said, lambda *_: None).matches

    assert found(inventory(SEATS), lines) == {"C1": (LIMIT, citation)}
    assert not found(inventory(SEATS), {})
    assert not found(inventory(rule("seats", "max", "9")), lines)
    for claim in ("Choose at least 8 seats", "Choose at most 8 coupons"):
        other, _ = save(
            seeded(SEATS), obligations=[claims[0] | {"text": claim}], cases=[row | {"expected": claim}]
        )
        assert not match_evidence(other, inventory(SEATS), {claim: "PROJ-7"}, lambda *_: None).matches


@pytest.mark.parametrize(
    ("claim", "text", "changes"),
    [
        (SHOWN, "const basketSummary = data", {}),
        (SHOWN, "return <h2>Basket summary unavailable</h2>", {}),
        (SHOWN, "return <h2>Basket charge summary</h2>", {}),
        ("Hide the basket summary", LABEL, {}),
        ("Display 2 basket summary rows", LABEL, {}),
        (SHOWN, LABEL, {"steps": ""}),
        (SHOWN, LABEL, {"infer": False}),
        (SHOWN, LABEL, {"protected": True}),
        (SHOWN, LABEL, {"pages": ["/basket"]}),
    ],
)
def test_a_source_line_supports_only_the_label_it_shows(
    claim: str, text: str, changes: dict[str, Any]
) -> None:
    assert matched(cited()).matches == {
        "C1": (SHOWN, f"Ticket + Code · PROJ-7 description line 2 · web:Checkout.tsx:10 · {LABEL}")
    }
    assert not matched(cited(claim=claim, text=text, **changes), claim).matches


def test_a_changed_source_line_supports_nothing() -> None:
    assert not matched(cited(), current=lambda *_: False).matches


@pytest.mark.parametrize(("count", "gap"), [(20, ""), (21, SKIPPED), (23, SKIPPED)])
def test_source_checks_stop_at_twenty_lines_with_one_lead(count: int, gap: str) -> None:
    opened: list[int] = []

    def current(_: SourceLine, declaration: int) -> bool:
        opened.append(declaration)
        return True

    found = matched(cited(count), current=current)
    assert opened == [1] * 20
    assert set(found.matches) == {f"C{i}" for i in range(1, 21)}
    assert [(lead.text, lead.advisory) for lead in found.leads] == ([(gap, "lead")] if gap else [])


def test_an_ineligible_citation_does_not_count_towards_the_limit() -> None:
    answers = iter([None, *[True] * 20])
    found = matched(cited(21), current=lambda *_: next(answers))
    assert set(found.matches) == {f"C{i}" for i in range(2, 22)} and not found.leads


def test_the_source_line_limit_is_an_advisory_of_the_started_run() -> None:
    ledger, _ = save(cited(21), final=True)
    picked = select_batch(ledger, BatchRequest(command="test"), inferred=matched(ledger))
    start = picked.start
    (key,) = (key for key, kind in start.advisories.items() if kind == "lead")
    assert start.gaps[int(key[1:]) - 1] == SKIPPED and start.gaps.count(SKIPPED) == 1
    assert set(picked.ledger.inferred) == {f"C{i}" for i in range(1, 21)}
    assert [question.partition(":")[0] for question in start.questions] == ["C21"]
    assert all(gap.text != SKIPPED for gap in picked.ledger.gaps)


def outside(count: int) -> CoverageLedger:
    """A plan with one Test Case and `count` checks for another tool."""
    claims = [{"id": f"X{i}", "text": f"Load {i}", "origin": "ai"} for i in range(count)]
    ruling = {"disposition": "outside_browser", "outside": "manual", "reason": "Needs load"}
    ruled = [ruling | {"ids": [claim["id"] for claim in claims]}] if claims else []
    return save(planned(), obligations=claims, dispositions=ruled)[0]


def test_a_handoff_names_only_what_the_runner_needs() -> None:
    picked = select_batch(outside(1), BatchRequest())
    row = {
        "id": "C1",
        "obligation_ids": ["R1"],
        "status": "PLANNED",
        "intent": "CHECK BEHAVIOR",
        "priority": "P1",
        "source": "User this run",
        "pages": ["/checkout"],
        "steps": "Open the form for C1",
        "expected": "C1 is shown",
    }
    plain = {
        "run": "one",
        "plan": ".dokimos/plans/p.md",
        "plan_build": "0.1 build=x",
        "cases": [row],
        "deferred": {},
        "gaps": [],
        "questions": [],
        "notes": [],
        "outside_browser": [{"check": "Load 0", "with": "manual", "reason": "Needs load"}],
    }
    assert msgspec.json.encode(runner_handoff("one", picked, RecordResult())) == msgspec.json.encode(plain)


def test_a_handoff_adds_what_the_start_recorded_in_a_stable_order() -> None:
    ledger, _ = save(cited(21), final=True)
    picked = select_batch(ledger, BatchRequest(command="test"), inferred=matched(ledger))
    recorded = RecordResult(configured_revision="r1", started_ms=5)
    shown = msgspec.to_builtins(runner_handoff("one", picked, recorded))
    assert list(shown) == [
        "run",
        "started_ms",
        "plan",
        "plan_build",
        "cases",
        "deferred",
        "gaps",
        "advisories",
        "questions",
        "inferred",
        "configured_revision",
        "notes",
        "outside_browser",
    ]
    assert SKIPPED in shown["gaps"] and "lead" in shown["advisories"].values()
    assert (shown["started_ms"], shown["configured_revision"]) == (5, "r1")
    assert not shown["outside_browser"]


@pytest.mark.parametrize(("count", "omitted"), [(100, None), (101, 1), (130, 30)])
def test_a_handoff_bounds_the_outside_checks(count: int, omitted: int | None) -> None:
    picked = select_batch(outside(count), BatchRequest())
    shown = msgspec.to_builtins(runner_handoff("one", picked, RecordResult()))
    assert [row["check"] for row in shown["outside_browser"]] == [f"Load {i}" for i in range(100)]
    assert shown.get("outside_browser_omitted") == omitted


def test_a_case_that_cannot_run_reaches_the_runner_as_blocked() -> None:
    ledger, _ = save(cited(steps=""), final=True)
    picked = select_batch(ledger, BatchRequest(command="test"))
    shown = msgspec.to_builtins(runner_handoff("one", picked, RecordResult()))
    assert shown["cases"][0]["status"] == "BLOCKED" and "steps" in shown["cases"][0]["reason"]
    assert picked.ledger.cases[0].status == "UNCONFIRMED"
