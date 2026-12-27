"""Record the versions a run fetched, and grade with them or without them."""

import json
import resource
from pathlib import Path

import msgspec
import pytest

from dokimos.core import SettingsError
from dokimos.core.config import App, WorkspaceConfig
from dokimos.core.report import (
    UNAVAILABLE_AUTHORITY,
    ApprovedGeneralQA,
    Assessment,
    Batch,
    Case,
    Confirmation,
    Decision,
    Deployment,
    DeploymentHistory,
    ExpectationAuthority,
    GeneralQA,
    Live,
    ReportEnv,
    Rollout,
    Start,
    Visit,
    load_run,
    read_report,
    record_event,
    verifies_fix,
)
from dokimos.gitlab.client import fetch_versions
from recorded_checks import run_check
from test_gitlab import API, Glab, config, release

SITE = "https://app.example.test"
NOW = 1_700_000_000_000
SHA = "a" * 40
DOWN = DeploymentHistory(unrecorded={"web": "GitLab did not answer in time."})


def part(component: str, revision: str, *links: str, **changes: object) -> Deployment:
    proof = Deployment("history", NOW, SITE, component, revision, "", links)
    return msgspec.structs.replace(proof, **changes)


BOTH = DeploymentHistory((part("web", "v1", "ABC-12", SHA), part("api", "v9")))


@pytest.fixture
def env(tmp_path: Path) -> ReportEnv:
    (tmp_path / ".dokimos").mkdir(mode=0o700)
    numbers = iter(range(1, 99))
    return ReportEnv(
        workspace=tmp_path,
        config=lambda _: WorkspaceConfig(App(SITE)),
        build=lambda: "build1",
        now_ns=lambda: NOW * 1_000_000,
        token=lambda: f"{next(numbers):012d}",
    )


def begin(
    env: ReportEnv,
    fetched: DeploymentHistory,
    intent: str = "CHECK BEHAVIOR",
    *dependencies: str,
    command: str = "test",
    run: str = "trial",
) -> str:
    case = dict(id="C1", intent=intent, criteria=["Show tax"], pages=["/orders"], prerequisites=[])
    opening = Start(
        "test" if command == "test" else "bug-hunt",
        "ABC-12",
        ["Show tax"],
        ["/orders"],
        [msgspec.convert(case | dict(dependencies=dependencies), Case)],
        ["C1"],
    )
    return record_event(run, opening, env=env, history=lambda: fetched).notice


def decide(
    env: ReportEnv,
    authority: ExpectationAuthority = UNAVAILABLE_AUTHORITY,
    attempt: int = 1,
    **changes: object,
) -> None:
    chosen = Decision(
        "C1",
        attempt,
        "Open the order",
        source="User",
        expected="Show tax",
        authorized=True,
        verified=True,
        rule="Current",
        checkpoint="Tax cell",
        conditions="Viewer",
    )
    record_event("trial", msgspec.structs.replace(chosen, **changes), authority=authority, env=env)


def observe(
    env: ReportEnv,
    revision: str,
    conclusion: str = "match",
    attempt: int = 1,
    *,
    case: str = "C1",
    run: str = "trial",
) -> str:
    batch = record_event(run, Batch(case, attempt, revision, "item1"), env=env).batch
    run_check(batch, case, "/orders", env)
    claim = dict(kind="assessment", case=case, attempt=attempt, batch=batch, actual="Tax")
    claim |= dict(conclusion=conclusion, decisive=True)
    record_event(run, msgspec.convert(claim, Assessment), env=env)
    return batch


def text(env: ReportEnv) -> str:
    return read_report("trial", env=env).text


def test_an_ordinary_run_carries_every_fetched_version(env: ReportEnv) -> None:
    notice = begin(env, BOTH)
    assert "web v1" in notice and "ABC-12" in notice and "api v9" in notice
    decide(env)
    observe(env, "v1")
    report = text(env)
    assert "Ticket verdict PASS · Application v1 (history)" in report
    assert "Deployment Evidence from GitLab · web v1 (history) · api v9 (history)" in report


@pytest.mark.parametrize("offline", [False, True])
def test_opening_history_applies_per_case(env: ReportEnv, offline: bool) -> None:
    opening = Start(
        "bug-hunt",
        "",
        ["Show tax"],
        ["/orders"],
        [
            Case("C1", "CHECK BEHAVIOR", ["Show tax"], ["/orders"], [], dependencies=("web",)),
            Case("C2", "CHECK BEHAVIOR", ["Show tax"], ["/orders"], []),
        ],
        ["C1", "C2"],
    )
    history = DeploymentHistory((BOTH.components[0],), {"api": "No version found."}) if offline else BOTH
    record_event("trial", opening, env=env, history=lambda: history)
    decide(env)
    observe(env, "v1")
    decision = Decision(
        "C2",
        1,
        "Open",
        source="User",
        expected="Show tax",
        authorized=True,
        verified=True,
        rule="Current",
        checkpoint="Tax cell",
        conditions="Viewer",
    )
    record_event("trial", decision, env=env)
    token = record_event("trial", Batch("C2", 1, "v1", "item1"), env=env).batch
    run_check(token, "C2", "/orders", env)
    record_event("trial", Assessment("C2", 1, token, "Tax", "match", True), env=env)
    run = load_run("trial", env=env)
    assert run.verdict("C1") == run.verdict("C2") == "PASS"


def test_a_later_versioned_case_keeps_an_unrecorded_case_pass(env: ReportEnv) -> None:
    opening = Start(
        "bug-hunt",
        "",
        ["Show tax"],
        ["/orders"],
        [
            Case("C1", "CHECK BEHAVIOR", ["Show tax"], ["/orders"], [], dependencies=("api",)),
            Case("C2", "CHECK BEHAVIOR", ["Show tax"], ["/orders"], [], dependencies=("web",)),
        ],
        ["C1", "C2"],
    )
    history = DeploymentHistory((BOTH.components[0],), {"api": "No version found."})
    record_event("trial", opening, env=env, history=lambda: history)
    decide(env)
    observe(env, "unknown")
    assert load_run("trial", env=env).verdict("C1") == "PASS"

    decide(env, case="C2")
    observe(env, "v1", case="C2")
    run = load_run("trial", env=env)
    assert run.verdict("C1") == run.verdict("C2") == "PASS"
    assert "Hunt Result No confirmed defects found" in text(env)


@pytest.mark.parametrize("deployment_change", [False, True])
def test_a_visit_respects_deployment_changes_but_allows_opening_history(
    env: ReportEnv, deployment_change: bool
) -> None:
    route = "/orders/:id"
    cases = [
        Case("C1", "CHECK BEHAVIOR", [], [route], []),
        Case("C2", "CHECK BEHAVIOR", [], [route], [], dependencies=("web",)),
    ]
    opening = Start("bug-hunt", "", [], [route], cases, ["C1", "C2"])
    record_event("trial", opening, env=env, history=lambda: BOTH)
    if deployment_change:
        record_event("trial", Rollout("change", ()), env=env, history=lambda: BOTH)
    decide(env, rule="Prerequisite", source="User this run", expected="Open /orders/7")
    live = Live(
        route,
        ("#account", "A"),
        ("#agency", "North"),
        ("#role", "Viewer"),
        ("h1", "Order"),
        release=("#revision", "v1"),
    )
    batch = Batch("C1", 1, "v1", "item1", visit=Visit(live, 7, "#order", 5))
    mapped = ExpectationAuthority(verify_visit=lambda *_: 42)
    if deployment_change:
        with pytest.raises(SettingsError, match="approved prerequisite"):
            record_event("trial", batch, authority=mapped, env=env)
    else:
        assert record_event("trial", batch, authority=mapped, env=env).batch == "b.000000000001.trial"


def test_opening_history_keeps_all_links_within_one_journal_record(env: ReportEnv) -> None:
    links = tuple(f"{n:040x}" for n in range(1, 98))
    history = DeploymentHistory(tuple(part(f"part{i}", f"v{i}", *links) for i in range(1, 9)))
    begin(env, history, "CHECK BEHAVIOR", "part1")
    run = load_run("trial", env=env)
    assert run.deployment and run.deployment.components == run.start.versions == history.components


def test_a_torn_opening_save_cannot_leave_versions_without_their_deployment(env: ReportEnv) -> None:
    case = Case("C1", "CHECK BEHAVIOR", ["Show tax"], ["/orders"], [], dependencies=("web",))
    opening = Start("test", "ABC-12", ["Show tax"], ["/orders"], [case], ["C1"])
    record_event("reference", opening, env=env, history=lambda: BOTH)
    saved = load_run("reference", env=env)
    assert saved.deployment and saved.deployment.components == BOTH.components
    cap = len(msgspec.json.encode(("trial", saved.start))) + 1
    limits = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (cap, limits[1]))
    try:
        with pytest.raises(OSError, match="^$"):
            record_event("trial", opening, env=env, history=lambda: BOTH)
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, limits)
    fragment = (env.runs / "trial/report.jsonl").read_bytes()
    assert len(fragment) == cap and b"\n" not in fragment
    with pytest.raises(SettingsError, match="Invalid saved entry #1"):
        load_run("trial", env=env)


@pytest.mark.parametrize("description", ["ABC-12 has not shipped", "ABC-12 deferred to next release"])
def test_an_unshipped_fix_keeps_the_revision_without_verification(env: ReportEnv, description: str) -> None:
    glab = Glab(releases=[release(description=description)])
    fetched = fetch_versions(config(API), run=glab, now_ms=lambda: NOW)
    notice = begin(env, fetched, "VERIFY FIX", "api")
    decide(env, deployment_fix="ABC-12")
    with pytest.raises(SettingsError, match="Link decision.deployment_fix to every"):
        observe(env, "staging-4")
    assert "GitLab mentions reverted or unfinished work." in notice
    replay = text(env)
    assert "## C1 BLOCKED VERIFY FIX" in replay
    assert "Deployment C1 · blocked · correction unverified" in replay
    (api,) = load_run("trial", env=env).start.versions
    assert api.revision == "staging-4" and not api.links


@pytest.mark.parametrize(
    ("entry", "shipped"),
    [
        ("- [ ] ABC-12 Fix total", False),
        ("- ~~ABC-12 Fix total~~", False),
        ("<!-- ABC-12 Fix total -->", False),
        ("- [x] ABC-12 Fix total", True),
    ],
)
def test_only_shipped_release_items_verify_a_fix(env: ReportEnv, entry: str, shipped: bool) -> None:
    notes = f"## Changes\n{entry}\n- [x] XYZ-3 Fix sorting"
    glab = Glab(releases=[release(description=notes)])
    fetched = fetch_versions(config(API), run=glab, now_ms=lambda: NOW)
    begin(env, fetched, "VERIFY FIX", "api")
    decide(env, deployment_fix="ABC-12")
    if shipped:
        observe(env, "staging-4")
        assert "## C1 PASS VERIFY FIX" in text(env)
    else:
        with pytest.raises(SettingsError, match="Link decision.deployment_fix to every"):
            observe(env, "staging-4")
        assert "## C1 BLOCKED VERIFY FIX" in text(env)
    (api,) = load_run("trial", env=env).start.versions
    assert api.revision == "staging-4"
    assert set(api.links) == ({SHA, "XYZ-3", "ABC-12"} if shipped else {SHA, "XYZ-3"})


@pytest.mark.parametrize("intent", ["CHECK BEHAVIOR", "VERIFY FIX"])
def test_unchecked_release_items_allow_ordinary_checks_and_user_proof(env: ReportEnv, intent: str) -> None:
    glab = Glab(releases=[release(description="- [ ] ABC-12 Fix total")])
    fetched = fetch_versions(config(API), run=glab, now_ms=lambda: NOW)
    begin(env, fetched, intent, "api")
    if intent == "VERIFY FIX":
        proof = part("api", "staging-4", source="user", correction="ABC-12")
        record_event("trial", Rollout("start", (proof,)), env=env, history=lambda: fetched)
        decide(env, deployment_fix="ABC-12")
    else:
        decide(env)
    observe(env, "staging-4")
    assert f"## C1 PASS {intent}" in text(env)


def test_every_part_that_carries_the_fix_needs_a_link(env: ReportEnv) -> None:
    begin(env, BOTH, "VERIFY FIX", "web", "api")
    decide(env, deployment_fix="ABC-12")
    with pytest.raises(SettingsError, match="Link decision.deployment_fix to every"):
        record_event("trial", Batch("C1", 1, "v1", "item1"), env=env)


@pytest.mark.parametrize(
    ("fix", "accepted"), [("ABC-12", True), (SHA, True), ("ABC-1", False), ("ABC-123", False), ("", False)]
)
def test_a_fix_needs_its_exact_link_in_the_fetched_evidence(env: ReportEnv, fix: str, accepted: bool) -> None:
    begin(env, BOTH, "VERIFY FIX", "web")
    decide(env, deployment_fix=fix)
    if accepted:
        observe(env, "v1")
        assert "## C1 PASS VERIFY FIX" in text(env)
        return
    reason = "Link decision.deployment_fix to every" if fix else "needs a known decision.deployment_fix"
    with pytest.raises(SettingsError, match=reason):
        record_event("trial", Batch("C1", 1, "v1", "item1"), env=env)
    assert "## C1 BLOCKED VERIFY FIX" in text(env)


def claim(source: str, **changes: object) -> Deployment:
    return part("web", "v1", source=source, correction="ABC-12", **changes)


@pytest.mark.parametrize("fetched", [DOWN, DeploymentHistory((part("web", "v1"),))])
def test_only_the_user_can_confirm_a_link_that_gitlab_did_not_show(
    env: ReportEnv, fetched: DeploymentHistory
) -> None:
    begin(env, fetched, "VERIFY FIX")
    for source in ("history", "visible"):
        with pytest.raises(SettingsError, match="GitLab"):
            decide(env, deployment_fix="ABC-12", deployment=claim(source))
    decide(env, deployment_fix="ABC-12")
    for revision in ("unknown", "v1"):
        with pytest.raises(SettingsError, match="needs decision.deployment"):
            record_event("trial", Batch("C1", 1, revision, "item1"), env=env)
    decide(env, attempt=2, deployment_fix="ABC-12", deployment=claim("user"))
    observe(env, "v1", attempt=2)
    assert "## C1 PASS VERIFY FIX" in text(env)


def test_a_visible_version_can_use_the_fetched_link(env: ReportEnv) -> None:
    begin(env, BOTH, "VERIFY FIX")
    decide(env, deployment_fix="ABC-12", deployment=claim("visible"))
    observe(env, "v1")
    assert "## C1 PASS VERIFY FIX" in text(env)


@pytest.mark.parametrize("history", [DOWN, DeploymentHistory()])
@pytest.mark.parametrize("command", ["test", "bug-hunt"])
@pytest.mark.parametrize("intent", ["CHECK BEHAVIOR", "REPRODUCE"])
@pytest.mark.parametrize(("conclusion", "verdict"), [("match", "PASS"), ("contradiction", "FAIL")])
@pytest.mark.parametrize("dependencies", [(), ("web", "api")])
def test_an_ordinary_check_grades_without_a_version(
    env: ReportEnv,
    history: DeploymentHistory,
    command: str,
    intent: str,
    conclusion: str,
    verdict: str,
    dependencies: tuple[str, ...],
) -> None:
    notice = begin(env, history, intent, *dependencies, command=command)
    if history == DOWN:
        assert "Application revision unrecorded for web. GitLab did not answer in time." in notice
    decide(env)
    observe(env, "unknown", conclusion)
    report = text(env)
    assert f"## C1 {verdict} {intent} · Application revision unrecorded" in report
    head = report.split("PASS 1" if verdict == "PASS" else "FAIL 1")[0]
    assert "Application revision unrecorded" in head
    reason = " for web." if history == DOWN else ". No version source configured."
    assert '"Deployment Gaps":["Application revision unrecorded' + reason in report
    if verdict == "PASS":
        result = "Ticket verdict PASS" if command == "test" else "Hunt Result No confirmed defects found"
        assert result in report


@pytest.mark.parametrize("history", [DOWN, DeploymentHistory()])
def test_an_allowed_unrecorded_revision_does_not_warn_that_it_blocks_grading(
    env: ReportEnv, history: DeploymentHistory
) -> None:
    begin(env, history)
    decide(env)
    issued = record_event("trial", Batch("C1", 1, "unknown", "item1"), env=env)
    assert issued.batch and not issued.revision_blocked


def test_a_supplied_version_replaces_the_missing_one(env: ReportEnv) -> None:
    begin(env, DOWN)
    decide(env)
    batch = Batch("C1", 1, "v3", "item1", revision_source="user")
    token = record_event("trial", batch, env=env).batch
    run_check(token, "C1", "/orders", env)
    record_event("trial", Assessment("C1", 1, token, "Tax", "match", True), env=env)
    assert "## C1 PASS CHECK BEHAVIOR · Application v3 (user-confirmed)" in text(env)


def test_confirmed_component_versions_can_fill_the_opening_gap(env: ReportEnv) -> None:
    begin(env, DOWN, "VERIFY FIX", "web", "api")
    confirmed = (claim("user"), part("api", "v9", source="user", correction="ABC-12"))
    record_event("trial", Rollout("start", confirmed), env=env, history=lambda: DOWN)
    decide(env, deployment_fix="ABC-12")
    observe(env, "v1")
    report = text(env)
    assert "Ticket verdict PASS" in report and '"Deployment Gaps"' not in report
    saved = load_run("trial", env=env)
    assert saved.start.unrecorded == DOWN.unrecorded
    assert saved.deployment and saved.deployment.components == confirmed


PINNED = GeneralQA(SITE, "Viewer", "unknown", ("Ready",))


@pytest.mark.parametrize("general", [None, PINNED])
@pytest.mark.parametrize("history", [DOWN, DeploymentHistory()])
def test_the_fallback_leaves_build_pinned_rules_alone(
    env: ReportEnv, history: DeploymentHistory, general: GeneralQA | None
) -> None:
    approved = ApprovedGeneralQA("grant", "Show tax", ("/orders",), PINNED)
    authority = ExpectationAuthority(lambda: [approved])
    begin(env, history)
    decide(env, authority, source="grant", general=general)
    batch = record_event("trial", Batch("C1", 1, "unknown", "item1"), authority=authority, env=env).batch
    run_check(batch, "C1", "/orders", env)
    seen = Assessment("C1", 1, batch, "Tax", "match", True, general=general)
    record_event("trial", seen, authority=authority, env=env)
    assert f"## C1 {'BLOCKED' if general else 'PASS'} CHECK" in text(env)


def test_a_confirmed_suggestion_still_needs_a_known_revision(env: ReportEnv) -> None:
    begin(env, DOWN)
    decide(env, rule="Suggestion", revision="unknown")
    batch = record_event("trial", Batch("C1", 1, "unknown", "item1"), env=env).batch
    run_check(batch, "C1", "/orders", env)
    answer = Confirmation("unknown", "Tax cell", "Viewer", "Show tax")
    record_event("trial", Assessment("C1", 1, batch, "Tax", "match", True, confirmation=answer), env=env)
    assert "## C1 BLOCKED" in text(env)


@pytest.mark.parametrize("history", [DOWN, DeploymentHistory()])
def test_a_failure_without_a_version_cannot_prove_a_later_fix(
    env: ReportEnv, history: DeploymentHistory
) -> None:
    begin(env, history)
    decide(env)
    failed = observe(env, "unknown", "contradiction")
    user = claim("user")
    decide(env, attempt=2, deployment_fix="ABC-12", deployment=user)
    fixed = observe(env, "v1", attempt=2)
    run = load_run("trial", env=env)
    assert not verifies_fix(run.assessed(failed, current=False), run.assessed(fixed, current=False))
    assert "## C1 PASS" not in text(env)


def test_a_later_deployment_record_reads_gitlab_again(env: ReportEnv) -> None:
    begin(env, BOTH, "VERIFY FIX", "web", "api")
    newer = DeploymentHistory((part("web", "v2", "ABC-12"), part("api", "v10", "ABC-12")))
    confirmed = part("api", "v11", source="user", correction="ABC-12")
    change = Rollout("change", (confirmed,))
    notice = record_event("trial", change, env=env, history=lambda: newer).notice
    assert "web v2" in notice
    decide(env, deployment_fix="ABC-12")
    observe(env, "v2")
    assert "## C1 PASS" in text(env)
    saved = load_run("trial", env=env).deployment
    assert saved and [(c.component, c.revision, c.source) for c in saved.components] == [
        ("api", "v11", "user"),
        ("web", "v2", "history"),
    ]


@pytest.mark.parametrize("proof", [claim("visible"), part("web", "v1")])
def test_a_deployment_record_cannot_claim_unfetched_history(env: ReportEnv, proof: Deployment) -> None:
    begin(env, DOWN)
    with pytest.raises(SettingsError, match="GitLab"):
        record_event("trial", Rollout("resume", (proof,)), env=env, history=lambda: DOWN)


def test_the_caller_cannot_supply_fetched_fields(env: ReportEnv) -> None:
    case = msgspec.convert(dict(id="C1", intent="REPRODUCE", criteria=[], pages=[], prerequisites=[]), Case)
    opening = Start("run", "", [], [], [case], ["C1"], versions=BOTH.components, unrecorded={"web": "x"})
    record_event("forged", opening, env=env)
    saved = load_run("forged", env=env).start
    assert not saved.versions and not saved.unrecorded and not saved.gaps


def test_a_run_without_targets_saves_the_same_fields_as_before(env: ReportEnv) -> None:
    assert begin(env, DeploymentHistory()) == ""
    decide(env, deployment_fix="ABC-12", deployment=claim("history"))
    lines = [json.loads(line)[1] for line in (env.runs / "trial/report.jsonl").read_text().splitlines()]
    assert lines[0].keys() == {
        "kind", "command", "ticket", "criteria", "pages", "cases", "selected", "started_ms", "scoped"
    }  # fmt: skip
    assert lines[1]["deployment"].keys() == {
        "source", "observed_ms", "environment", "component", "revision", "correction"
    }  # fmt: skip
    observe_text = text(env)
    assert "unrecorded for" not in observe_text and "from GitLab" not in observe_text


def test_stopping_during_the_fetch_records_nothing(env: ReportEnv) -> None:
    def stop() -> DeploymentHistory:
        raise KeyboardInterrupt

    opening = Start("run", "", [], [], [], [])
    case = msgspec.convert(dict(id="C1", intent="REPRODUCE", criteria=[], pages=[], prerequisites=[]), Case)
    opening = msgspec.structs.replace(opening, cases=[case], selected=["C1"])
    with pytest.raises(KeyboardInterrupt):
        record_event("trial", opening, env=env, history=stop)
    assert not (env.runs / "trial").exists()
    record_event("trial", opening, env=env)
    assert load_run("trial", env=env).start.selected == ["C1"]


@pytest.mark.parametrize(
    ("observed_ms", "prior", "message"),
    [
        (500, False, r"precedes run start \(1000\)"),
        (1050, True, r"at or after the prior batch or deployment record \(1100\)"),
    ],
)
def test_rollout_refusal_distinguishes_timestamp_boundaries(
    env: ReportEnv, observed_ms: int, prior: bool, message: str
) -> None:
    now = 1000
    env = msgspec.structs.replace(env, now_ns=lambda: now * 1_000_000)
    begin(env, DeploymentHistory(), "VERIFY FIX", "web")
    if prior:
        now = 1100
        decide(env, rule="Prerequisite")
        batch = record_event("trial", Batch("C1", 1, "v1", "item1"), env=env).batch
        run_check(batch, "C1", "/orders", env)
    now = 1200
    proof = part("web", "v1", observed_ms=observed_ms, source="user", correction="ABC-12")
    record_event("trial", Rollout("change", (proof,)), env=env)
    attempt = 2 if prior else 1
    decide(env, attempt=attempt, deployment_fix="ABC-12")
    with pytest.raises(SettingsError, match=message):
        record_event("trial", Batch("C1", attempt, "v1", "item1"), env=env)


@pytest.mark.parametrize(
    ("dependencies", "components", "decision_fields", "revision", "message"),
    [
        ((), ("v1",), {}, "v1", "Declare case dependencies"),
        (("web",), (), {}, "v1", "dependency is missing"),
        (("web",), ("v1", "v2"), {}, "v1", "dependency is duplicated"),
        (("web",), ("v1",), {"conditions": " "}, "v1", "Record current decision.conditions"),
        (("web",), ("v1",), {"deployment": claim("user")}, "v1", "Omit decision.deployment"),
        (("web",), ("v1",), {"revision": "v2"}, "v1", "decision.revision differs"),
        (("web",), ("v1",), {}, "v2", "batch.revision differs"),
        (("web",), ("build1",), {}, "v1", "uses the Dokimos build"),
        (("web",), ("pending",), {}, "v1", "revision ID is invalid"),
    ],
)
def test_rollout_refusals_identify_the_condition(
    env: ReportEnv,
    dependencies: tuple[str, ...],
    components: tuple[str, ...],
    decision_fields: dict[str, object],
    revision: str,
    message: str,
) -> None:
    begin(env, DeploymentHistory(), "VERIFY FIX", *dependencies)
    parts = tuple(part("web", value, source="user", correction="ABC-12") for value in components)
    record_event("trial", Rollout("change", parts), env=env)
    decide(env, UNAVAILABLE_AUTHORITY, 1, **({"deployment_fix": "ABC-12"} | decision_fields))
    with pytest.raises(SettingsError, match=message):
        record_event("trial", Batch("C1", 1, revision, "item1"), env=env)


@pytest.mark.parametrize(
    ("change", "fix", "revision", "message"),
    [
        ({"observed_ms": NOW - 1}, "ABC-12", "v1", rf"precedes run start \({NOW}\)"),
        ({"observed_ms": NOW + 1}, "ABC-12", "v1", rf"is after the batch time \({NOW}\)"),
        ({"environment": "https://other.example.test"}, "ABC-12", "v1", "environment differs"),
        ({"component": "pending"}, "ABC-12", "v1", "component ID is invalid"),
        ({}, "ABC-12", "v2", "batch.revision differs from decision.deployment.revision"),
        ({}, "ABC-1", "v1", "decision.deployment_fix is not linked"),
    ],
)
def test_single_deployment_refusals_identify_the_condition(
    env: ReportEnv, change: dict[str, object], fix: str, revision: str, message: str
) -> None:
    begin(env, DeploymentHistory(), "VERIFY FIX")
    proof = msgspec.structs.replace(claim("user"), **change)
    decide(env, deployment_fix=fix, deployment=proof)
    with pytest.raises(SettingsError, match=message):
        record_event("trial", Batch("C1", 1, revision, "item1"), env=env)


def test_issued_batch_refusal_identifies_a_changed_target_environment(env: ReportEnv) -> None:
    begin(env, BOTH, "CHECK BEHAVIOR", "web")
    decide(env)
    batch = record_event("trial", Batch("C1", 1, "v1", "item1"), env=env).batch
    moved = msgspec.structs.replace(env, config=lambda _: WorkspaceConfig(App("https://other.example.test")))
    with pytest.raises(ValueError, match=r"No step of this call ran\. batch\.environment changed"):
        run_check(batch, "C1", "/orders", moved)


def with_revision(env: ReportEnv, revision: str) -> ReportEnv:
    return msgspec.structs.replace(env, config=lambda _: WorkspaceConfig(App(SITE, revision=revision)))


def test_configured_revision_is_stamped_and_replays_after_settings_change(env: ReportEnv) -> None:
    configured = with_revision(env, "app-2.4.0")
    notice = begin(configured, DeploymentHistory(), "VERIFY FIX")
    assert "Application revision app-2.4.0 from config." in notice
    decide(env)
    with pytest.raises(SettingsError, match="saved Workspace revision"):
        observe(env, "app-2.3.0")
    batch = observe(env, "app-2.4.0")
    reopened = with_revision(env, "app-2.5.0")
    state = load_run("trial", env=reopened)
    assert state.start.configured_revision == "app-2.4.0"
    assert state.assessed(batch, current=False).proof[-1].began.binding.revision_source == "config"
    report = text(reopened)
    assert "## C1 PASS VERIFY FIX · Application app-2.4.0 (from config)" in report
    assert "Deployment Evidence from config · app-2.4.0" in report


def test_component_rollout_cannot_claim_config_provenance(env: ReportEnv) -> None:
    configured = with_revision(env, "v1")
    begin(configured, BOTH, "VERIFY FIX", "web")
    decide(configured, deployment_fix="ABC-12")
    with pytest.raises(SettingsError, match="without a component rollout"):
        record_event("trial", Batch("C1", 1, "v1", "item1", revision_source="config"), env=configured)
    batch = observe(configured, "v1")
    saved = load_run("trial", env=configured).assessed(batch, current=False)
    assert saved.proof[-1].began.binding.revision_source == "history"


def test_configured_application_revision_cannot_be_the_build(env: ReportEnv) -> None:
    configured = with_revision(env, env.build())
    with pytest.raises(SettingsError, match="matches the Dokimos build"):
        begin(configured, DeploymentHistory(), "VERIFY FIX")
    assert not (env.runs / "trial").exists()


@pytest.mark.parametrize(("revision", "fixed"), [("app-2.3.0", False), ("app-2.4.0", True)])
def test_configured_verification_requires_a_changed_revision(
    env: ReportEnv, tmp_path: Path, revision: str, fixed: bool
) -> None:
    begin(env, DeploymentHistory(), "VERIFY FIX")
    proof = part("web", "app-2.3.0", source="user", correction="ABC-12")
    decide(env, deployment=proof, deployment_fix="ABC-12")
    old_batch = observe(env, "app-2.3.0", "contradiction")
    old = load_run("trial", env=env).assessed(old_batch, current=False)
    assert old.verdict == "FAIL"

    workspace = tmp_path / "recheck"
    (workspace / ".dokimos").mkdir(parents=True, mode=0o700)
    recheck = msgspec.structs.replace(with_revision(env, revision), workspace=workspace)
    begin(recheck, DeploymentHistory(), "VERIFY FIX", run="recheck")
    record_event(
        "recheck", msgspec.structs.replace(old.decision, deployment=None, deployment_fix=""), env=recheck
    )
    new_batch = observe(recheck, revision, run="recheck")
    new = load_run("recheck", env=recheck).assessed(new_batch, current=False)
    assert verifies_fix(old, new) is fixed


def test_sensitive_configured_revision_in_saved_journal_is_not_rendered(env: ReportEnv) -> None:
    begin(env, DeploymentHistory(), "VERIFY FIX")
    journal = env.runs / "trial" / "report.jsonl"
    run, opening = msgspec.json.decode(journal.read_bytes(), type=tuple[str, Start])
    planted = msgspec.structs.replace(opening, configured_revision="private-token")
    journal.write_bytes(msgspec.json.encode((run, planted)) + b"\n")
    with pytest.raises(SettingsError, match="Invalid saved entry") as rejected:
        text(env)
    assert "private-token" not in str(rejected.value)


def test_configured_current_check_preserves_the_unrecorded_gitlab_fallback(env: ReportEnv) -> None:
    configured = with_revision(env, "app-2.4.0")
    begin(configured, DOWN, "CHECK BEHAVIOR", "web")
    decide(configured)
    observe(configured, "app-2.4.0")
    assert "## C1 PASS CHECK BEHAVIOR · Application app-2.4.0 (from config)" in text(configured)


@pytest.mark.parametrize("dependency", ["web", "api"])
def test_configured_verify_fix_only_fills_an_explicit_component_gap(env: ReportEnv, dependency: str) -> None:
    configured = with_revision(env, "app-2.4.0")
    begin(configured, DOWN, "VERIFY FIX", dependency)
    decide(configured)
    if dependency == "web":
        observe(configured, "app-2.4.0")
        assert "## C1 PASS VERIFY FIX · Application app-2.4.0 (from config)" in text(configured)
    else:
        with pytest.raises(SettingsError, match="require a component rollout"):
            observe(configured, "app-2.4.0")


def test_an_ordinary_config_batch_binds_target_and_checks_decision_revision(env: ReportEnv) -> None:
    configured = with_revision(env, "app-2.4.0")
    begin(configured, DeploymentHistory())
    decide(configured, conditions="", checkpoint="", revision="app-2.3.0")
    with pytest.raises(SettingsError, match=r"saved Workspace revision in decision\.revision"):
        record_event("trial", Batch("C1", 1, "app-2.4.0", "item1"), env=configured)
    decide(configured, attempt=2, conditions="", checkpoint="")
    token = record_event("trial", Batch("C1", 2, "app-2.4.0", "item1"), env=configured).batch
    line = (env.runs / "trial" / "report.jsonl").read_bytes().splitlines()[-1]
    _, saved = msgspec.json.decode(line, type=tuple[str, Batch])
    assert saved.batch == token
    assert saved.environment == SITE and saved.revision_source == "config"


def test_rollback_and_rechecking_under_original_failure_conditions(env: ReportEnv) -> None:
    begin(env, DeploymentHistory(), "VERIFY FIX", "web", "api")
    web = part("web", "a", source="user", correction="ABC-12")
    api = part("api", "A", source="user", correction="ABC-12")
    original = Rollout("resume", (web, api))
    revised = Rollout("change", (web, msgspec.structs.replace(api, revision="B")))
    record_event("trial", original, env=env)
    decide(env, deployment_fix="ABC-12")
    observe(env, "a", "contradiction")
    decide(env, attempt=2, deployment_fix="ABC-12")
    observe(env, "a", attempt=2)
    assert "Ticket verdict FAIL" in text(env)
    record_event("trial", revised, env=env)
    decide(env, attempt=3, conditions="Dispatcher", deployment_fix="ABC-12")
    observe(env, "a", attempt=3)
    assert "## C1 BLOCKED" in text(env)
    decide(env, attempt=4, deployment_fix="ABC-12")
    observe(env, "a", attempt=4)
    report = text(env)
    assert "Ticket verdict PASS" in report
    assert "C1 Attempt 1 · web=a,api=A · FAIL" in report and "C1 Attempt 4 · web=a,api=B · PASS" in report
    record_event("trial", original, env=env)
    assert "Ticket verdict FAIL" in text(env)
    record_event("trial", revised, env=env)
    assert "## C1 BLOCKED" in text(env)


def test_unchanged_correction_component_cannot_clear_a_failure(env: ReportEnv) -> None:
    case = Case(
        "C1",
        "VERIFY FIX",
        ["Show tax"],
        ["/orders"],
        [],
        dependencies=("web", "api"),
        fix_components=("api",),
    )
    record_event("trial", Start("test", "ABC-12", case.criteria, case.pages, [case], ["C1"]), env=env)
    for attempt, (web, api) in enumerate((("a", "A"), ("b", "A"), ("b", "B")), 1):
        components = (
            part("web", web, source="visible"),
            part("api", api, source="user", correction="ABC-12"),
        )
        record_event("trial", Rollout("change", components), env=env)
        decide(env, attempt=attempt, deployment_fix="ABC-12")
        observe(env, web, "contradiction" if attempt == 1 else "match", attempt)
        assert ("Ticket verdict PASS" in text(env)) == (api == "B")


def test_partial_rollout_requires_a_new_decision_after_confirmation(env: ReportEnv) -> None:
    begin(env, DeploymentHistory(), "UNCONFIRMED", "web", "api")
    web = part("web", "ui", source="user", correction="ABC-12")
    api = part("api", "B", source="user", correction="ABC-12")
    record_event("trial", Rollout("resume", (web,)), env=env)
    decide(env, confirmed_intent="VERIFY FIX", deployment_fix="ABC-12")
    batch = Batch("C1", 1, "ui", "item1")
    with pytest.raises(SettingsError, match="dependency is missing"):
        record_event("trial", batch, env=env)
    record_event("trial", Rollout("resume", (web, api)), env=env)
    with pytest.raises(SettingsError, match="decision"):
        record_event("trial", batch, env=env)
    decide(env, attempt=2, confirmed_intent="VERIFY FIX", deployment_fix="ABC-12")
    observe(env, "ui", attempt=2)
    assert "Ticket verdict PASS" in text(env)


def test_replaying_an_older_unknown_revision_keeps_the_original_block(env: ReportEnv) -> None:
    begin(env, DeploymentHistory())
    decide(env)
    observe(env, "unknown")
    journal = env.runs / "trial" / "report.jsonl"
    journal.write_bytes(journal.read_bytes().replace(b',"revision_unconfigured":true', b""))
    report = text(env)
    assert "## C1 BLOCKED" in report and "Application revision unknown for C1" in report


@pytest.mark.parametrize("history", [BOTH, DeploymentHistory()])
def test_unknown_cannot_bypass_a_configured_version(env: ReportEnv, history: DeploymentHistory) -> None:
    if history != BOTH:
        env = with_revision(env, "app-2.4.0")
    begin(env, history)
    decide(env)
    observe(env, "unknown")
    assert "## C1 BLOCKED" in text(env)
