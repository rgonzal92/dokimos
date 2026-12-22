"""Record only confirmed corrections or recurrences, never a requested status."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import msgspec
import pytest

from dokimos.core import SettingsError
from dokimos.core.build import running_build
from dokimos.core.config import WorkspaceConfig, load_config
from dokimos.core.report import (
    Assessment,
    Batch,
    Began,
    Case,
    Decision,
    Deployment,
    Intermittent,
    Live,
    Observation,
    ReportEnv,
    Rollout,
    Start,
    journal,
)
from dokimos.store import db, findings
from dokimos.store.db import now_ms
from dokimos.surface.cli import main
from sample_code import command
from test_finding_history import ROUTES, failure
from test_finding_history import setup as setup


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
    counts = dict(console=0, page=0, http=0, graphql_checked=0, graphql_errors=0, graphql_incomplete=0)
    if problem == "behavior":
        cases[-1] = msgspec.structs.replace(cases[-1], intent="CHECK BEHAVIOR")
    if problem in ("both", "later"):
        cases.append(Case("C5", "VERIFY FIX", ["Show tax"], [ROUTES[-1]], ["Viewer"]))
    with journal(name, create=True) as (_, append):
        append(
            Start("test", "FIX-9", ["Show tax"], list(ROUTES), cases, [c.id for c in cases], started_ms=at)
        )
        for i, case in enumerate(cases):
            route = case.pages[0]
            if route not in routes:
                continue
            different = problem if i == 4 else ""
            version = "C" if different == "revision" else revision
            correction_id = "other" if different == "correction" else "tax-change"
            proof = Deployment("visible", at, "https://app.example.test", "web", version, correction_id)
            append(
                Decision(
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
                    deployment_fix=correction_id,
                    deployment=None if different == "behavior" else proof,
                )
            )
            token = f"b.{i:012d}.{name}"
            second = different == "record" or i == 5 and problem == "both"
            batch = Batch(case.id, 1, version, "item2" if second else "item1", token, "tool")
            append(batch)
            began = Began(batch, at + 10 + i, ["check"])
            append(began)
            image = Path(".dokimos/runs") / name / f"{case.id}.png"
            image.touch(mode=0o600)
            image.write_bytes(b"\x89PNG\r\n\x1a\n" + token.encode())
            append(Observation(began, 5, 1, route, counts, str(image), None))
            unlinked = i == 5 and problem == "later"
            wrong = route == failed or unlinked
            append(
                Assessment(
                    case.id,
                    1,
                    token,
                    "Blank" if wrong else "Tax visible",
                    "contradiction" if wrong else "match",
                    True,
                    finding="" if unlinked else key,
                    match_basis="" if unlinked else "Same tax checkpoint after recalculation",
                )
            )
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
    assert "ticket_key: INV-1" in detail and "run.1/tax.png" in detail
    for _ in range(2):
        assert "PASS 5" in command(tmp_path, "report", "second")
        assert command(tmp_path, *recurrence).strip() == key
        assert "VERIFIED FIXED" in command(tmp_path, *second)
        assert command(tmp_path, "finding", "show", key) == detail
    assert "second/C4.png" in command(tmp_path, "finding", "show", key, "--page", "4")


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
    image = Path(".dokimos/runs/run.2/tax.png")
    image.write_bytes(b"\x89PNG\r\n\x1a\nwrong")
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
            "b.000000000004.another",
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
    assert "two/C4.png" in details and "two/C5.png" in details


def test_interruption_rolls_back_all_evidence_and_concurrent_retries_record_once(tmp_path: Path) -> None:
    key = original(tmp_path)
    attempt = correction(key, "interrupted")
    final = Path(".dokimos/runs/interrupted/C4.png")
    original_image = final.read_bytes()
    final.write_bytes(b"incomplete capture")
    assert main(argv=attempt) == 1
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
            with journal("raced") as (events, append):
                latest = [e for e in events if isinstance(e, Decision)][-1]
                append(msgspec.structs.replace(latest, attempt=2))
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
    counts = dict(console=0, page=0, http=0, graphql_checked=0, graphql_errors=0, graphql_incomplete=0)
    with journal(name, create=True) as (_, append):
        append(Start("test", "INV-1", case.criteria, case.pages, [case], ["C"], started_ms=at))
        for n in range(1, count + 1):
            append(
                Decision(
                    "C",
                    n,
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
                    offset=n - 1,
                )
            )
            token = f"b.{n:012d}.{name}"
            batch = Batch("C", n, version, "item1", token, "tool", snapshot_id="s1")
            append(batch)
            began = Began(batch, at + n, ["check"])
            append(began)
            image = Path(".dokimos/runs") / name / f"{n}.png"
            image.touch(mode=0o600)
            image.write_bytes(b"\x89PNG\r\n\x1a\n" + token.encode())
            append(
                Observation(
                    began,
                    5,
                    int(bool(key)),
                    route,
                    counts,
                    str(image),
                    None if key else "check_failed",
                    live_checked=True,
                    generation=n if plan and name != "short" else 0,
                )
            )
        append(
            Assessment(
                "C",
                count,
                token,
                "Visible" if key else "Blank",
                "match" if key else "contradiction",
                True,
                finding=key,
                match_basis="Same tax behavior",
            )
        )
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


def test_a_change_outside_the_corrected_component_does_not_verify_a_fix(tmp_path: Path) -> None:
    def release(name: str, web: str, api: str, key: str = "") -> str:
        at = now_ms()
        case = Case(
            "C",
            "VERIFY FIX" if key else "CHECK BEHAVIOR",
            ["Tax"],
            ["/orders"],
            ["Viewer"],
            dependencies=("web", "api"),
            fix_components=("api",),
        )
        components = (
            Deployment("visible", at, "https://app.example.test", "web", web, ""),
            Deployment("visible", at, "https://app.example.test", "api", api, "fix"),
        )
        token = f"b.000000000001.{name}"
        with journal(name, create=True) as (_, append):
            append(Start("test", "INV-1", case.criteria, case.pages, [case], ["C"], started_ms=at))
            rollout = Rollout("start", components)
            append(rollout)
            append(
                Decision(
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
            )
            batch = Batch("C", 1, web, "invoice", token, running_build())
            append(batch)
            began = Began(batch, rollout.at, ["check"])
            append(began)
            image = Path(".dokimos/runs") / name / "tax.png"
            image.touch(mode=0o600)
            image.write_bytes(b"\x89PNG\r\n\x1a\n" + token.encode())
            counts = dict(
                console=0, page=0, http=0, graphql_checked=0, graphql_errors=0, graphql_incomplete=0
            )
            append(Observation(began, 0, 1, "/orders", counts, str(image), None))
            append(
                Assessment(
                    "C",
                    1,
                    token,
                    "Visible" if key else "Blank",
                    "match" if key else "contradiction",
                    True,
                    finding=key,
                    match_basis="Same total",
                )
            )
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

    key = release("old", "v1", "v1")
    assert "OPEN" in release("unrelated", "v2", "v1", key)
    assert "VERIFIED FIXED" in release("fixed", "v1", "v2", key)
