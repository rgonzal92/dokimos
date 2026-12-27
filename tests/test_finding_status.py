"""Record only confirmed corrections or recurrences, never a requested status."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import msgspec
import pytest

from dokimos.core import SettingsError
from dokimos.core.accessibility import AccessibilityCheck, ScanResult
from dokimos.core.api import ApiCheck, ApiResult
from dokimos.core.config import WorkspaceConfig, load_config
from dokimos.core.report import (
    Assessment,
    Batch,
    Case,
    Decision,
    Deployment,
    DeploymentHistory,
    Intermittent,
    Live,
    ReportEnv,
    Rollout,
    Start,
    load_run,
    record_event,
)
from dokimos.store import db, findings
from dokimos.surface.cli import main
from recorded_checks import OTHER_PNG, clock, run_check
from sample_code import command, command_reads
from test_deployment_history import begin, decide, observe, part, with_revision
from test_finding_history import ROUTES, failure
from test_finding_history import setup as setup
from test_passive_checks import scan


def original(root: Path) -> str:
    key = ""
    for i, route in enumerate(ROUTES, 1):
        saved = command(root, *failure(i, route, key)).strip()
        assert not key or saved == key
        key = saved
    return key


def correction(
    key: str,
    name: str,
    routes: tuple[str, ...] = ROUTES,
    *,
    at: int = 200,
    revision: str = "B",
    failed: str = "",
    problem: str = "",
) -> list[str]:
    cases = [Case(f"C{i}", "VERIFY FIX", ["Show tax"], [r], ["Viewer"]) for i, r in enumerate(ROUTES)]
    env = clock(at, 0)
    if problem == "behavior":
        cases[-1] = msgspec.structs.replace(cases[-1], intent="CHECK BEHAVIOR")
    if problem in ("both", "later"):
        cases.append(Case("C5", "VERIFY FIX", ["Show tax"], [ROUTES[-1]], ["Viewer"]))
    start = Start("test", "FIX-9", ["Show tax"], list(ROUTES), cases, [c.id for c in cases])
    record_event(name, start, env=env)
    for i, case in enumerate(cases):
        route = case.pages[0]
        if route not in routes:
            continue
        different = problem if i == 4 else ""
        version = "C" if different == "revision" else revision
        correction_id = "other" if different == "correction" else "tax-change"
        proof = Deployment("visible", at, "https://app.example.test", "web", version, correction_id)
        decision = Decision(
            case.id,
            1,
            "Recalculate",
            expected="Show tax",
            source="Other" if different == "source" else "User",
            authorized=True,
            verified=True,
            rule="Current",
            checkpoint="Price cell" if different == "checkpoint" else "Tax cell",
            conditions="Manager" if different == "role" else "Viewer",
            deployment_fix="" if problem == "config" else correction_id,
            deployment=None if problem == "config" or different == "behavior" else proof,
        )
        record_event(name, decision, env=env)
        second = different == "record" or i == 5 and problem == "both"
        batch = Batch(case.id, 1, version, "item2" if second else "item1")
        token = record_event(name, batch, env=env).batch
        run_check(token, case.id, route, env)
        unlinked = i == 5 and problem == "later"
        wrong = route == failed or unlinked
        claim = Assessment(
            case.id,
            1,
            token,
            "Blank" if wrong else "Tax visible",
            "contradiction" if wrong else "match",
            True,
            finding="" if unlinked else key,
            match_basis="" if unlinked else "Same tax checkpoint after recalculation",
        )
        record_event(name, claim, env=env)
    return [
        "finding",
        "verify",
        key,
        "--run",
        name,
        "--trigger",
        "Recalculate",
        "--dependency",
        "calculateTax",
    ]


def image(run: str, case: str) -> str:
    return str(load_run(run).observations(case)[-1].screenshot)


def test_finding_page_reads_one_journal_for_five_independent_corrections(tmp_path: Path) -> None:
    key = original(tmp_path)
    assert "VERIFIED FIXED" in command(tmp_path, *correction(key, "fixed"))
    show = ("finding", "show", key, "--page", "2")
    journal = Path(".dokimos/runs/fixed/report.jsonl")
    detail, reads = command_reads("report.jsonl", *show)
    assert all(f"{route} Correction · C{i} Attempt 1" in detail for i, route in enumerate(ROUTES))
    assert reads == [str(journal)]
    repeated, images = command_reads(".png", *show)
    assert repeated == detail
    assert len(images) == len(set(images)) == 5
    assert command(tmp_path, *show).strip() == detail
    journal.write_text(journal.read_text().replace("Tax visible", "Changed", 1))
    changed = command(tmp_path, *show)
    assert (
        "/orders Correction · Evidence unavailable" in changed and changed.count("Observed Tax visible") == 4
    )
    Path(image("fixed", "C2")).write_bytes(OTHER_PNG)
    assert command(tmp_path, *show).count("Evidence unavailable") == 2
    journal.chmod(0o644)
    unavailable, reads = command_reads("report.jsonl", *show)
    assert unavailable.count("Evidence unavailable") == 5 and reads == [str(journal)]


def test_verifying_a_missing_run_cannot_use_an_issued_batch_as_the_run(tmp_path: Path) -> None:
    key = original(tmp_path)
    verify = correction(key, "fixed")
    verify[verify.index("fixed")] = "b.000000000000.fixed"
    assert main(argv=verify) == 1
    assert "status: OPEN" in command(tmp_path, "finding", "show", key)


def test_unchecked_or_still_failing_pages_leave_the_finding_active(tmp_path: Path) -> None:
    key = original(tmp_path)
    partial = correction(key, "partial", ROUTES[:3])
    assert "PASS 3 · FAIL 0 · BLOCKED 2" in command(tmp_path, "report", "partial")
    result = command(tmp_path, *partial)
    assert "Covered 3/5" in result and "Remaining: /returns, /detail" in result
    assert "status: OPEN" in command(tmp_path, "finding", "show", key)
    result = command(tmp_path, *correction(key, "four", failed="/returns"))
    assert "Covered 4/5" in result and "Remaining: /returns" in result
    assert "Exercised: /orders, /invoices, /other, /returns, /detail" in result
    assert "PASS 4 · FAIL 1 · BLOCKED 0" in command(tmp_path, "report", "four")
    assert "status: OPEN" in command(tmp_path, "finding", "show", key)


def test_only_explicit_fresh_evidence_advances_status_once_across_restarts(tmp_path: Path) -> None:
    key = original(tmp_path)
    first = correction(key, "first")
    late = failure(6, "/invoices", key)
    assert "PASS 5" in command(tmp_path, "report", "first")
    assert "status: OPEN" in command(tmp_path, "finding", "show", key)
    for _ in range(2):
        assert "VERIFIED FIXED" in command(tmp_path, *first)
        assert key not in command(tmp_path, "finding", "list", "--route", "/invoices")
        assert key not in command(tmp_path, "context", "--no-sync", "/invoices")
        assert "VERIFIED FIXED" in command(tmp_path, "finding", "list", "--search", "Tax")
    assert main(argv=late) == 1
    assert main(argv=failure(125, "/invoices", key, error="wait_timeout")) == 1
    assert "status: VERIFIED FIXED" in command(tmp_path, "finding", "show", key)
    recurrence = failure(150, "/invoices", key)
    for _ in range(2):
        assert command(tmp_path, *recurrence).strip() == key
        assert "REOPENED" in command(tmp_path, "finding", "list", "--route", "/returns")
        assert key in command(tmp_path, "context", "--no-sync", "/invoices")
        assert "REOPENED" in command(tmp_path, *first)
    second = correction(key, "second", revision="C", at=300)
    assert "VERIFIED FIXED" in command(tmp_path, *second)
    detail = command(tmp_path, "finding", "show", key)
    assert "OPEN → VERIFIED FIXED → REOPENED → VERIFIED FIXED" in detail
    assert "ticket_key: INV-1" in detail and image("run.1", "C1") in detail
    for _ in range(2):
        assert "PASS 5" in command(tmp_path, "report", "second")
        assert command(tmp_path, *recurrence).strip() == key
        assert "VERIFIED FIXED" in command(tmp_path, *second)
        assert command(tmp_path, "finding", "show", key) == detail
    assert image("second", "C4") in command(tmp_path, "finding", "show", key, "--page", "4")


def test_passes_must_cover_the_original_behavior_on_one_changed_deployment(tmp_path: Path) -> None:
    key = original(tmp_path)
    rollback = correction(key, "rollback", revision="A")
    assert "Covered 0/5" in command(tmp_path, *rollback)
    for problem in ("role", "checkpoint", "record", "behavior", "revision", "correction", "source", "later"):
        attempt = correction(key, problem, problem=problem)
        assert "PASS" in command(tmp_path, "report", problem)
        assert "OPEN" in command(tmp_path, *attempt)
    for i, routes in enumerate((ROUTES[:4], ROUTES[4:])):
        assert "OPEN" in command(tmp_path, *correction(key, f"part{i}", routes))
    good = correction(key, "good")
    config = Path(".dokimos/config.toml")
    prior = config.read_text()
    config.write_text(prior.replace("app.example.test", "another.example.test"))
    assert "Covered 0/5" in command(tmp_path, *good)
    config.write_text(prior)
    for bad in (good[:-2], [*good, "--trigger", "Delete"], [*good, "--dependency", "unrelated"]):
        assert main(argv=bad) == 1
    Path(image("run.2", "C1")).write_bytes(OTHER_PNG)
    assert main(argv=good) == 1
    assert "status: OPEN" in command(tmp_path, "finding", "show", key)


def test_distinct_records_on_one_page_need_their_own_evidence(tmp_path: Path) -> None:
    key = original(tmp_path)
    route = ROUTES[-1]
    correction(key, "another", (route,), failed=route, problem="record", at=110)
    assert (
        command(
            tmp_path,
            "finding",
            "add",
            "--title",
            "Tax",
            "--symptom",
            "Blank",
            "--route",
            route,
            "--batch",
            "b.000000000000.another",
            "--trigger",
            "Recalculate",
            "--dependency",
            "calculateTax",
        ).strip()
        == key
    )
    one = command(tmp_path, *correction(key, "one", revision="C"))
    assert "OPEN" in one and "Remaining: /detail" in one
    both = command(tmp_path, *correction(key, "two", problem="both", revision="C"))
    assert "VERIFIED FIXED" in both and "Covered 5/5" in both
    details = command(tmp_path, "finding", "show", key, "--page", "3")
    assert image("two", "C4") in details and image("two", "C5") in details


def test_interruption_rolls_back_all_evidence_and_concurrent_retries_record_once(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    key = original(tmp_path)
    attempt = correction(key, "interrupted")
    final = Path(image("interrupted", "C4"))
    original_image = final.read_bytes()
    final.write_bytes(b"incomplete capture")
    assert main(argv=attempt) == 1
    assert "dokimos report" in capsys.readouterr().err
    detail = command(tmp_path, "finding", "show", key)
    assert "status: OPEN" in detail and "--page 2" not in detail
    final.write_bytes(original_image)
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda _: command(tmp_path, *attempt), range(3)))
    assert len(set(results)) == 1
    assert "OPEN → VERIFIED FIXED" in command(tmp_path, "finding", "show", key)
    assert "--page 3" not in command(tmp_path, "finding", "show", key, "--page", "2")


def test_a_recurrence_recorded_during_verification_blocks_the_fix(tmp_path: Path) -> None:
    key = original(tmp_path)
    correction(key, "raced")
    raced = [True]

    def config(path: Path) -> WorkspaceConfig:
        if raced:
            raced.clear()
            *_, latest = load_run("raced").linked(key)
            record_event("raced", msgspec.structs.replace(latest.decision, attempt=2))
        return load_config(path)

    def verify() -> str:
        with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn, db.write(conn):
            env = ReportEnv(config=config)
            return findings.verify_finding(conn, key, "raced", "Recalculate", "calculateTax", env=env).status

    with pytest.raises(SettingsError, match="Run Report changed"):
        verify()
    detail = command(tmp_path, "finding", "show", key)
    assert "status: OPEN" in detail and "Correction" not in detail
    assert verify() == "OPEN"


def samples(name: str, key: str, count: int, threshold: int) -> list[str]:
    route = "/invoices"
    case = Case("C", "VERIFY FIX" if key else "REPRODUCE", ["Tax"], [route], ["Viewer"])
    at, version = (200, "B") if key else (100, "A")
    live = Live(route, ("#id", "Alpha"), ("#agency", "North"), ("#role", "Viewer"), ("#title", "Tax"))
    plan = (
        Intermittent(
            "Every other",
            "Recalculate",
            "Missing tax",
            "Next row",
            threshold,
            "Check fresh rows",
            ("#cycle", "1"),
            "#revision",
            "css:#tax",
            "visible",
        )
        if threshold
        else None
    )
    deployment = Deployment("visible", at, "https://app.example.test", "web", version, "fix") if key else None
    env = clock(at)
    record_event(name, Start("test", "INV-1", case.criteria, case.pages, [case], ["C"]), env=env)
    decision = Decision(
        "C",
        1,
        "Check tax",
        deployment_fix="fix" if key else "",
        expected="Show tax",
        source="User",
        authorized=True,
        verified=True,
        rule="Current",
        revision=version,
        checkpoint="Tax",
        conditions="Viewer",
        deployment=deployment,
        live=live,
        intermittent=plan,
    )
    record_event(name, decision, env=env)
    issued = record_event(name, Batch("C", 1, version, "item1", snapshot_id="s1"), env=env).batch
    error = None if key else "check_failed"
    last = run_check(issued, "C", route, env, error=error, late=name == "short").began.binding
    assert last.attempt == count
    token = last.batch
    claim = Assessment(
        "C",
        count,
        token,
        "Visible" if key else "Blank",
        "match" if key else "contradiction",
        True,
        finding=key,
        match_basis="Same tax behavior",
    )
    record_event(name, claim, env=env)
    if key:
        return ["finding", "verify", key, "--run", name, "--trigger", "Recalculate"]
    return [
        "finding",
        "add",
        "--route",
        route,
        "--title",
        "Tax",
        "--symptom",
        "Blank",
        "--batch",
        token,
        "--trigger",
        "Recalculate",
    ]


def test_a_shorter_or_missing_profile_cannot_clear_an_intermittent_failure(tmp_path: Path) -> None:
    key = command(tmp_path, *samples("initial", "", 1, 3)).strip()
    for name, count, threshold in (("short", 1, 3), ("single", 1, 0), ("lowered", 2, 2)):
        assert "OPEN" in command(tmp_path, *samples(name, key, count, threshold))
    assert "VERIFIED FIXED" in command(tmp_path, *samples("complete", key, 3, 3))


def test_verification_allows_only_secondary_dependencies_to_change_order(tmp_path: Path) -> None:
    def release(
        name: str,
        dependencies: tuple[str, ...],
        key: str = "",
        *,
        web: str = "v1",
        api: str = "v2",
        data: str = "v1",
    ) -> str:
        at = 200 if key else 100
        case = Case(
            "C",
            "VERIFY FIX" if key else "CHECK BEHAVIOR",
            ["Tax"],
            ["/orders"],
            ["Viewer"],
            dependencies=dependencies,
            fix_components=("api",),
        )
        site = "https://app.example.test"
        versions = {"web": web, "api": api, "data": data, "cache": "v1"}
        components = tuple(
            Deployment("visible", at, site, part, versions[part], "fix" if part == "api" else "")
            for part in dependencies
        )
        env = clock(at)
        record_event(name, Start("test", "INV-1", case.criteria, case.pages, [case], ["C"]), env=env)
        record_event(name, Rollout("start", components), env=env)
        decision = Decision(
            "C",
            1,
            "Tax",
            deployment_fix="fix" if key else "",
            expected="Present",
            source="User",
            authorized=True,
            verified=True,
            rule="Current",
            conditions="Viewer",
            checkpoint="Total",
        )
        record_event(name, decision, env=env)
        token = record_event(name, Batch("C", 1, web, "invoice"), env=env).batch
        run_check(token, "C", "/orders", env)
        claim = Assessment(
            "C",
            1,
            token,
            "Visible" if key else "Blank",
            "match" if key else "contradiction",
            True,
            finding=key,
            match_basis="Same total",
        )
        record_event(name, claim, env=env)
        if key:
            return command(tmp_path, "finding", "verify", key, "--run", name, "--trigger", "Recalculate")
        return command(
            tmp_path,
            "finding",
            "add",
            "--route",
            "/orders",
            "--title",
            "Tax",
            "--symptom",
            "Blank",
            "--batch",
            token,
            "--trigger",
            "Recalculate",
        ).strip()

    initial = ("web", "api", "data")
    swapped = ("web", "data", "api")
    key = release("old", initial, api="v1")
    assert "OPEN" in release("unrelated", initial, key, web="v2", api="v1")
    for name, parts in (
        ("missing", ("web", "api")),
        ("replaced", ("web", "cache", "api")),
        ("moved", ("data", "web", "api")),
    ):
        result = release(name, parts, key)
        assert "## C PASS VERIFY FIX" in command(tmp_path, "report", name)
        assert "OPEN" in result and "Covered 0/1" in result
    with pytest.raises(SettingsError, match="differs from the first dependency"):
        release("wrong-revision", ("api", "web", "data"), key)
    with pytest.raises(SettingsError, match="revision ID is invalid"):
        release("unverified", swapped, key, data="unknown")
    assert "status: OPEN" in command(tmp_path, "finding", "show", key)
    result = release("swapped", swapped, key)
    assert "## C PASS VERIFY FIX" in command(tmp_path, "report", "swapped")
    assert "VERIFIED FIXED" in result and "Covered 1/1" in result


@pytest.mark.parametrize(
    "dependencies, before, after, revision, recheck_start, fixed",
    [
        (("web",), "config", "config", "v1", 200, False),
        (("web",), "config", "config", "v2", 200, True),
        (("web",), "config", "config+api", "v1", 200, False),
        (("web",), "config", "config+api", "v2", 99, False),
        (("web",), "config", "config+api", "v2", 200, True),
        (("web",), "config", "history", "v1", 200, False),
        (("web",), "config", "history", "v2", 200, True),
        (("web",), "history", "config", "v2", 200, True),
        (("web", "api"), "config", "history", "v2", 200, False),
        (("web", "api"), "history", "config", "v2", 200, False),
    ],
)
def test_finding_verification_needs_comparable_revisions_across_gitlab_outages(
    tmp_path: Path,
    dependencies: tuple[str, ...],
    before: str,
    after: str,
    revision: str,
    recheck_start: int,
    fixed: bool,
) -> None:
    def history(at: int, source: str, version: str) -> DeploymentHistory:
        if source != "history":
            parts = (part("api", "v7", observed_ms=at),) if source == "config+api" else ()
            return DeploymentHistory(parts, dict.fromkeys(dependencies, "GitLab unavailable"))
        return DeploymentHistory(
            tuple(part(name, version, "ABC-12", observed_ms=at) for name in dependencies)
        )

    initial = with_revision(clock(100), "v1")
    begin(initial, history(100, before, "v1"), "CHECK BEHAVIOR", *dependencies)
    decide(initial)
    failed = observe(initial, "v1", "contradiction")
    old = load_run("trial").assessed(failed, current=False)
    args = ("--title", "Missing tax", "--symptom", "Tax", "--route", "/orders", "--trigger", "Open")
    key = command(tmp_path, "finding", "add", *args, "--batch", failed).strip()

    configured = "v1" if after == "history" else revision
    opening = with_revision(clock(recheck_start), configured)
    begin(opening, history(recheck_start, after, revision), "VERIFY FIX", *dependencies, run="recheck")
    env = with_revision(clock(200), configured)
    decision = msgspec.structs.replace(old.decision, deployment_fix="ABC-12" if after == "history" else "")
    record_event("recheck", decision, env=env)
    batch = record_event("recheck", Batch("C1", 1, revision, "item1"), env=env).batch
    run_check(batch, "C1", "/orders", env)
    claim = Assessment("C1", 1, batch, "Visible", "match", True, finding=key, match_basis="Same tax cell")
    record_event("recheck", claim, env=env)
    report = command(tmp_path, "report", "recheck")
    assert "## C1 PASS VERIFY FIX" in report
    if after != "history":
        assert f"Application {revision} (from config)" in report
    result = command(tmp_path, "finding", "verify", key, "--run", "recheck", "--trigger", "Open")
    status = "VERIFIED FIXED" if fixed else "OPEN"
    assert status in result and f"Covered {int(fixed)}/1" in result
    assert f"status: {status}" in command(tmp_path, "finding", "show", key)


def test_configured_revision_can_verify_a_finding(tmp_path: Path) -> None:
    key = original(tmp_path)
    config = tmp_path / ".dokimos/config.toml"
    settings = config.read_text()
    for revision, status in (("A", "OPEN"), ("B", "VERIFIED FIXED")):
        config.write_text(settings.replace("[app]", f'[app]\nrevision = "{revision}"', 1))
        verify = correction(key, f"configured-{revision}", revision=revision, problem="config")
        assert "PASS 5" in command(tmp_path, "report", f"configured-{revision}")
        assert status in command(tmp_path, *verify)
        assert f"status: {status}" in command(tmp_path, "finding", "show", key)


def save_check(
    root: Path,
    name: str,
    key: str,
    expected: str,
    *,
    route: str = "/orders",
    pages: tuple[str, ...] = (),
    record: str = "item1",
    api: ApiCheck | None = None,
    response: ApiResult | None = None,
    accessibility: AccessibilityCheck | None = None,
    scanned: ScanResult | None = None,
    matched: str = "",
    unlinked: tuple[tuple[str, ApiResult | ScanResult], ...] = (),
) -> str:
    at, version = (200, "B") if key else (100, "A")
    env = clock(at)
    case = Case(
        "C",
        "VERIFY FIX" if key else "CHECK BEHAVIOR",
        ["Save"],
        list(pages) or [route],
        ["Viewer"],
        api=api,
        accessibility=accessibility,
    )
    cases = [case]
    if unlinked:
        cases.append(msgspec.structs.replace(case, id="D"))
    start = Start("test", "INV-1", case.criteria, case.pages, cases, [c.id for c in cases])
    record_event(name, start, env=env)
    decision = Decision(
        "C",
        1,
        "Save",
        expected=expected,
        source="User",
        authorized=True,
        verified=True,
        rule="Current",
        checkpoint="Save",
        conditions="Viewer",
        deployment_fix="fix" if key else "",
        deployment=Deployment("visible", at, "https://app.example.test", "web", version, "fix")
        if key
        else None,
    )
    record_event(name, decision, env=env)
    batch = Batch(
        "C",
        1,
        version,
        record,
        snapshot_id="s1" if response or scanned else "",
        verify_api=bool(response),
        scan=bool(scanned),
    )
    token = record_event(name, batch, env=env).batch
    run_check(token, "C", route, env, api=response, scan=scanned)
    claim = Assessment(
        "C",
        1,
        token,
        matched or ("Visible" if key else "Save failed"),
        "match" if key or matched else "contradiction",
        True,
        finding=key,
        match_basis="Same save" if key else "",
    )
    record_event(name, claim, env=env)
    for attempt, (actual, result) in enumerate(unlinked, 1):
        record_event(name, msgspec.structs.replace(decision, case="D", attempt=attempt), env=env)
        other = record_event(name, msgspec.structs.replace(batch, case="D", attempt=attempt), env=env).batch
        if isinstance(result, ApiResult):
            run_check(other, "D", route, env, api=result)
        else:
            run_check(other, "D", route, env, scan=result)
        record_event(name, Assessment("D", attempt, other, actual, "match", True), env=env)
    if key:
        return command(root, "finding", "verify", key, "--run", name, "--trigger", "Save")
    return command(
        root,
        "finding",
        "add",
        "--route",
        route,
        "--title",
        "Save",
        "--symptom",
        claim.actual,
        "--batch",
        token,
        "--trigger",
        "Save",
    ).strip()


@pytest.mark.parametrize(
    "check, failure, symptom, unrelated",
    [
        (
            ApiCheck("PATCH", "/orders/:id", 201),
            ApiResult(200),
            "Success visible, received 200",
            ("Success visible, received 202", ApiResult(202)),
        ),
        (
            AccessibilityCheck("label"),
            scan("violation"),
            "Success visible, missing label",
            ("Success visible, missing label", scan(advisory="violation")),
        ),
    ],
)
def test_an_unlinked_required_check_failure_blocks_verification_despite_ui_match(
    tmp_path: Path,
    check: ApiCheck | AccessibilityCheck,
    failure: ApiResult | ScanResult,
    symptom: str,
    unrelated: tuple[str, ApiResult | ScanResult],
) -> None:
    expected = "Success visible\n" + check.label()

    def save(name: str, key: str = "", *unlinked: tuple[str, ApiResult | ScanResult]) -> str:
        response = failure if isinstance(failure, ApiResult) else None
        scanned = failure if isinstance(failure, ScanResult) else None
        return save_check(
            tmp_path,
            name,
            key,
            expected,
            api=check if isinstance(check, ApiCheck) else None,
            response=ApiResult(201) if key and response else response,
            accessibility=check if isinstance(check, AccessibilityCheck) else None,
            scanned=scan() if key and scanned else scanned,
            matched="" if key else symptom,
            unlinked=unlinked,
        )

    key = save("original")
    result = save("repeated", key, (symptom, failure))
    assert "PASS 1 · FAIL 1" in command(tmp_path, "report", "repeated")
    assert "OPEN" in result and "Covered 0/1" in result
    result = save("retried", key, (symptom, failure), unrelated)
    assert "PASS 1 · FAIL 1" in command(tmp_path, "report", "retried")
    assert "OPEN" in result and "Covered 0/1" in result
    assert "status: OPEN" in command(tmp_path, "finding", "show", key)
    assert "VERIFIED FIXED" in save("clean", key, unrelated)
    assert "Correction · D" not in command(tmp_path, "finding", "show", key)


def test_verification_requires_the_original_api_check(tmp_path: Path) -> None:
    api = ApiCheck("PATCH", "/orders/:id", 201)
    other = ApiCheck("PATCH", "/items/:id", 201)
    expected = "API PATCH /orders/:id 201\nAPI PATCH /items/:id 201\nAPI PATCH /orders/:id 200"
    key = save_check(tmp_path, "original", "", expected, api=api, response=ApiResult(200))
    for name, check, response in (
        ("ui", None, None),
        ("different", other, ApiResult(201)),
        ("weaker", ApiCheck("PATCH", "/orders/:id", 200), ApiResult(200)),
        ("missing", api, None),
        ("incomplete", api, ApiResult(gap="incomplete")),
    ):
        result = save_check(tmp_path, name, key, expected, api=check, response=response)
        assert "OPEN" in result and "Covered 0/1" in result and "Remaining: /orders" in result
        assert "status: OPEN" in command(tmp_path, "finding", "show", key)
    assert "VERIFIED FIXED" in save_check(
        tmp_path, "complete", key, expected, api=api, response=ApiResult(201)
    )


def test_verification_requires_the_original_accessibility_rule_and_scope(tmp_path: Path) -> None:
    original = AccessibilityCheck("button-name", "#cart")
    other = AccessibilityCheck("button-name", "#summary")
    framed = AccessibilityCheck("button-name", "#cart", ("#outer",))
    label = AccessibilityCheck("label", "#cart")
    expected = "\n".join(check.label() for check in (original, other, framed, label))

    def check(name: str, key: str, rule: AccessibilityCheck | None, result: ScanResult | None) -> str:
        scoped = msgspec.structs.replace(result, scope=rule.scope()) if rule and result else None
        return save_check(tmp_path, name, key, expected, accessibility=rule, scanned=scoped)

    key = check("original", "", original, scan(advisory="violation"))
    for name, rule, result in (
        ("ui", None, None),
        ("advice", AccessibilityCheck(region="#cart"), scan()),
        ("other", other, scan()),
        ("framed", framed, scan()),
        ("rule", label, scan()),
        ("missing", original, None),
        ("partial", original, scan(gap="frames omitted")),
    ):
        status = check(name, key, rule, result)
        assert "OPEN" in status and "Covered 0/1" in status and "Remaining: /orders" in status
    assert "VERIFIED FIXED" in check("complete", key, original, scan())


def test_advisory_scan_does_not_become_a_required_check(tmp_path: Path) -> None:
    advisory = AccessibilityCheck()
    key = save_check(tmp_path, "original", "", "Save visible", accessibility=advisory, scanned=scan())
    assert "VERIFIED FIXED" in save_check(tmp_path, "ui", key, "Save visible")


@pytest.mark.parametrize(
    "declared, observed, rechecked",
    [
        ("/orders/:order", "/orders/:id", "/orders/:id"),
        ("web:/orders/:order", "/orders/:id", "/orders/:id"),
        ("/orders/:id/", "/orders/:id", "/orders/:id"),
        ("/orders/:id", "/orders/:id", "/orders/:order"),
        ("/orders/:id", "/orders/:order", "/orders/:id"),
    ],
)
def test_recording_and_verification_match_equivalent_pages_and_keep_the_evidence(
    tmp_path: Path, declared: str, observed: str, rechecked: str
) -> None:
    key = save_check(tmp_path, "original", "", "Save visible", route=observed, pages=(declared,))
    assert "## C FAIL CHECK BEHAVIOR" in command(tmp_path, "report", "original")
    assert key in command(tmp_path, "finding", "list", "--route", "/orders/:id")
    original = load_run("original")
    assert original.start.cases[0].pages == [declared]
    assert original.proof("C", 1)[0].route == observed
    result = save_check(tmp_path, "fixed", key, "Save visible", route=rechecked, pages=(declared,))
    assert "## C PASS VERIFY FIX" in command(tmp_path, "report", "fixed")
    assert "VERIFIED FIXED" in result and "Covered 1/1: /orders/:id" in result
    assert load_run("fixed").start.cases[0].pages == [declared]
    detail = command(tmp_path, "finding", "show", key)
    assert "/orders/:id Failure · C Attempt 1" in detail and f"{rechecked} Correction · C Attempt 1" in detail


@pytest.mark.parametrize(
    "declared, record",
    [
        ("/orders/1", "item1"),
        ("/orders/:id?", "item1"),
        ("/returns/:id", "item1"),
        ("/orders/:order", "item2"),
    ],
)
def test_a_passing_case_must_cover_the_original_page_and_record(
    tmp_path: Path, declared: str, record: str
) -> None:
    key = save_check(tmp_path, "original", "", "Save visible", route="/orders/:id")
    result = save_check(
        tmp_path,
        "recheck",
        key,
        "Save visible",
        route="/orders/:id",
        pages=(declared, "/other"),
        record=record,
    )
    assert "## C PASS VERIFY FIX" in command(tmp_path, "report", "recheck")
    assert "OPEN" in result and "Covered 0/1" in result


def test_equivalent_pages_still_require_the_original_api_check(tmp_path: Path) -> None:
    route = "/orders/:id"
    expected = "API PATCH /orders/:id 201"
    key = save_check(
        tmp_path,
        "original",
        "",
        expected,
        route=route,
        api=ApiCheck("PATCH", route, 201),
        response=ApiResult(200),
    )
    result = save_check(tmp_path, "ui", key, expected, route=route, pages=("web:/orders/:order",))
    assert "## C PASS VERIFY FIX" in command(tmp_path, "report", "ui")
    assert "OPEN" in result and "Covered 0/1" in result
