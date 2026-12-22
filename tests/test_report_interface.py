"""Record, read and finish runs through the reporting interface, with a temporary Workspace and clock."""

from pathlib import Path

import msgspec
import pytest

from dokimos.core import SettingsError
from dokimos.core.config import App, WorkspaceConfig
from dokimos.core.report import (
    REPORT_FIELDS,
    Assessment,
    Batch,
    Began,
    Case,
    Decision,
    Deployment,
    ExpectationAuthority,
    GeneralQA,
    Observation,
    Plan,
    ReportEnv,
    Review,
    Start,
    decode_record,
    finish_run,
    journal,
    load_run,
    preview_plan,
    read_report,
    record_event,
    verifies_fix,
)

SITE = "https://app.example.test"
NOW = 1_700_000_000_000
COUNTS = dict(console=0, page=0, http=0, graphql_checked=0, graphql_errors=0, graphql_incomplete=0)


@pytest.fixture
def env(tmp_path: Path) -> ReportEnv:
    (tmp_path / ".dokimos").mkdir(mode=0o700)
    return ReportEnv(
        workspace=tmp_path,
        config=lambda _: WorkspaceConfig(App(SITE)),
        build=lambda: "build1",
        now_ns=lambda: NOW * 1_000_000,
        token=lambda: "0123456789ab",
    )


def start(intent: str = "CHECK BEHAVIOR") -> Start:
    case = msgspec.convert(
        dict(id="C1", intent=intent, criteria=["Show tax"], pages=["/orders"], prerequisites=["Viewer"]), Case
    )
    return Start("test", "INV-1", ["Show tax"], ["/orders"], [case], ["C1"])


def decision(attempt: int = 1, source: str = "User", deployment: Deployment | None = None) -> Decision:
    return Decision(
        "C1",
        attempt,
        "Open the order",
        source=source,
        expected="Show tax",
        authorized=True,
        verified=True,
        rule="Current",
        checkpoint="Tax cell",
        conditions="Viewer",
        deployment=deployment,
        deployment_fix="fix-1" if deployment else "",
    )


def check(
    env: ReportEnv,
    run: str,
    conclusion: str,
    *,
    revision: str = "A",
    deployment: Deployment | None = None,
    assess: bool = True,
) -> str:
    """Record one complete check and return its batch ID."""
    record_event(run, start("VERIFY FIX" if deployment else "CHECK BEHAVIOR"), env=env)
    record_event(run, decision(deployment=deployment), env=env)
    batch = record_event(run, Batch("C1", 1, revision, "item1"), env=env).batch
    image = Path(".dokimos/runs") / run / "tax.png"
    with journal(run, env) as (events, append):
        saved = events[-1]
        assert isinstance(saved, Batch)
        began = Began(saved, NOW + 1, ["check"])
        append(began)
        (env.workspace / image).touch(mode=0o600)
        (env.workspace / image).write_bytes(b"\x89PNG\r\n\x1a\n" + run.encode())
        append(Observation(began, 5, 1, "/orders", COUNTS, str(image), None))
    if assess:
        claim = dict(kind="assessment", case="C1", attempt=1, batch=batch, actual="Blank")
        claim |= dict(conclusion=conclusion, decisive=True)
        record_event(run, msgspec.convert(claim, Assessment), env=env)
    return batch


def test_recording_stamps_a_copy_and_reads_back_from_another_folder(env: ReportEnv) -> None:
    opening = start()
    record_event("trial", opening, env=env)
    assert opening.started_ms == 0 and not opening.scoped
    assert load_run("trial", env=env).start.started_ms == NOW
    record_event("trial", decision(), env=env)
    request = Batch("C1", 1, "A", "item1")
    assert record_event("trial", request, env=env).batch == "b.0123456789ab.trial"
    assert request.batch == request.build == ""
    view = read_report("trial", env=env)
    assert not view.interrupted
    assert "Ticket verdict BLOCKED" in view.text and "Open the order" in view.text


def test_an_interrupted_report_shows_only_its_valid_prefix(env: ReportEnv) -> None:
    check(env, "trial", "match")
    assert "## C1 PASS" in read_report("trial", env=env).text
    with (env.runs / "trial/report.jsonl").open("ab") as stream:
        stream.write(b'["trial",{"kind":"dec')
    view = read_report("trial", env=env)
    assert view.interrupted and "## C1 BLOCKED" in view.text and "PASS 0" in view.text
    with pytest.raises(SettingsError, match="Interrupted report entry"):
        load_run("trial", env=env)
    with pytest.raises(SettingsError, match="Invalid saved entry"):
        record_event("trial", decision(2), env=env)


def test_finishing_releases_the_run_once_and_keeps_its_journal(env: ReportEnv) -> None:
    record_event("trial", start(), env=env)
    marker = env.runs / ".active-trial"
    assert marker.is_file()
    before = (env.runs / "trial/report.jsonl").read_bytes()
    assert "Run finished" in finish_run("trial", env=env).text
    assert not marker.exists() and (env.runs / "trial/report.jsonl").read_bytes() == before
    with pytest.raises(SettingsError, match="No active run"):
        finish_run("trial", env=env)


def test_a_plan_preview_touches_no_run_and_cannot_be_recorded(tmp_path: Path) -> None:
    clock = ReportEnv(workspace=tmp_path / "absent", config=lambda _: WorkspaceConfig(App(SITE)))
    proof = dict(page="app:/a", risk="r", conditions="c", checkpoint="p")
    case = dict(proof, id="C1", priority="P1", source="R1", basis="rule")
    cited = dict(case, assertion=dict(proof, file="app:a.spec.ts", line=3, revision="abc"))
    plan = decode_record(msgspec.json.encode(dict(kind="plan", mode="smoke", cases=[cited])).decode())
    assert isinstance(plan, Plan)
    assert "C1 | CHECK BEHAVIOR | unknown | selected" in preview_plan("trial", plan, env=clock)
    confirmed = preview_plan("trial", plan, verify=lambda _: {"C1": True}, env=clock)
    assert "C1 | CHECK BEHAVIOR | full | selected" in confirmed
    with pytest.raises(SettingsError, match="No journal found"):
        record_event("trial", plan, env=clock)  # type: ignore[arg-type]  # a Plan is never recorded
    assert not (tmp_path / "absent").exists()


@pytest.mark.parametrize(
    "event",
    [
        decision(source="jira https://jira.example.test INV-1 section 0123"),
        msgspec.structs.replace(decision(), general=GeneralQA("a", "r", "b", ())),
        Review(source="rule", resolved=["http in b.1.trial"], evidence="Show tax", reference="R1"),
    ],
)
def test_without_an_authority_nothing_that_needs_one_is_saved(
    env: ReportEnv, event: Decision | Review
) -> None:
    record_event("trial", start(), env=env)
    before = (env.runs / "trial/report.jsonl").read_bytes()
    with pytest.raises(SettingsError, match="approved source"):
        record_event("trial", event, env=env)
    assert (env.runs / "trial/report.jsonl").read_bytes() == before
    if isinstance(event, Decision):
        record_event("trial", event, authority=ExpectationAuthority(lambda *_: None), env=env)
        with pytest.raises(SettingsError, match="approved source"):
            record_event("trial", Batch("C1", 1, "A", "item1"), env=env)


def test_a_run_or_batch_id_loads_the_same_case_evidence(env: ReportEnv) -> None:
    batch = check(env, "trial", "contradiction")
    by_batch, by_run = load_run(batch, env=env), load_run("trial", env=env)
    evidence = by_batch.assessed(batch)
    assert (by_batch.run, evidence.verdict, evidence.run) == ("trial", "FAIL", "trial")
    assert by_run.assessed(batch) == evidence == next(by_run.linked("0123456789abcdef"))
    assert by_run.proof("C1", 1) == by_run.observations("C1") == evidence.proof
    assert by_run.proof("C1", 2) == []


def test_saved_finding_digests_stay_valid(env: ReportEnv) -> None:
    batch = check(env, "trial", "contradiction")
    # Computed by release 0.1.84 from this same journal and image.
    saved = "94a662bf05bcc5fa9b703e6fa83d0a27a83b007e233153eef6cb5fc3f49326fa"
    assert load_run(batch, env=env).assessed(batch).digest(env) == saved


def test_an_archived_run_is_graded_in_place_and_stays_read_only(env: ReportEnv, tmp_path: Path) -> None:
    check(env, "trial", "match")
    check(env, "open", "match", assess=False)
    archive = tmp_path / "saved"
    env.runs.rename(archive)
    for path in (archive, *archive.iterdir()):
        if path.is_dir():
            path.chmod(0o755)
    for path in archive.glob("*/*"):
        path.chmod(0o644)
    with pytest.raises(PermissionError):
        load_run("trial", env=ReportEnv(runs_dir=archive))
    saved = ReportEnv(runs_dir=archive, private=False)
    assert load_run("trial", env=saved).verdict("C1") == "PASS"
    unfinished = load_run("open", env=saved)
    assert unfinished.observations("C1") and unfinished.proof("C1", 1) == []
    with pytest.raises(SettingsError, match="read-only"):
        record_event("trial", decision(2), env=saved)
    (archive / "trial/tax.png").unlink()
    assert load_run("trial", env=saved).verdict("C1") == "BLOCKED"


def test_a_fix_needs_the_original_conditions_on_a_changed_revision(env: ReportEnv) -> None:
    def proof(revision: str) -> Deployment:
        return Deployment("visible", NOW, SITE, "web", revision, "fix-1")

    runs = {
        "old": check(env, "old", "contradiction", deployment=proof("A")),
        "same": check(env, "same", "match", deployment=proof("A")),
        "new": check(env, "new", "match", revision="B", deployment=proof("B")),
    }
    old, same, new = (load_run(batch, env=env).assessed(batch) for batch in runs.values())
    assert (old.verdict, same.verdict, new.verdict) == ("FAIL", "PASS", "PASS")
    assert verifies_fix(old, new)
    assert not verifies_fix(old, same) and not verifies_fix(new, old)
    moved = msgspec.structs.replace(new.decision, checkpoint="Total")
    assert not verifies_fix(old, msgspec.structs.replace(new, decision=moved))


def test_field_names_cover_records_settings_and_list_items() -> None:
    assert {
        "start.cases[].id",
        "batch.visit.live.route",
        "app.base_url",
        "plan.cases[].risk",
    } <= REPORT_FIELDS
