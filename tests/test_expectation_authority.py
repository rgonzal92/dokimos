"""ADR-0015: a record keeps its rule only while the approved source still supports it."""

import asyncio
import json
from collections.abc import Callable
from pathlib import Path

import msgspec
import pytest

from dokimos.core import SettingsError
from dokimos.core.config import App, WorkspaceConfig
from dokimos.core.models import Act, MacroStep, StepResult
from dokimos.core.report import (
    UNAVAILABLE_AUTHORITY,
    ApprovedGeneralQA,
    Assessment,
    AttemptOutcome,
    AttemptRequest,
    Batch,
    Case,
    Decision,
    DeploymentHistory,
    ExpectationAuthority,
    GeneralQA,
    Input,
    JiraCriterion,
    JiraTicketCriteria,
    Live,
    RefreshJira,
    ReportEnv,
    Review,
    ScreenshotCapture,
    Start,
    Visit,
    execute_batch,
    load_run,
    read_report,
    record_event,
    record_group,
)
from recorded_checks import PNG

SITE = "https://app.example.test"
JIRA = "https://jira.example.test"
CITED = f"jira {JIRA} INV-1 section 0123456789abcdef"
RULE = "Ignore http errors"
GRANT = "0123456789abcdef" * 4
SEEN = GeneralQA(SITE, "Viewer", "v1", ("Ready", "Signed in"))
REVIEWED = ApprovedGeneralQA(GRANT, "Render", ("/orders",), GeneralQA(SITE, "Viewer", "v1", ("Ready",)))
QA_GAP = "General QA Requirement unavailable or outside scope. Verify approval and conditions."
NOW = 1_700_000_000_000


def raises(error: Exception) -> Callable[..., int]:
    def lookup(*_: object) -> int:
        raise error

    return lookup


def general(*rules: ApprovedGeneralQA) -> ExpectationAuthority:
    return ExpectationAuthority(general_qa=lambda: rules)


def jira(*claims: tuple[str, str, str], site: str = JIRA) -> ExpectationAuthority:
    ticket = JiraTicketCriteria(site, tuple(JiraCriterion(*c) for c in claims))
    return ExpectationAuthority(jira_criteria=lambda key: ticket if key == "INV-1" else JiraTicketCriteria())


APPROVED = {"general": general(REVIEWED), "jira": jira(("Approved", CITED, RULE))}
BROKEN = [
    UNAVAILABLE_AUTHORITY,
    *(
        ExpectationAuthority(raises(e), raises(e), raises(e))  # type: ignore[arg-type]  # they only raise
        for e in (OSError("disk /private"), ValueError("bad"))
    ),
]


@pytest.fixture
def env(tmp_path: Path) -> ReportEnv:
    (tmp_path / ".dokimos").mkdir(mode=0o700)
    return ReportEnv(
        workspace=tmp_path,
        config=lambda _: WorkspaceConfig(App(SITE)),
        build=lambda: "build1",
        now_ns=lambda: NOW * 1_000_000,
    )


def begin(env: ReportEnv, kind: str, **changes: object) -> None:
    target = "Render" if kind == "general" else RULE
    case = Case("C1", "CHECK BEHAVIOR", [target], ["/orders"], ["Ready"])
    case = msgspec.structs.replace(case, **changes)
    other = Case("C2", "CHECK BEHAVIOR", ["Show ID"], ["/orders"], [])
    start = Start("run", "INV-1", [*case.criteria, "Show ID"], case.pages, [case, other], ["C1", "C2"])
    start = msgspec.structs.replace(
        start, pages=sorted({*case.pages, "/orders"}), questions=["Threshold?"], requirements={"q1": "C1"}
    )
    record_event("trial", start, env=env)


def decision(kind: str, **changes: object) -> Decision:
    made = Decision("C1", 1, "Checked", authorized=True, verified=True, rule="Current")
    if kind == "general":
        made = msgspec.structs.replace(made, source=GRANT, expected="Render", general=SEEN)
    else:
        made = msgspec.structs.replace(made, source=CITED, expected=RULE)
    return msgspec.structs.replace(made, **changes)


def batch(attempt: int = 1, revision: str = "v1") -> Batch:
    return Batch("C1", attempt, revision, "item1")


def saved(env: ReportEnv) -> list[dict[str, object]]:
    lines = (env.runs / "trial/report.jsonl").read_text().splitlines()
    return [json.loads(line)[1] for line in lines]


def refuse(env: ReportEnv, event: Input, authority: ExpectationAuthority, message: str) -> None:
    before = saved(env)
    with pytest.raises(SettingsError, match=message):
        record_event("trial", event, authority=authority, env=env)
    assert saved(env) == before


def observe(env: ReportEnv, kind: str, http: int = 0, *, image: bool = True) -> str:
    """Record an approved decision and its browser check, then return the batch ID."""
    record_event("trial", decision(kind), authority=APPROVED[kind], env=env)
    issued = record_event("trial", batch(), authority=APPROVED[kind], env=env).batch
    counts = dict(console=0, page=0, http=http, graphql_checked=0, graphql_errors=0, graphql_incomplete=0)
    seen = StepResult(True, 1, SITE + "/orders", matched_route="/orders", evidence=counts)

    async def attempt(_: AttemptRequest) -> AttemptOutcome:
        return AttemptOutcome(seen, capture=ScreenshotCapture(PNG) if image else None)

    act = Act([MacroStep("check", "css:h1", "visible")], issued)
    asyncio.run(execute_batch(act, attempt, validate=lambda _: None, env=env))
    return issued


def claim(kind: str, issued: str, seen: GeneralQA = SEEN) -> Assessment:
    general = seen if kind == "general" else None
    return Assessment("C1", 1, issued, "Page shown", "match", True, general=general)


@pytest.mark.parametrize("kind", ["general", "jira"])
@pytest.mark.parametrize("broken", BROKEN, ids=["unconfigured", "OSError", "ValueError"])
def test_every_record_fails_closed_without_a_working_lookup(
    env: ReportEnv, broken: ExpectationAuthority, kind: str
) -> None:
    gap = QA_GAP if kind == "general" else "Jira settings unavailable."
    begin(env, kind)
    stale = msgspec.structs.replace(decision(kind), rule="Stale Case")
    for attempt, asked in enumerate((decision(kind), stale), 1):
        asked = msgspec.structs.replace(asked, attempt=attempt)
        record_event("trial", asked, authority=broken, env=env)
        assert asked.note == "Checked"
        row = saved(env)[-1]
        assert str(row["note"]).startswith("Checked ")
        assert row.get("rule", "Gap") == ("Stale Case" if asked.rule == "Stale Case" else "Gap")
    assert gap in str(saved(env)[1]["note"])
    refuse(env, batch(2), broken, "decision.rule blocks|Verify approval|outside this case")
    record_event("trial", decision(kind, attempt=3), authority=APPROVED[kind], env=env)
    refuse(env, batch(3), broken, gap)
    source, expected = (GRANT, "Render") if kind == "general" else (CITED, RULE)
    answer = Review(["Threshold?"], evidence=expected, item="q1", source="rule", reference=source)
    refuse(env, answer, broken, "Current approved source required")
    record_event("trial", answer, authority=APPROVED[kind], env=env)


@pytest.mark.parametrize("kind", ["general", "jira"])
@pytest.mark.parametrize("broken", BROKEN, ids=["unconfigured", "OSError", "ValueError"])
def test_a_pair_is_refused_whole_without_a_working_lookup(
    env: ReportEnv, broken: ExpectationAuthority, kind: str
) -> None:
    begin(env, kind)
    before = saved(env)
    with pytest.raises(SettingsError, match=QA_GAP if kind == "general" else "Jira settings unavailable"):
        record_group("trial", [decision(kind), batch()], authority=broken, env=env)
    assert saved(env) == before
    assert record_group("trial", [decision(kind), batch()], authority=APPROVED[kind], env=env).batch


def test_a_pair_reads_the_ticket_once_and_a_stale_claim_issues_no_batch(env: ReportEnv) -> None:
    begin(env, "jira")
    reads: list[str] = []
    live = [("Approved", CITED[:-1] + "0", RULE), ("Approved", CITED, RULE)]

    def read(key: str) -> JiraTicketCriteria:
        reads.append(key)
        return JiraTicketCriteria(JIRA, (JiraCriterion(*live[len(reads) - 1]),))

    authority, before = ExpectationAuthority(jira_criteria=read), saved(env)
    with pytest.raises(SettingsError, match="criterion or its sources changed"):
        record_group("trial", [decision("jira"), batch()], authority=authority, env=env)
    assert (saved(env), reads) == (before, ["INV-1"])
    record_group("trial", [decision("jira"), batch()], authority=authority, env=env)
    assert reads == ["INV-1", "INV-1"]


def test_a_general_pair_needs_the_reviewed_build(env: ReportEnv) -> None:
    begin(env, "general")
    with pytest.raises(SettingsError, match=QA_GAP):
        pair: list[Input] = [decision("general"), batch(revision="v2")]
        record_group("trial", pair, authority=APPROVED["general"], env=env)
    assert len(saved(env)) == 1


@pytest.mark.parametrize("kind", ["general", "jira"])
@pytest.mark.parametrize("broken", [None, *BROKEN], ids=["approved", "unconfigured", "OSError", "ValueError"])
def test_an_assessment_is_decisive_only_while_its_source_is_approved(
    env: ReportEnv, broken: ExpectationAuthority | None, kind: str
) -> None:
    begin(env, kind)
    asked = claim(kind, observe(env, kind))
    record_event("trial", asked, authority=broken or APPROVED[kind], env=env)
    assert (asked.actual, asked.decisive) == ("Page shown", True)
    row = saved(env)[-1]
    gap = QA_GAP if kind == "general" else "Jira settings unavailable."
    assert row["actual"] == (f"Page shown {gap}" if broken else "Page shown")
    assert row["decisive"] is (broken is None)
    assert f"## C1 {'BLOCKED' if broken else 'PASS'}" in read_report("trial", env=env).text


def test_a_changed_observed_condition_withholds_the_general_verdict(env: ReportEnv) -> None:
    begin(env, "general")
    asked = claim("general", observe(env, "general"), msgspec.structs.replace(SEEN, role="Admin"))
    record_event("trial", asked, authority=APPROVED["general"], env=env)
    assert QA_GAP in str(saved(env)[-1]["actual"])
    assert "## C1 BLOCKED" in read_report("trial", env=env).text


@pytest.mark.parametrize(
    ("reviewed", "seen"),
    [
        (dict(source="f" * 64), {}),
        (dict(target="Interact"), {}),
        (dict(pages=("/invoices",)), {}),
        ({}, dict(role="Admin")),
        ({}, dict(build="v2")),
        ({}, dict(prerequisites=())),
        ({}, dict(application="https://other.example.test")),
    ],
)
def test_a_general_rule_applies_only_inside_its_reviewed_scope(
    env: ReportEnv, reviewed: dict[str, object], seen: dict[str, object]
) -> None:
    begin(env, "general")
    rule = msgspec.structs.replace(REVIEWED, **reviewed)
    asked = decision("general", general=msgspec.structs.replace(SEEN, **seen))
    record_event("trial", asked, authority=general(rule), env=env)
    assert QA_GAP in str(saved(env)[-1]["note"])
    refuse(env, batch(), general(rule), "General QA Requirement unavailable")


@pytest.mark.parametrize(
    ("case", "target"),
    [
        (dict(pages=["/other"]), "Render"),
        (dict(pages=["/orders", "/other"]), "Render"),
        (dict(criteria=["Price"]), "Render"),
        (dict(intent="UNCONFIRMED"), "Render"),
        (dict(criteria=["Persist"]), "Persist"),
    ],
)
def test_a_general_rule_never_supplies_a_page_goal_or_business_rule(
    env: ReportEnv, case: dict[str, object], target: str
) -> None:
    begin(env, "general", **case)
    authority = general(msgspec.structs.replace(REVIEWED, target=target))
    record_event("trial", decision("general", expected=target), authority=authority, env=env)
    assert QA_GAP in str(saved(env)[-1]["note"])


def test_general_batches_need_the_reviewed_build_and_stop_at_revocation(env: ReportEnv) -> None:
    begin(env, "general")
    record_event("trial", decision("general"), authority=APPROVED["general"], env=env)
    refuse(env, batch(revision="v2"), APPROVED["general"], "General QA Requirement unavailable")
    refuse(env, batch(), general(), "General QA Requirement unavailable")
    assert record_event("trial", batch(), authority=APPROVED["general"], env=env).batch


@pytest.mark.parametrize(
    ("now", "gap"),
    [
        (jira(("Approved", CITED[:-1] + "0", RULE)), "changed"),
        (jira(("Approved", CITED, "Show ID")), "changed"),
        (jira(("Unknown", CITED, RULE)), "changed"),
        (jira(("Conflict", CITED, RULE)), "Conflicting Jira criteria"),
        (jira(("Lead", CITED.rpartition(" ")[0], RULE)), "no longer approved"),
        (jira(("Approved", CITED, RULE), site="https://elsewhere.example.test"), "Jira site"),
        (jira(site=""), "Jira site"),
    ],
)
def test_a_changed_jira_criterion_stops_its_case_only(
    env: ReportEnv, now: ExpectationAuthority, gap: str
) -> None:
    begin(env, "jira")
    record_event("trial", decision("jira"), authority=APPROVED["jira"], env=env)
    refuse(env, batch(), now, gap)
    record_event("trial", decision("jira", attempt=2), authority=now, env=env)
    assert gap in str(saved(env)[-1]["note"])
    refuse(env, batch(2), now, gap + "|outside this case")
    other = msgspec.structs.replace(decision("jira"), case="C2", expected="Show ID")
    both = jira(("Conflict", CITED, RULE), ("Approved", CITED, "Show ID"))
    record_event("trial", other, authority=both, env=env)
    assert record_event("trial", Batch("C2", 1, "v1", "item1"), authority=both, env=env).batch


@pytest.mark.parametrize(
    "copied",
    [
        dict(expected="Show ID"),
        dict(source=CITED.replace("INV-1", "INV-2")),
        dict(source=f"Approved [{CITED}] {RULE}"),
        dict(source=f"Copied from {CITED}"),
        dict(source="Pasted Jira comment"),
        dict(general=SEEN),
        dict(rule="Suggestion"),
    ],
)
def test_a_copied_citation_cannot_widen_a_case(env: ReportEnv, copied: dict[str, object]) -> None:
    begin(env, "jira")
    authority = jira(("Approved", CITED, RULE), ("Approved", CITED, "Show ID"))
    record_event("trial", decision("jira", **copied), authority=authority, env=env)
    assert "outside this case or ticket" in str(saved(env)[-1]["note"])
    refuse(env, batch(), authority, "outside this case or ticket")


def test_an_approved_source_never_authorizes_the_action(env: ReportEnv) -> None:
    begin(env, "jira")
    record_event("trial", decision("jira", authorized=False), authority=APPROVED["jira"], env=env)
    refuse(env, batch(), APPROVED["jira"], "Missing decision.authorized")


@pytest.mark.parametrize("broken", BROKEN, ids=["unconfigured", "OSError", "ValueError"])
def test_a_rule_explains_activity_only_with_its_exact_current_source(
    env: ReportEnv, broken: ExpectationAuthority
) -> None:
    begin(env, "jira")
    item = f"http in {observe(env, 'jira', http=1)}"
    answer = Review([item], evidence=RULE, source="rule", reference=CITED)
    refuse(env, answer, broken, "Current approved source required")
    for change, message in (
        (dict(evidence="Other rule"), "Copy review.evidence"),
        (dict(reference="copied note"), "Copy review.reference"),
        (dict(resolved=[item.replace("http", "console")]), "incomplete or required activity"),
        (dict(resolved=[]), "review.resolved for one activity"),
    ):
        changed = msgspec.structs.replace(answer, **change)
        refuse(env, changed, APPROVED["jira"], message)
    record_event("trial", answer, authority=APPROVED["jira"], env=env)
    assert saved(env)[-1]["resolved"] == [item]


def test_a_rule_that_does_not_name_the_activity_cannot_explain_it(env: ReportEnv) -> None:
    begin(env, "general")
    item = f"http in {observe(env, 'general', http=1)}"
    answer = Review([item], evidence="Render", source="rule", reference=GRANT)
    refuse(env, answer, APPROVED["general"], "explicitly covering this activity")


def arrival() -> Batch:
    account, agency, role, ready = ((name, name) for name in ("account", "agency", "role", "ready"))
    live = Live("/orders/:id", account, agency, role, ready, release=("release", "v1"))
    return msgspec.structs.replace(batch(), visit=Visit(live, 7, "#order", 5))


def test_a_visit_is_bound_to_the_verified_map_without_changing_the_request(env: ReportEnv) -> None:
    begin(env, "jira", pages=["/orders/:id"])
    opening = decision("jira", source="User this run", expected="Open /orders/7", rule="Prerequisite")
    record_event("trial", opening, env=env)
    asked = arrival()
    for broken in BROKEN:
        refuse(env, asked, broken, "Cannot verify batch.visit")
    moved = ExpectationAuthority(verify_visit=raises(SettingsError("Use a current example.")))
    refuse(env, asked, moved, "Use a current example")
    mapped = ExpectationAuthority(
        verify_visit=lambda visit, base: 42 if (visit.number, base) == (7, SITE) else 0
    )
    record_event("trial", asked, authority=mapped, env=env)
    row = saved(env)[-1]["visit"]
    assert isinstance(row, dict) and row["generation"] == 42
    assert asked.visit and asked.visit.generation == 0
    pair: list[Input] = [msgspec.structs.replace(opening, attempt=2)]
    pair.append(msgspec.structs.replace(asked, attempt=2))
    before = saved(env)
    with pytest.raises(SettingsError, match="Use a current example"):
        record_group("trial", pair, authority=moved, env=env)
    assert saved(env) == before
    record_group("trial", pair, authority=mapped, env=env)
    text = (env.runs / "trial/report.jsonl").read_text()
    assert text.splitlines()[-1].count('"generation":42') == 1


@pytest.mark.parametrize("kind", ["general", "jira"])
def test_a_source_cannot_settle_the_goal_or_an_unverified_answer(env: ReportEnv, kind: str) -> None:
    begin(env, kind, intent="UNCONFIRMED")
    record_event("trial", decision(kind), authority=APPROVED[kind], env=env)
    assert saved(env)[-1].get("rule", "Gap") == "Gap"
    goal = decision(kind, attempt=2, confirmed_intent="CHECK BEHAVIOR", verified=False)
    record_event("trial", goal, authority=APPROVED[kind], env=env)
    assert saved(env)[-1]["rule"] == "Current"
    answer = Review(["Threshold?"], evidence=goal.expected, item="q1", source="rule", reference=goal.source)
    refuse(env, answer, APPROVED[kind], "verified current rule")
    suggested = decision(kind, attempt=3, confirmed_intent="CHECK BEHAVIOR", rule="Suggestion")
    record_event("trial", suggested, authority=APPROVED[kind], env=env)
    assert saved(env)[-1].get("rule", "Gap") == "Gap"


def test_a_rule_from_a_later_attempt_cannot_explain_earlier_activity(env: ReportEnv) -> None:
    begin(env, "jira")
    item = f"http in {observe(env, 'jira', http=1)}"
    record_event("trial", decision("jira", attempt=2), authority=APPROVED["jira"], env=env)
    answer = Review([item], evidence=RULE, source="rule", reference=CITED)
    refuse(env, answer, APPROVED["jira"], "this activity and attempt")


@pytest.mark.parametrize(
    ("target", "reads", "error", "supported"),
    [
        ("Interact", 1, None, False),
        ("Withhold", 1, None, False),
        ("Withhold", 2, "No match", False),
        ("Withhold", 2, None, True),
    ],
)
def test_general_evidence_requires_the_action_or_two_clean_reads(
    env: ReportEnv, target: str, reads: int, error: str | None, supported: bool
) -> None:
    begin(env, "general")
    issued = observe(env, "general")
    run = load_run("trial", env=env)
    seen = run.observations("C1")[0]
    proof = [msgspec.structs.replace(seen, screenshot=f"{i}.png", error=error) for i in range(reads)]
    assessment = claim("general", issued)
    if target == "Withhold":
        assessment = msgspec.structs.replace(
            assessment, conclusion="contradiction", explanation="Raw exception visible twice"
        )
    case = msgspec.structs.replace(run.start.cases[0], criteria=[target])
    assert assessment.supports(case, decision("general", expected=target), proof) is supported


@pytest.mark.parametrize("image", [False, True], ids=["missing-image", "revoked-grant"])
def test_render_requires_an_image_and_a_current_grant(env: ReportEnv, image: bool) -> None:
    begin(env, "general")
    asked = claim("general", observe(env, "general", image=image))
    record_event("trial", asked, authority=general() if image else APPROVED["general"], env=env)
    report = read_report("trial", env=env).text
    assert "## C1 BLOCKED" in report
    if image:
        assert QA_GAP in str(saved(env)[-1]["actual"])


def test_interaction_needs_a_change_and_persistence_needs_reopening(env: ReportEnv) -> None:
    begin(env, "general")
    assessment = claim("general", observe(env, "general"))
    run = load_run("trial", env=env)
    case = run.start.cases[0]
    seen = run.observations("C1")[0]
    click = msgspec.structs.replace(seen, began=msgspec.structs.replace(seen.began, ops=["click"]))
    reopen = msgspec.structs.replace(seen, began=msgspec.structs.replace(seen.began, ops=["goto"]))
    proof = [seen, click, seen]
    assert assessment.supports(case, decision("general", expected="Interact"), proof)
    persist = decision("general", expected="Persist")
    assert not assessment.supports(case, persist, proof)
    assert assessment.supports(case, persist, [*proof, reopen, seen])


def test_interrupted_jira_read_leaves_the_run_id_available(env: ReportEnv) -> None:
    def interrupted(_: str) -> JiraTicketCriteria:
        raise asyncio.CancelledError

    case = Case("C1", "CHECK BEHAVIOR", [RULE], ["/orders"], [])
    opening = Start("test", "INV-1", [RULE], case.pages, [case], ["C1"])
    with pytest.raises(asyncio.CancelledError):
        record_event("trial", opening, env=env, authority=ExpectationAuthority(jira_criteria=interrupted))
    assert record_event("trial", opening, env=env, authority=APPROVED["jira"]).entry == 1


def test_a_start_with_evidence_never_reads_the_ticket_again(env: ReportEnv) -> None:
    """New criteria beside old matches would pair a changed ticket with evidence it no longer supports."""
    reads: list[str] = []

    def newer(key: str) -> JiraTicketCriteria:
        reads.append(key)
        return JiraTicketCriteria(JIRA, (JiraCriterion("Approved", CITED, "Newer rule"),))

    matches = {"C1": (RULE, "Ticket + Code · INV-1 description line 3 · web:Panel.tsx:10")}
    claims = [("Approved", CITED, RULE), ("Lead", CITED, RULE), ("Approved", CITED, "Another case")]
    read = JiraTicketCriteria(JIRA, tuple(JiraCriterion(*c) for c in claims), matches)
    case = Case("C1", "CHECK BEHAVIOR", [RULE], ["/orders"], [])
    start = Start("test", "INV-1", [RULE], case.pages, [case], ["C1"])
    lookup = ExpectationAuthority(jira_criteria=newer)
    record_event("trial", start, env=env, authority=lookup, evidence=read)
    recorded = load_run("trial", env=env).start.jira
    assert not reads and recorded == JiraTicketCriteria(JIRA, read.claims[:1], matches)
    record_event("trial", RefreshJira(), env=env, authority=lookup)
    assert reads == ["INV-1"] and "inferred" not in str(saved(env)[-1])
    rule = decision("jira", rule="Ticket + Code", source=matches["C1"][1], expected=RULE)
    with pytest.raises(SettingsError, match="matching ticket and map evidence"):
        record_group("trial", (rule, batch()), env=env)


@pytest.mark.parametrize("given", [None, JiraTicketCriteria(JIRA)])
@pytest.mark.parametrize(
    ("selected", "criterion", "message"),
    [("C2", RULE, "one or more declared case IDs"), ("C1", "x" * 1_000_000, "Shorten the report record")],
)
def test_an_invalid_start_is_refused_before_any_lookup(
    env: ReportEnv, given: JiraTicketCriteria | None, selected: str, criterion: str, message: str
) -> None:
    calls: list[str] = []

    def read(_: str) -> JiraTicketCriteria:
        calls.append("jira")
        return JiraTicketCriteria()

    def history() -> DeploymentHistory:
        calls.append("gitlab")
        return DeploymentHistory()

    case = Case("C1", "CHECK BEHAVIOR", [RULE], ["/orders"], [])
    lookup = ExpectationAuthority(jira_criteria=read)
    start = Start("test", "INV-1", [RULE, criterion], case.pages, [case], [selected])
    with pytest.raises(SettingsError, match=message):
        record_event("trial", start, env=env, authority=lookup, history=history, evidence=given)
    assert not calls and not (env.runs / "trial").exists()


def test_inferred_rules_require_the_recorded_pair_and_never_authorize_a_write(env: ReportEnv) -> None:
    source = "Ticket + Code · INV-1 description line 3 · web:Panel.tsx:10"
    expected = "Show basket summary"
    case = Case("C1", "CHECK BEHAVIOR", [expected], ["/orders"], [])
    read = JiraTicketCriteria(JIRA, inferred={"C1": (expected, source)})
    start = Start("test", "INV-1", case.criteria, case.pages, [case], ["C1"])
    record_event("trial", start, env=env, evidence=read)
    rule = decision("jira", rule="Ticket + Code", source=source, expected=expected)
    visit = arrival().visit
    assert visit
    for wrong in (
        dict(rule="Current"),
        dict(expected="Hide basket summary"),
        dict(source=source + "!"),
        dict(live=visit.live),
    ):
        with pytest.raises(SettingsError, match="Ticket \\+ Code"):
            record_group("trial", (msgspec.structs.replace(rule, **wrong), batch()), env=env)
    issued = record_group("trial", (rule, batch(revision="unknown")), env=env)
    assert not issued.revision_blocked

    async def attempt(_: AttemptRequest) -> AttemptOutcome:
        pytest.fail("A write was dispatched")

    for step in (
        MacroStep("click", "role:button:Send"),
        MacroStep("press", "role:tab:Orders", "Enter"),
        MacroStep("fill", "role:textbox:Item", "Changed"),
    ):
        act = Act([step], issued.batch)
        with pytest.raises(ValueError, match="read-only Attempt"):
            asyncio.run(execute_batch(act, attempt, validate=lambda _: None, env=env))
    assert not load_run("trial", env=env).observations("C1")
