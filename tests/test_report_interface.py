"""Record, read and finish runs through the reporting interface, with a temporary Workspace and clock."""

import fcntl
import json
import resource
import zlib
from itertools import count
from pathlib import Path

import msgspec
import pytest

from dokimos.core import SettingsError
from dokimos.core.config import App, WorkspaceConfig
from dokimos.core.report import (
    REPORT_FIELDS,
    Assessment,
    Batch,
    Case,
    CaseEvidence,
    Decision,
    Deployment,
    Input,
    Intermittent,
    Plan,
    ReportEnv,
    Review,
    Start,
    decode_group,
    decode_record,
    finish_run,
    load_batch,
    load_run,
    preview_plan,
    read_report,
    record_event,
    record_group,
    verifies_fix,
)
from recorded_checks import COUNTS, PNG, run_check

SITE = "https://app.example.test"
NOW = 1_700_000_000_000


@pytest.fixture
def env(tmp_path: Path) -> ReportEnv:
    (tmp_path / ".dokimos").mkdir(mode=0o700)
    tokens = count(0x0123456789AB)
    return ReportEnv(
        workspace=tmp_path,
        config=lambda _: WorkspaceConfig(App(SITE)),
        build=lambda: "build1",
        now_ns=lambda: NOW * 1_000_000,
        token=lambda: f"{next(tokens):012x}",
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
    attempt: int = 1,
) -> str:
    """Record one complete check and return its batch ID."""
    if attempt == 1:
        record_event(run, start("VERIFY FIX" if deployment else "CHECK BEHAVIOR"), env=env)
    record_event(run, decision(attempt, deployment=deployment), env=env)
    batch = record_event(run, Batch("C1", attempt, revision, "item1"), env=env).batch
    run_check(batch, "C1", "/orders", env)
    if assess:
        claim = dict(kind="assessment", case="C1", attempt=attempt, batch=batch, actual="Blank")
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


def test_recording_leaves_nested_and_reworded_records_as_the_caller_built_them(env: ReportEnv) -> None:
    record_event("trial", start(), env=env)
    suggested = msgspec.structs.replace(decision(), rule="Suggestion", revision="A")
    record_event("trial", suggested, env=env)
    batch = record_event("trial", Batch("C1", 1, "A", "item1"), env=env).batch
    run_check(batch, "C1", "/orders", env)
    answer = dict(revision="A", checkpoint="Tax cell", conditions="Viewer", expected="Show tax")
    claim = dict(kind="assessment", case="C1", attempt=1, batch=batch, actual="Tax shown")
    claim |= dict(conclusion="match", decisive=True, confirmation=answer)
    note = "Unexplained reset activity at entry 7"
    for fields, saved in (
        (claim, '"build":"build1"},"require_same_record":true'),
        (dict(kind="review", counts={"unassigned_http": 1}, reset_id="0" * 16), '"reset_id"'),
        (dict(kind="review", resolved=[note], evidence="Seen"), f'"acknowledged":["{note}"]'),
        (dict(kind="deployment", reason="start", components=[]), f'"environment":"{SITE}"'),
    ):
        event, untouched = decode_record(json.dumps(fields)), decode_record(json.dumps(fields))
        assert not isinstance(event, Plan)
        record_event("trial", event, env=env)
        assert event == untouched
        assert saved in (env.runs / "trial/report.jsonl").read_text().splitlines()[-1]


def test_reclassifying_a_fault_keeps_the_results_recorded_after_it(env: ReportEnv) -> None:
    opening = start()
    cases = [msgspec.structs.replace(opening.cases[0], id=f"C{i}") for i in range(1, 7)]
    opening = msgspec.structs.replace(opening, cases=cases, selected=[c.id for c in cases])
    record_event("trial", opening, env=env)

    def fault(case: str, category: str) -> None:
        proof = dict(cause="login", basis="Timeout", independent_evidence="Host is down")
        fields = dict(kind="fault", case=case, attempt=1, category=category) | proof
        saved = decode_record(json.dumps(fields))
        assert not isinstance(saved, Plan)
        record_event("trial", saved, env=env)

    def decide(case: str) -> None:
        record_event("trial", msgspec.structs.replace(decision(), case=case), env=env)

    decide("C1")
    batch = record_event("trial", Batch("C1", 1, "A", "item1"), env=env).batch
    run_check(batch, "C1", "/orders", env)
    decide("C2")
    fault("C2", "environment")
    decide("C3")
    fault("C3", "unknown")
    passed = Assessment("C1", 1, batch, "Tax shown", "match", True)
    seen = [Review(counts={"unassigned_http": 1}, reset_id=x * 16, evidence="Seen") for x in "01"]
    for event in (seen[0], passed, seen[1]):
        record_event("trial", event, env=env)
    fault("C3", "environment")
    for case in ("C4", "C5"):
        decide(case)
        fault(case, "environment")
    decide("C6")
    fault("C6", "environment")
    with pytest.raises(SettingsError, match="stop of the whole run"):
        record_event("trial", msgspec.structs.replace(decision(2), case="C1"), env=env)


def install(env: ReportEnv, *entries: dict[str, object]) -> None:
    """Save a journal as an earlier release or an editor could have left it."""
    folder = env.runs / "trial"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    env.runs.chmod(0o700)
    lines = "".join(json.dumps(["trial", entry], separators=(",", ":")) + "\n" for entry in entries)
    for name, data in (("report.jsonl", lines.encode()), ("tax.png", PNG)):
        (folder / name).touch(mode=0o600)
        (folder / name).write_bytes(data)


def opened(*ids: str, intent: str = "CHECK BEHAVIOR", **extra: object) -> dict[str, object]:
    shared = dict(intent=intent, criteria=["Show tax"], pages=["/orders"], prerequisites=["Viewer"])
    opening: dict[str, object] = dict(kind="start", command="run", ticket="INV-1", criteria=["Show tax"])
    opening |= dict(pages=["/orders"], cases=[dict(id=i) | shared for i in ids], selected=list(ids))
    return opening | extra | dict(started_ms=NOW, scoped=True)


def checked(
    case: str, attempt: int, batch: str, sampling: dict[str, object] | None = None, **activity: int
) -> list[dict[str, object]]:
    """Return one Attempt's decision, batch, clean check and matching assessment."""
    key = dict(case=case, attempt=attempt)
    decided: dict[str, object] = dict(kind="decision", **key, note="Open", expected="Show tax", source="User")
    decided |= dict(authorized=True, verified=True, rule="Current", revision="A", checkpoint="Tax cell")
    issued: dict[str, object] = dict(
        kind="batch", **key, revision="A", record="item1", batch=f"b.{batch}.trial", build="build1"
    )
    issued |= dict(environment=SITE) | (dict(snapshot_id="s1") if sampling else {})
    issued |= dict(revision_source="declared")
    began: dict[str, object] = dict(kind="began", binding=issued, at=NOW + 1, ops=["check"])
    seen: dict[str, object] = dict(
        kind="observation", began=began, duration_ms=5, completed=1, route="/orders"
    )
    seen |= dict(counts=COUNTS | activity, screenshot=".dokimos/runs/trial/tax.png", error=None)
    seen |= dict(live_checked=True, generation=attempt) if sampling else {}
    claim: dict[str, object] = dict(kind="assessment", **key, batch=f"b.{batch}.trial", actual="Tax shown")
    claim |= dict(conclusion="match", decisive=True, require_same_record=True)
    return [decided | dict(conditions="Viewer") | (sampling or {}), issued, began, seen, claim]


@pytest.mark.parametrize(
    ("command", "blocker", "headline"),
    [
        ("test", "open", "Ticket verdict BLOCKED · 2 open gaps"),
        ("test", "uncovered", "Ticket verdict BLOCKED · 2 uncovered"),
        ("test", "empty", "Ticket verdict BLOCKED · no criteria"),
        ("run", "open", "Execution Scope BLOCKED · Ticket Not reassessed · 2 open gaps"),
        ("bug-hunt", "open", "Hunt Result Exploration blocked · 2 open gaps"),
    ],
)
def test_headline_explains_why_two_passing_cases_leave_the_run_blocked(
    env: ReportEnv, command: str, blocker: str, headline: str
) -> None:
    opening = opened("C1", "C2", command=command)
    if blocker == "open":
        opening.update(gaps=["Fixture gap wording"], questions=["Fixture question wording?"])
    elif blocker == "uncovered":
        opening.update(criteria=["Show tax", "Other rule"], pages=["/orders", "/returns"])
    else:
        shared = dict(intent="CHECK BEHAVIOR", criteria=[], pages=["/orders"], prerequisites=["Viewer"])
        opening.update(criteria=[], cases=[dict(id=id_) | shared for id_ in ("C1", "C2")])
    install(
        env,
        msgspec.to_builtins(msgspec.convert(opening, Start)),
        *checked("C1", 1, "1" * 12),
        *checked("C2", 1, "2" * 12),
    )
    report = read_report("trial", env=env).text
    line = next(line for line in report.splitlines() if line.startswith(headline.split(" · ")[0]))
    assert line.startswith(headline + " · Application ")
    assert "PASS 2 · FAIL 0 · BLOCKED 0" in report and "Fixture" not in line


def test_a_later_sample_leaves_earlier_case_evidence_unchanged(env: ReportEnv) -> None:
    markers = [["#account", "Sandbox"], ["#agency", "North"], ["#role", "Viewer"], ["h1", "Orders"]]
    live = dict(route="/orders") | dict(zip(("account", "agency", "role", "ready"), markers, strict=True))
    plan = dict(frequency="Rare", trigger="Save", impact="Blank", independence="Next row", threshold=2)
    plan |= dict(rationale="Fresh rows", generation=["#n", "1"], revision="#v", target="#t", value="on")
    sampling: dict[str, object] = dict(live=live, intermittent=plan | dict(visual=False))
    first = checked("C1", 1, "0" * 12, sampling)
    between = checked("C2", 1, "1" * 12, dict(live=live))[:4]
    second = checked("C1", 2, "2" * 12, sampling | dict(offset=1))
    opening = opened("C1", "C2", intent="REPRODUCE")
    batch = f"b.{'0' * 12}.trial"

    install(env, opening, *first)
    before = load_run("trial", env=env).assessed(batch, current=False)
    install(env, opening, *first, *between, *second)
    run = load_run("trial", env=env)
    assert (before.verdict, run.assessed(f"b.{'2' * 12}.trial").verdict) == ("BLOCKED", "PASS")
    for current in (True, False):
        saved = run.assessed(batch, current=current)
        assert saved == before and saved.digest(env) == before.digest(env)


def test_historical_evidence_survives_changes_to_a_returned_list(env: ReportEnv) -> None:
    install(env, opened("C1"), *checked("C1", 1, "0" * 12))
    run = load_run("trial", env=env)
    batch = f"b.{'0' * 12}.trial"
    first = run.assessed(batch, current=False)
    digest = first.digest(env)
    first.proof.clear()
    again = run.assessed(batch, current=False)
    assert again.verdict == "PASS" and again.digest(env) == digest


@pytest.mark.parametrize(
    "review",
    [
        dict(kind="review", counts={"unassigned_http": 1}, item="q1", source="user"),
        dict(kind="review", evidence="Wrong", source="correction", after=7),
    ],
)
def test_an_edited_journal_cannot_turn_blocked_into_pass(env: ReportEnv, review: dict[str, object]) -> None:
    """The first hides unexplained reset activity. The second withdraws a review recorded after it."""
    entries = [opened("C1", questions=["Which rate?"]), review]
    entries += checked("C1", 1, "0" * 12, console=1)[:4]
    known = dict(source="user", reference="Accepted")
    noise = [f"console in b.{'0' * 12}.trial"]
    entries.append(dict(kind="review", resolved=noise, evidence="Known", **known))
    entries.append(checked("C1", 1, "0" * 12)[4])
    entries.append(dict(kind="review", resolved=["Which rate?"], evidence="Known", item="q1", **known))
    install(env, *entries)
    assert "Execution Scope BLOCKED" in read_report("trial", env=env).text


def test_a_repeated_batch_id_names_no_case_evidence(env: ReportEnv) -> None:
    install(env, opened("C1", "C2"), *checked("C1", 1, "0" * 12), *checked("C2", 1, "0" * 12))
    run = load_run("trial", env=env)
    assert len(run.observations("C1")) == len(run.observations("C2")) == 1
    with pytest.raises(ValueError, match="exactly one assessed"):
        run.assessed(f"b.{'0' * 12}.trial")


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


def journal(env: ReportEnv) -> Path:
    return env.runs / "trial/report.jsonl"


REQUEST = Batch("C1", 1, "A", "item1")


def pair(attempt: int = 1) -> list[Input]:
    return [decision(attempt), msgspec.structs.replace(REQUEST, attempt=attempt)]


def test_a_decision_and_its_first_batch_join_the_run_together(env: ReportEnv) -> None:
    record_event("trial", start(), env=env)
    batch = record_group("trial", pair(), env=env).batch
    assert batch == "b.0123456789ab.trial"
    run_check(batch, "C1", "/orders", env)
    claim = Assessment("C1", 1, batch, "Tax shown", "match", True)
    record_event("trial", claim, env=env)
    assert "## C1 PASS" in read_report("trial", env=env).text
    before = journal(env).read_bytes()
    with pytest.raises(SettingsError, match=r"decision\.attempt 2"):
        record_group("trial", pair(), env=env)
    assert journal(env).read_bytes() == before


def test_a_pair_cannot_reissue_a_batch_id_in_the_same_run(env: ReportEnv) -> None:
    stuck = msgspec.structs.replace(env, token=lambda: "1" * 12)
    record_event("trial", start(), env=stuck)
    issued = record_group("trial", pair(), env=stuck).batch
    run_check(issued, "C1", "/orders", stuck)
    before = journal(stuck).read_bytes()
    with pytest.raises(SettingsError, match="Fresh batch ID unavailable"):
        record_group("trial", pair(2), env=stuck)
    assert journal(stuck).read_bytes() == before


@pytest.mark.parametrize("kept", ["none", "decision", "half", "newline"])
def test_a_torn_pair_never_counts_as_a_recorded_decision(env: ReportEnv, kept: str) -> None:
    record_event("trial", start(), env=env)
    opening = journal(env).read_bytes()
    record_group("trial", pair(), env=env)
    whole = journal(env).read_bytes()
    cut = {
        "none": len(opening) + 1,
        "decision": whole.index(b'{"kind":"batch"'),
        "half": whole.index(b'"record":"item1"'),
        "newline": len(whole) - 1,
    }[kept]
    journal(env).write_bytes(whole[:cut])
    view = read_report("trial", env=env)
    assert view.interrupted and "Open the order" not in view.text
    for again in (pair(), pair(2)):
        with pytest.raises(SettingsError, match="Invalid saved entry #2"):
            record_group("trial", again, env=env)
    with pytest.raises(SettingsError, match="Invalid saved entry #2"):
        record_event("trial", REQUEST, env=env)
    assert journal(env).read_bytes() == whole[:cut]


def test_a_failed_group_save_refuses_the_next_append(env: ReportEnv) -> None:
    record_event("trial", start(), env=env)
    limits = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (journal(env).stat().st_size + 400, limits[1]))
    try:
        with pytest.raises(OSError, match="^$"):
            record_group("trial", pair(), env=env)
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, limits)
    fragment = journal(env).read_bytes()
    with pytest.raises(SettingsError, match="Invalid saved entry #2"):
        record_event("trial", decision(), env=env)
    assert journal(env).read_bytes() == fragment
    view = read_report("trial", env=env)
    assert view.interrupted and "Open the order" not in view.text


def test_a_pair_waits_for_another_writer(env: ReportEnv) -> None:
    record_event("trial", start(), env=env)
    before = journal(env).read_bytes()
    with journal(env).open("rb") as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        with pytest.raises(BlockingIOError):
            record_group("trial", pair(), env=env)
    assert journal(env).read_bytes() == before
    assert record_group("trial", pair(), env=env).batch


OPEN = Start(
    "bug-hunt", "", ["Show tax"], ["/orders"], start().cases, ["C1"], gaps=["Role?"], questions=["Limit?"]
)


def answer(item: str, text: str, **changes: object) -> Review:
    made = Review([text], evidence="User answered", item=item, source="user", reference="Use five")
    return msgspec.structs.replace(made, **changes)


def test_opening_reviews_are_recorded_together(env: ReportEnv) -> None:
    record_event("trial", OPEN, env=env)
    assert not record_group("trial", [answer("g1", "Role?"), answer("q1", "Limit?")], env=env).batch
    state = load_run("trial", env=env)
    assert state.start.gaps == ["Role?"]
    with pytest.raises(SettingsError, match="Already resolved"):
        record_event("trial", answer("q1", "Limit?"), env=env)
    fix = Review(item="g1", source="correction", reference="trial:2", evidence="Wrong role")
    record_event("trial", fix, env=env)


@pytest.mark.parametrize(
    ("events", "message"),
    [
        ([decision(), msgspec.structs.replace(REQUEST, record="two words")], r"batch\.record"),
        ([decision(), msgspec.structs.replace(REQUEST, attempt=2)], r"batch\.attempt"),
        ([decision(), msgspec.structs.replace(REQUEST, build="mine")], r"Omit batch\.build"),
        ([msgspec.structs.replace(decision(), rule="Gap"), REQUEST], r"decision\.rule blocks"),
        ([msgspec.structs.replace(decision(), note="token=secret"), REQUEST], r"decision\.note"),
        ([decision(), msgspec.structs.replace(REQUEST, snapshot_id="s1")], "live Prerequisites"),
        ([answer("g1", "Role?"), answer("q1", "Other?")], r"Entry 2\. Invalid resolved list"),
        ([answer("g1", "Role?"), answer("g1", "Role?")], r"Entry 2\. Already resolved"),
        ([REQUEST, decision()], "Group only"),
        ([decision(), REQUEST, REQUEST], "Group only"),
        ([decision(), answer("g1", "Role?")], "Group only"),
        ([OPEN, decision()], "Group only"),
        ([answer("g1", "Role?")], "Group only"),
        ([answer("g1", "Role?"), Review(item="q1", source="correction", reference="trial:2")], "Group only"),
        ([], "Group only"),
    ],
)
def test_a_refused_group_leaves_the_journal_untouched(
    env: ReportEnv, events: list[Input], message: str
) -> None:
    record_event("trial", OPEN, env=env)
    before = journal(env).read_bytes()
    with pytest.raises(SettingsError, match=message):
        record_group("trial", events, env=env)
    assert journal(env).read_bytes() == before
    record_event("trial", decision(), env=env)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ('[{"kind":"review"},{"kind":"batch"}]', r"Entry 2\. batch\.case"),
        ('[{"kind":"review"},{"kind":"moss"}]', r"Entry 2\. Invalid kind"),
        ('[{"kind":"review"},"moss"]', r"Entry 2\. Invalid --record"),
        ('[{"kind":"plan","mode":"smoke","cases":[]}]', r"Entry 1\. .*plan"),
        ('{"kind":"review"}', "JSON array"),
    ],
)
def test_a_group_names_its_malformed_entry(text: str, message: str) -> None:
    with pytest.raises(SettingsError, match=message) as refused:
        decode_group(text)
    assert "moss" not in str(refused.value)


def test_finish_releases_an_empty_start_but_keeps_its_id_reserved(env: ReportEnv) -> None:
    limits = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, limits[1]))
    try:
        with pytest.raises(OSError, match="File too large"):
            record_event("trial", start(), env=env)
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, limits)
    assert "Abandoned start" in finish_run("trial", env=env).text
    assert not (env.runs / ".active-trial").exists() and journal(env).read_bytes() == b""
    with pytest.raises(SettingsError, match="ID is in use"):
        record_event("trial", start(), env=env)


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


def test_a_run_or_batch_id_loads_the_same_case_evidence(env: ReportEnv) -> None:
    batch = check(env, "trial", "contradiction")
    record_event(batch, start(), env=env)
    assert load_run(batch, env=env).verdict("C1") == "BLOCKED"
    by_batch, by_run = load_batch(batch, env=env), load_run("trial", env=env)
    evidence = by_batch.assessed(batch)
    assert (by_batch.run, evidence.verdict, evidence.run) == ("trial", "FAIL", "trial")
    assert by_run.assessed(batch) == evidence == next(by_run.linked("0123456789abcdef"))
    assert by_run.proof("C1", 1) == by_run.observations("C1") == evidence.proof
    assert by_run.proof("C1", 2) == []


def test_a_batch_must_have_been_issued_by_the_run(env: ReportEnv) -> None:
    check(env, "trial", "match")
    with pytest.raises(SettingsError, match="not issued"):
        load_batch("b.000000000000.trial", env=env)


def png_chunk(kind: bytes, data: bytes) -> bytes:
    return len(data).to_bytes(4) + kind + data + zlib.crc32(kind + data).to_bytes(4)


@pytest.mark.parametrize(
    "chunk", [png_chunk(b"ABCD", b""), png_chunk(b"PLTE", b"x")], ids=["unknown-critical", "partial-palette"]
)
def test_unreadable_png_cannot_pass(env: ReportEnv, chunk: bytes) -> None:
    check(env, "trial", "match")
    (image,) = (env.runs / "trial").glob("*.png")
    image.write_bytes(PNG[:33] + chunk + PNG[33:])
    assert "## C1 BLOCKED" in read_report("trial", env=env).text


def png_rows(rows: bytes, height: int = 1, layout: bytes = PNG[24:29]) -> bytes:
    header = PNG[16:20] + height.to_bytes(4) + layout
    return PNG[:8] + png_chunk(b"IHDR", header) + png_chunk(b"IDAT", zlib.compress(rows)) + PNG[-12:]


def test_rgb_screenshot_with_palette_and_metadata_passes(env: ReportEnv) -> None:
    check(env, "trial", "match")
    (image,) = (env.runs / "trial").glob("*.png")
    image.write_bytes(
        PNG[:33] + png_chunk(b"PLTE", bytes(768)) + png_chunk(b"tEXt", b"key\0value") + PNG[33:]
    )
    assert "## C1 PASS" in read_report("trial", env=env).text


PALETTE = png_chunk(b"PLTE", bytes(3))
GRAY = png_rows(bytes(2), layout=bytes([8, 0, 0, 0, 0]))


@pytest.mark.parametrize(
    "damaged",
    [
        pytest.param(PNG[:33] + png_chunk(b"PLTE", b"") + PNG[33:], id="empty-palette"),
        pytest.param(PNG[:33] + png_chunk(b"PLTE", bytes(771)) + PNG[33:], id="oversize-palette"),
        pytest.param(PNG[:33] + PALETTE * 2 + PNG[33:], id="duplicate-palette"),
        pytest.param(PNG[:-12] + PALETTE + PNG[-12:], id="late-palette"),
        pytest.param(GRAY[:33] + PALETTE + GRAY[33:], id="grayscale-palette"),
        pytest.param(PNG[:57] + png_chunk(b"tEXt", b"key\0value") + PNG[57:], id="interrupted-pixels"),
        pytest.param(PNG[:8], id="signature-only"),
        pytest.param(PNG[:-1], id="truncated-end"),
        pytest.param(PNG[:33] + PNG[-12:], id="no-pixels"),
        pytest.param(PNG[:-1] + b"!", id="bad-checksum"),
        pytest.param(PNG[:57] + PNG[-12:], id="missing-final-image-chunk"),
        pytest.param(PNG[:33] + PNG[57:], id="missing-first-image-chunk"),
        pytest.param(PNG + b"junk", id="after-end"),
        pytest.param(png_rows(bytes(1)), id="missing-pixels"),
        pytest.param(png_rows(bytes(4), height=2), id="missing-row"),
        pytest.param(png_rows(bytes(5)), id="extra-pixel-data"),
        pytest.param(png_rows(bytes(4) + bytes([5, 0, 0, 0]), height=2), id="bad-row-filter"),
        pytest.param(png_rows(bytes(4), layout=bytes([8, 1, 0, 0, 0])), id="bad-color-type"),
        pytest.param(png_rows(bytes(4), layout=bytes([8, 2, 1, 0, 0])), id="bad-compression"),
    ],
)
def test_damaged_screenshot_blocks_the_report_and_finding(env: ReportEnv, damaged: bytes) -> None:
    batch = check(env, "trial", "contradiction")
    evidence = load_batch(batch, env=env).assessed(batch)
    assert evidence.verdict == "FAIL"
    (image,) = (env.runs / "trial").glob("*.png")
    image.write_bytes(damaged)
    assert "## C1 BLOCKED" in read_report("trial", env=env).text
    with pytest.raises(ValueError, match="Invalid screenshot"):
        evidence.digest(env)


def test_saved_finding_digests_stay_valid(env: ReportEnv) -> None:
    image = ".dokimos/runs/trial/tax.png"
    case = dict(id="C1", intent="CHECK BEHAVIOR", criteria=["Show tax"], pages=["/orders"])
    case |= dict(prerequisites=["Viewer"])
    opening: dict[str, object] = dict(kind="start", command="test", ticket="INV-1")
    opening |= dict(criteria=["Show tax"], pages=["/orders"])
    opening |= dict(cases=[case], selected=["C1"], started_ms=NOW, scoped=True)
    decided = dict(kind="decision", case="C1", attempt=1, note="Open the order", expected="Show tax")
    decided |= dict(source="User", authorized=True, verified=True, rule="Current", checkpoint="Tax cell")
    decided |= dict(conditions="Viewer")
    batch = "b.0123456789ab.trial"
    issued = dict(kind="batch", case="C1", attempt=1, revision="A", record="item1", batch=batch)
    issued |= dict(build="build1", environment=SITE, revision_source="declared")
    began = dict(kind="began", binding=issued, at=NOW + 1, ops=["check"])
    seen = dict(kind="observation", began=began, duration_ms=5, completed=1, route="/orders", counts=COUNTS)
    seen |= dict(screenshot=image, error=None)
    claim = dict(kind="assessment", case="C1", attempt=1, batch=batch, actual="Blank")
    claim |= dict(conclusion="contradiction", decisive=True, require_same_record=True)
    entries = [opening, decided, issued, began, seen, claim]
    lines = (json.dumps(["trial", entry], separators=(",", ":")) + "\n" for entry in entries)
    for folder in (env.runs, env.runs / "trial"):
        folder.mkdir(mode=0o700)
    saved = {image: PNG, ".dokimos/runs/trial/report.jsonl": "".join(lines).encode()}
    for name, data in saved.items():
        (env.workspace / name).touch(mode=0o600)
        (env.workspace / name).write_bytes(data)
    # Computed by release 0.1.84 from this same journal and image.
    digest = "f443259a494fa82c4b3ba58c34f31ec2b6b20a41ef831fe2210eca7296b506ce"
    assert load_batch(batch, env=env).assessed(batch).digest(env) == digest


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
    assert "## C1 PASS" in read_report("trial", env=saved).text
    unfinished = load_run("open", env=saved)
    assert unfinished.observations("C1") and unfinished.proof("C1", 1) == []
    with pytest.raises(SettingsError, match="read-only"):
        record_event("trial", decision(2), env=saved)
    next(archive.glob("trial/*.png")).unlink()
    assert load_run("trial", env=saved).verdict("C1") == "BLOCKED"
    report = read_report("trial", env=saved).text
    assert (
        "## C1 BLOCKED" in report and "Screenshot unavailable" in report and "1 captures · 0 bytes" in report
    )


def fixed(env: ReportEnv, run: str, revision: str, *, attempt: int = 1) -> str:
    """Record a passing check whose Deployment Evidence is newer than the failure's."""
    later = msgspec.structs.replace(env, now_ns=lambda: (NOW + 9) * 1_000_000, token=lambda: "0" * 12)
    proof = Deployment("visible", NOW + 9, SITE, "web", revision, "fix-1")
    return check(later, run, "match", revision=revision, deployment=proof, attempt=attempt)


def failed(env: ReportEnv, run: str) -> str:
    return check(env, run, "contradiction", deployment=Deployment("visible", NOW, SITE, "web", "A", "fix-1"))


def test_a_fix_needs_the_original_conditions_on_a_changed_revision(env: ReportEnv) -> None:
    batches = failed(env, "old"), fixed(env, "same", "A"), fixed(env, "new", "B")
    old, same, new = (load_batch(batch, env=env).assessed(batch) for batch in batches)
    assert (old.verdict, same.verdict, new.verdict) == ("FAIL", "PASS", "PASS")
    assert verifies_fix(old, new)
    assert not verifies_fix(old, same) and not verifies_fix(new, old)
    moved = msgspec.structs.replace(new.decision, checkpoint="Total")
    assert not verifies_fix(old, msgspec.structs.replace(new, decision=moved))


@pytest.mark.parametrize(("revision", "verdict"), [("A", "BLOCKED"), ("B", "PASS")])
def test_a_fix_checked_within_one_run_needs_a_changed_revision(
    env: ReportEnv, revision: str, verdict: str
) -> None:
    failed(env, "trial")
    fixed(env, "trial", revision, attempt=2)
    later = msgspec.structs.replace(env, now_ns=lambda: (NOW + 99) * 1_000_000)
    assert f"C1 Attempt 2 · {revision} · {verdict}" in read_report("trial", env=later).text


def test_a_fix_keeps_the_original_sampling_threshold(env: ReportEnv) -> None:
    plan = Intermittent("Rare", "Save", "Blank", "Next row", 3, "Fresh rows", ("#n", "1"), "#v", "#t", "on")

    def sampled(batch: str, threshold: int) -> CaseEvidence:
        saved = load_batch(batch, env=env).assessed(batch)
        sampling = msgspec.structs.replace(plan, threshold=threshold)
        changed = msgspec.structs.replace(saved.decision, intermittent=sampling)
        return msgspec.structs.replace(saved, decision=changed)

    old, new = sampled(failed(env, "old"), 3), fixed(env, "new", "B")
    assert verifies_fix(old, sampled(new, 3)) and verifies_fix(old, sampled(new, 4))
    assert not verifies_fix(old, sampled(new, 2))


def test_field_names_cover_records_settings_and_list_items() -> None:
    assert {
        "start.cases[].id",
        "batch.visit.live.route",
        "app.base_url",
        "plan.cases[].risk",
    } <= REPORT_FIELDS


def test_screenshot_sizes_stay_within_real_run_folders(env: ReportEnv) -> None:
    other = env.workspace / "other"
    other.mkdir()
    image = other / "test.png"
    image.touch(mode=0o600)
    image.write_bytes(PNG)
    env.runs.mkdir()
    (env.runs / "linked").symlink_to(other)
    for filename in (str(image), "other/test.png", ".dokimos/runs/../../other/test.png"):
        assert env.image_bytes(filename) == 0
    assert env.image_bytes(".dokimos/runs/linked/test.png") == 0
