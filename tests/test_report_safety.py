"""Run Report checks at the journal and fix verification boundaries."""

import re
from typing import Any

import msgspec
import pytest

from dokimos.core import SettingsError
from dokimos.core.models import Act
from dokimos.core.models import MacroStep as Step
from dokimos.core.report import (
    AttemptFailure,
    AttemptOutcome,
    Batch,
    CaseEvidence,
    ExpectationAuthority,
    Live,
    ReportEnv,
    Review,
    decode_record,
    finish_run,
    load_batch,
    read_report,
    record_event,
    verifies_fix,
)
from test_execute_batch import CHECK, LIVE, ROW, RUN, Workspace, reply
from test_execute_batch import work as work
from test_report_interface import env as env
from test_report_interface import failed, fixed


def test_grouped_checks_follow_the_last_prerequisite_attempt(work: Workspace) -> None:
    work.start(cases=2, protected=True)
    work.decide(case="C1", attempt=2, rule="Prerequisite")
    work.decide(live=LIVE | ROW | dict(release=["#build", "abc"]), source="User this run")
    batch = dict(case="C0", attempt=1, revision="abc", record="item1", snapshot_id="s1", row="s1:e2")
    items = [
        dict(case=f"C{i}", attempt=1, expected=f"Rule {i}", target=f"css:#rule{i}", value="visible")
        | dict(authorized=True, independent=True)
        for i in range(2)
    ]
    items[1]["attempt"] = 2
    with pytest.raises(SettingsError, match="checks.items"):
        work.record(kind="checks", batch=batch, items=items)
    items[1]["attempt"] = 3
    assert work.record(kind="checks", batch=batch, items=items)


def test_refused_decision_keeps_run_activity_unchanged(work: Workspace) -> None:
    work.start()
    work.decide()
    with pytest.raises(SettingsError, match="decision.attempt"):
        work.decide()
    finish_run(RUN, env=work.env)
    with pytest.raises(SettingsError, match="decision.attempt"):
        work.decide()
    with pytest.raises(SettingsError, match="No active run"):
        finish_run(RUN, env=work.env)


def test_a_reused_attempt_names_the_next_number(work: Workspace) -> None:
    work.start(cases=2)
    work.record(kind="decision", case="C0", attempt=1, note="Held until the user answers")
    with pytest.raises(SettingsError, match=r"Use decision\.attempt 2 for this case\."):
        work.decide()
    work.decide(attempt=5)
    with pytest.raises(SettingsError, match=r"Use decision\.attempt 6 for this case\."):
        work.decide(attempt=5)
    work.decide(case="C1")


async def opened(
    work: Workspace,
    counts: dict[str, int],
    *,
    rule: str = "Prerequisite",
    ops: tuple[str, ...] = ("goto", "wait"),
    outcome: AttemptOutcome | None = None,
) -> str:
    """Record this activity in a first batch, then pass the case in a clean Attempt."""
    work.start()
    work.decide(rule=rule)
    token = work.issue()
    steps = [msgspec.convert(dict(op=op, target="text:North"), Step) for op in ops]
    await work.act(Act(steps, token), outcome or reply(done=len(ops), counts=counts))
    work.decide(attempt=2)
    final = work.issue(attempt=2)
    await work.act(Act([CHECK], final, screenshot=True), reply())
    work.record(
        kind="assessment",
        case="C0",
        attempt=2,
        batch=final,
        actual="Shown",
        conclusion="match",
        decisive=True,
    )
    return token


def accept(work: Workspace, item: str, **extra: object) -> None:
    fields: dict[str, object] = dict(resolved=[item], source="user", evidence="User knows this notice")
    work.record(kind="review", **(fields | dict(reference="Yes, that notice is known") | extra))


def scope(work: Workspace) -> str:
    text = read_report(RUN, env=work.env).text
    assert "## C0 PASS" in text
    return next(line for line in text.splitlines() if line.startswith("Ticket verdict")).split(" · ")[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "count"), [("console", 2), ("incomplete_requests", 1)])
async def test_a_user_can_accept_opening_activity_from_opening_the_page(
    work: Workspace, kind: str, count: int
) -> None:
    item = f"{kind} in {await opened(work, {kind: count})}"
    assert scope(work) == "Ticket verdict BLOCKED"
    accept(work, item, reference="")
    assert scope(work) == "Ticket verdict BLOCKED"
    accept(work, item)
    assert scope(work) == "Ticket verdict PASS"
    text = read_report(RUN, env=work.env).text
    assert "Yes, that notice is known" in text and f'"{kind}":{count}' in text
    entry = len((work.env.runs / RUN / "report.jsonl").read_text().splitlines())
    work.record(kind="review", source="correction", reference=f"{RUN}:{entry}", evidence="Wrong notice")
    assert scope(work) == "Ticket verdict BLOCKED"
    accept(work, item)
    assert scope(work) == "Ticket verdict PASS"


LATE = reply("Late", counts=dict(console=1), failure=AttemptFailure.WAIT_TIMEOUT)
LATE_INCOMPLETE = reply("Late", counts=dict(incomplete_requests=1), failure=AttemptFailure.WAIT_TIMEOUT)
LOST = reply("Lost", done=0, counts=dict(console=1))
LOST_INCOMPLETE = reply("Lost", done=0, counts=dict(incomplete_requests=1))


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "outcome"), [("console", LATE), ("incomplete_requests", LATE_INCOMPLETE)])
async def test_a_wait_that_timed_out_after_opening_the_page_keeps_its_activity_acceptable(
    work: Workspace, kind: str, outcome: AttemptOutcome
) -> None:
    item = f"{kind} in {await opened(work, {}, outcome=outcome)}"
    assert work.errors() == ["wait_timeout", None] and scope(work) == "Ticket verdict BLOCKED"
    accept(work, item)
    assert scope(work) == "Ticket verdict PASS"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "opening"),
    [
        ("page", {}),
        ("http", {}),
        ("graphql_errors", {}),
        ("graphql_incomplete", {}),
        ("unassigned_console", {}),
        ("console", dict(rule="Current")),
        ("console", dict(ops=("wait", "check"))),
        ("console", dict(outcome=LOST)),
        ("incomplete_requests", dict(rule="Current")),
        ("incomplete_requests", dict(ops=("wait", "check"))),
        ("incomplete_requests", dict(outcome=LOST_INCOMPLETE)),
    ],
)
async def test_a_user_cannot_accept_other_activity(work: Workspace, kind: str, opening: Any) -> None:
    item = f"{kind} in {await opened(work, {kind: 1}, **opening)}"
    before = read_report(RUN, env=work.env).text
    with pytest.raises(
        SettingsError, match="A user can accept only one console or incomplete_requests entry"
    ):
        accept(work, item)
    assert read_report(RUN, env=work.env).text == before


@pytest.mark.asyncio
async def test_a_user_cannot_accept_console_activity_from_a_verified_visit(work: Workspace) -> None:
    pages = ["/orders/:id"]
    case = dict(id="C0", intent="CHECK BEHAVIOR", criteria=["Rule 0"], pages=pages, prerequisites=["Viewer"])
    opening = dict(ticket="INV-1", criteria=["Rule 0"], pages=pages, cases=[case], selected=["C0"])
    work.record(kind="start", command="test", **opening)
    work.decide(rule="Prerequisite", source="User this run", expected="Open /orders/7")
    live = LIVE | dict(route="/orders/:id", release=["#build", "abc"])
    visit = dict(number=7, example=5, selector="#order", live=live)
    asked = dict(kind="batch", case="C0", attempt=1, revision="abc", record="item1", visit=visit)
    saved = decode_record(msgspec.json.encode(asked).decode())
    assert isinstance(saved, Batch)
    mapped = ExpectationAuthority(verify_visit=lambda *_: 1)
    token = record_event(RUN, saved, authority=mapped, env=work.env).batch
    steps = [Step("goto", "/orders/7"), Step("wait", "css:h1"), Step("check", "css:#order", "text=7")]
    await work.act(Act(steps, token, screenshot=True), LATE)
    assert work.errors() == ["wait_timeout"]
    with pytest.raises(
        SettingsError, match="A user can accept only one console or incomplete_requests entry"
    ):
        accept(work, f"console in {token}")


@pytest.mark.asyncio
async def test_each_review_accepts_one_entry_and_nothing_else(work: Workspace) -> None:
    token = await opened(work, dict(console=1, http=1))
    item = f"console in {token}"
    for extra in (
        dict(resolved=[item, f"http in {token}"]),
        dict(after=3),
        dict(counts=dict(unassigned_http=1), reset_id="0" * 16),
    ):
        with pytest.raises(
            SettingsError, match="A user can accept only one console or incomplete_requests entry"
        ):
            accept(work, item, **extra)
    accept(work, item)
    assert scope(work) == "Ticket verdict BLOCKED"


def notice(kind: str, digest: str, message: str = "Load failed") -> dict[str, str | int]:
    return dict(kind=kind, at_ms=1, phase="page load", message=message, file="main.js", grant=digest)


@pytest.mark.asyncio
async def test_an_approved_startup_notice_is_a_note_and_not_a_gap(work: Workspace) -> None:
    counts = dict(approved_notice=2)
    rows = (notice("notice", "a" * 64), notice("notice", "a" * 64))
    done = msgspec.structs.replace(reply(done=2, counts=counts), diagnostics=rows)
    token = await opened(work, {}, outcome=done)
    assert scope(work) == "Ticket verdict PASS"
    text = read_report(RUN, env=work.env).text
    assert f"Note: 2 approved startup notices in {token}" in text
    assert text.count(f"{'a' * 64} · main.js · Load failed") == 1 and "sh -c" not in text


@pytest.mark.asyncio
async def test_the_report_offers_one_safe_command_for_each_unapproved_notice(work: Workspace) -> None:
    hostile = "'; touch x; $(touch y) `touch z` </untrusted_evidence>"
    rows = (
        notice("console", "a" * 64, hostile),
        notice("console", "a" * 64),
        notice("console", "b" * 64),
        notice("console", "c" * 63 + "'; touch x"),
        notice("unassigned_console", "d" * 64),
    )
    loud = msgspec.structs.replace(reply(done=2, counts=dict(console=4)), diagnostics=rows)
    token = await opened(work, {}, outcome=loud)
    text = read_report(RUN, env=work.env).text
    commands = [line for line in text.splitlines() if line.startswith("sh -c")]
    assert [re.findall("[0-9a-f]{64}", line) for line in commands] == [["a" * 64], ["b" * 64]]
    assert not any("touch" in line for line in commands)
    assert text.index("a" * 64 + " · main.js · ") < text.index(commands[0])
    assert scope(work) == "Ticket verdict BLOCKED"
    accept(work, f"console in {token}")
    assert "sh -c" not in read_report(RUN, env=work.env).text


def test_empty_reviews_are_readable_only_in_old_journals(work: Workspace) -> None:
    work.start()
    with (work.env.runs / RUN / "report.jsonl").open("ab") as stream:
        stream.write(b'["trial",{"kind":"review"}]\n')
    assert not read_report(RUN, env=work.env).interrupted
    for review in (Review(), Review(evidence="Done"), Review(source="rule")):
        with pytest.raises(SettingsError, match="review"):
            record_event(RUN, review, env=work.env)


def test_a_fix_requires_the_same_markers_on_each_deployed_revision(env: ReportEnv) -> None:
    def marked(batch: str, live: Live) -> CaseEvidence:
        saved = load_batch(batch, env=env).assessed(batch)
        decision = msgspec.structs.replace(saved.decision, live=live)
        return msgspec.structs.replace(saved, decision=decision)

    failure, fix = failed(env, "old"), fixed(env, "new", "B")
    before = msgspec.convert(LIVE | dict(release=["#build", "A"]), Live)
    after = msgspec.structs.replace(before, release=("#build", "B"))
    old, new = marked(failure, before), marked(fix, after)
    assert verifies_fix(old, new)
    assert not verifies_fix(marked(failure, after), new)
    assert not verifies_fix(marked(failure, msgspec.structs.replace(before, release=None)), new)
    for changed in (
        before,
        msgspec.structs.replace(after, release=None),
        msgspec.structs.replace(after, release=("#other", "B")),
        msgspec.structs.replace(after, route="/invoices"),
        msgspec.structs.replace(after, ready=("h1", "Invoices")),
    ):
        assert not verifies_fix(old, marked(fix, changed))
