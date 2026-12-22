"""Run Report checks at the journal and fix verification boundaries."""

import msgspec
import pytest

from dokimos.core import SettingsError
from dokimos.core.report import (
    CaseEvidence,
    Live,
    ReportEnv,
    Review,
    finish_run,
    load_run,
    read_report,
    record_event,
    verifies_fix,
)
from test_execute_batch import LIVE, ROW, RUN, Workspace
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
        saved = load_run(batch, env=env).assessed(batch)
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
