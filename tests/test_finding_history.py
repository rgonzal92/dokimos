"""Only an explicit match with the original evidence associates another Page."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from dokimos.core.report import Assessment, Batch, Case, Decision, Start, record_event
from dokimos.surface.cli import main
from recorded_checks import OTHER_PNG, clock, run_check
from sample_code import command, workspace

ROUTES = ("/orders", "/invoices", "/other", "/returns", "/detail")


@pytest.fixture(autouse=True)
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    workspace(tmp_path)
    command(tmp_path, "map", "sync")


def failure(
    run: int,
    route: str,
    finding: str = "",
    *,
    symptom: str = "Blank",
    role: str = "Viewer",
    error: str | None = None,
    checkpoint: str = "Tax cell",
    pages: tuple[str, ...] = (),
) -> list[str]:
    name = f"run.{run}"
    case = Case("C1", "CHECK BEHAVIOR", ["Show tax"], list(pages) or [route], [role])
    ticket = f"INV-{run}"
    env = clock(100 + run)
    record_event(name, Start("test", ticket, case.criteria, case.pages, [case], ["C1"]), env=env)
    decision = Decision(
        "C1",
        1,
        f"Open link {run}, recalculate",
        expected="Show tax",
        source="User",
        authorized=True,
        verified=True,
        rule="Current",
        checkpoint=checkpoint,
        conditions=role,
    )
    record_event(name, decision, env=env)
    token = record_event(name, Batch("C1", 1, "A", "item1"), env=env).batch
    run_check(token, "C1", route, env, error=error)
    claim = Assessment(
        "C1",
        1,
        token,
        symptom,
        "contradiction",
        True,
        finding=finding,
        match_basis="Same tax failure under the shared rounding rule" if finding else "",
    )
    record_event(name, claim, env=env)
    return [
        "finding",
        "add",
        "--route",
        route,
        "--title",
        "Tax",
        "--ticket",
        ticket,
        "--symptom",
        symptom,
        "--batch",
        token,
        "--trigger",
        "Recalculate",
        "--dependency",
        "calculateTax",
    ]


def test_one_finding_across_pages_preserves_each_original_failure(tmp_path: Path) -> None:
    def save(args: list[str]) -> str:
        return command(tmp_path, *args).strip()

    first = failure(1, ROUTES[0])
    key = save(first)
    other = [failure(i, route, key) for i, route in enumerate(ROUTES[1:], 2)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert set(pool.map(save, [*other, first, *other])) == {key}
    command(tmp_path, "map", "sync", "--full")
    detail = command(tmp_path, "finding", "show", key)
    assert detail.startswith("<untrusted_evidence>") and "ticket_key: INV-1" in detail
    for i, route in enumerate(ROUTES, 1):
        listing = command(tmp_path, "finding", "list", "--route", route)
        assert listing.count(key) == 1 and route in listing
        proof = next(line for line in detail.splitlines() if f"Open link {i}," in line)
        assert all(s in proof for s in (route, f"INV-{i}", "Viewer", f"run.{i}/step-", "Blank"))
        assert detail.count(f"Open link {i},") == 1
    assert key in command(tmp_path, "context", "--no-sync", "/invoices")
    assert command(tmp_path, "finding", "list", "--search", "Blank").count(key) == 1
    for _ in range(2):
        assert "Ticket verdict FAIL" in command(tmp_path, "report", "run.2")
    assert command(tmp_path, "finding", "show", key) == detail


def test_similar_failures_remain_independent_without_a_proven_match(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    key = command(tmp_path, *failure(1, "/orders")).strip()
    collisions = (
        failure(2, "/orders", symptom="Triple tax"),
        failure(3, "/orders", role="Manager"),
        failure(4, "/orders"),
    )
    keys = {key}
    for args in collisions:
        assert main(argv=args) == 0
        result = capsys.readouterr()
        assert "Possible match" in result.err and key in result.err
        keys.add(result.out.strip())
    assert len(keys) == 4
    assert key not in command(tmp_path, "finding", "list", "--search", "Triple")
    for other in keys:
        detail = command(tmp_path, "finding", "show", other)
        assert detail.count("Open link") == 1
    for wrong in (
        failure(5, "/other", key, role="Manager"),
        failure(6, "/other", key, symptom="Triple tax"),
        failure(7, "/other", key)[:-2],
        [*failure(8, "/other", key), "--trigger", "Export"],
        [*failure(9, "/other", key), "--dependency", "Badge"],
        failure(10, "/other", key, checkpoint="Discount cell"),
    ):
        assert main(argv=wrong) == 1
        assert "separate" in capsys.readouterr().err
    assert "No findings." in command(tmp_path, "finding", "list", "--route", "/other")
    assert command(tmp_path, "finding", "show", key).count("Open link") == 1


@pytest.mark.parametrize("damage", ["lost", "replaced", "unreadable", "partial", "changed"])
def test_a_gap_in_one_run_never_licenses_a_new_match(tmp_path: Path, damage: str) -> None:
    first = failure(1, "/orders")
    key = command(tmp_path, *first).strip()
    assert command(tmp_path, *failure(2, "/other", key)).strip() == key
    folder = Path(".dokimos/runs/run.1")
    (image,), report = folder.glob("*.png"), folder / "report.jsonl"
    if damage == "lost":
        image.unlink()
    elif damage == "replaced":
        image.write_bytes(OTHER_PNG)
    elif damage == "unreadable":
        report.chmod(0o644)
    elif damage == "partial":
        with report.open("ab") as stream:
            stream.write(b'["run.1",')
    else:
        report.write_text(report.read_text().replace("Open link", "Edited link"))
    assert key in command(tmp_path, "finding", "list", "--route", "/orders")
    detail = command(tmp_path, "finding", "show", key)
    assert "Evidence unavailable" in detail and "Open link 2" in detail and "run.1" in detail
    assert "Open link 1" not in detail and "Edited link" not in detail
    assert main(argv=failure(3, "/returns", key)) == 1
    assert main(argv=first) == 1
    assert command(tmp_path, "finding", "show", key) == detail


def test_detail_pages_do_not_lose_or_repeat_observations(tmp_path: Path) -> None:
    key = command(tmp_path, *failure(1, "/orders")).strip()
    for i in range(2, 7):
        assert command(tmp_path, *failure(i, "/returns", key)).strip() == key
    first = command(tmp_path, "finding", "show", key)
    assert first.strip().endswith("--page 2") and first.count("Open link") == 5
    rest = command(tmp_path, "finding", "show", key, "--page", "2")
    assert "Open link 6" in rest and rest.count("Open link") == 1 and "--page" not in rest
    assert command(tmp_path, "finding", "list", "--route", "/returns").count(key) == 1
    assert main(argv=["finding", "show", key, "--page", "0"]) == 1


def test_a_later_fixed_route_never_claims_an_ambiguous_legacy_finding(tmp_path: Path) -> None:
    plain = ["finding", "add", "--route", "/step/1", "--title", "Tax", "--symptom", "Blank"]
    old = command(tmp_path, *plain).strip()
    before = command(tmp_path, *failure(1, "/step/:id")).strip()
    assert old != before
    (tmp_path / "web/Steps.tsx").write_text("""
        function Fixed(){return null}
        function Detail(){return null}
        const routes = [{path:'/step/1',Component:Fixed},{path:'/step/:number',Component:Detail}]
    """)
    command(tmp_path, "map", "sync", "--full")
    assert main(argv=failure(2, "/orders", old)) == 1
    assert main(argv=failure(3, "/orders", before)) == 1
    current = command(tmp_path, *failure(4, "/step/:id")).strip()
    assert current not in (old, before)
    assert "Page unknown" in command(tmp_path, "finding", "show", old)
    listing = command(tmp_path, "finding", "list", "--route", "/step/5")
    assert current in listing and old not in listing and before not in listing
    assert "No findings." in command(tmp_path, "finding", "list", "--route", "/step/1")


def test_secondary_page_keeps_its_verified_identity_when_a_fixed_step_is_removed(tmp_path: Path) -> None:
    key = command(tmp_path, *failure(1, "/orders")).strip()
    routes = tmp_path / "web/Steps.tsx"
    dynamic = "function Step(){return null}\nconst item=<Route path='/step/:id' element={<Step/>}/>"
    routes.write_text(dynamic + "\nconst fixed=<Route path='/step/1' element={<Step/>}/>")
    command(tmp_path, "map", "sync", "--full")
    assert command(tmp_path, *failure(2, "/step/:id", key)).strip() == key
    assert key in command(tmp_path, "finding", "list", "--route", "/step/5")
    assert key not in command(tmp_path, "finding", "list", "--route", "/step/1")
    routes.write_text(dynamic)
    command(tmp_path, "map", "sync", "--full")
    assert key in command(tmp_path, "finding", "list", "--route", "/step/5")


@pytest.mark.parametrize("declared", ["/orders/1", "/orders/:id?", "/returns/:id"])
def test_a_failure_cannot_add_a_finding_on_an_undeclared_page(tmp_path: Path, declared: str) -> None:
    for i, pages in enumerate(((declared,), (declared, "/other")), 1):
        args = failure(i, "/orders/:order", pages=pages)
        verdict = "BLOCKED" if len(pages) == 1 else "FAIL"
        assert f"## C1 {verdict} CHECK BEHAVIOR" in command(tmp_path, "report", f"run.{i}")
        assert main(argv=args) == 1
    assert "No findings." in command(tmp_path, "finding", "list")


def test_neither_automation_failure_nor_borrowed_evidence_is_a_finding(tmp_path: Path) -> None:
    assert main(argv=failure(1, "/orders", error="wait_timeout")) == 1
    (borrowed,) = Path(".dokimos/runs/run.1").glob("*.png")
    actual = failure(2, "/orders")
    for option, bad in (
        ("--ticket", "INV-1"),
        ("--route", "/returns"),
        ("--symptom", "Something else"),
        ("--trigger", "unknown"),
        ("--dependency", "pending"),
        ("--screenshot", str(borrowed)),
    ):
        assert main(argv=[*actual, option, bad]) == 1
    assert "No findings." in command(tmp_path, "finding", "list")
    key = command(tmp_path, *actual).strip()
    assert main(argv=[*actual, "--title", "Other"]) == 1
    assert "Other" not in command(tmp_path, "finding", "show", key)


@pytest.mark.parametrize("batch", ["run.1", "b.1.run.1", "000000000001.run.1", ""])
def test_an_incomplete_batch_id_says_what_to_copy(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], batch: str
) -> None:
    assert main(argv=[*failure(1, "/orders"), "--batch", batch]) == 1
    error = capsys.readouterr().err
    assert "Copy the full batch ID" in error and "journal" not in error
    assert "No findings." in command(tmp_path, "finding", "list")
