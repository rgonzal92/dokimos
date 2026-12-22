import pytest

from dokimos.surface.cli import main
from test_report import record, start
from test_report import workspace as workspace


def decision(case: str, attempt: int = 1) -> dict[str, object]:
    return dict(
        kind="decision",
        case=case,
        attempt=attempt,
        note="Read list",
        rule="Current",
        authorized=True,
        verified=True,
        source="AC1",
        expected="Open visible",
    )


def fault(case: str, category: str = "automation", attempt: int = 1) -> dict[str, object]:
    return dict(
        kind="fault",
        case=case,
        attempt=attempt,
        category=category,
        cause="list",
        basis="Locator missing from snapshot",
        independent_evidence="Automation log names an unsupported locator",
    )


@pytest.mark.parametrize("command", ["test", "run", "bug-hunt"])
def test_stop_before_fourth_case(command: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert record(start(command) | {"selected": [f"C{i}" for i in range(20)]}) == 0
    for case, attempt in [("C0", 1), ("C0", 2), ("C0", 3), ("C1", 1), ("C2", 1)]:
        assert record(decision(case, attempt)) == 0
        assert record(fault(case, attempt=attempt)) == 0
    assert record(decision("C3")) == 1
    assert record(dict(kind="batch", case="C2", attempt=1, record="other", revision="abc")) == 1
    assert main(argv=["report", "trial"]) == 0
    report = capsys.readouterr().out
    assert "BLOCKED 20" in report and "Locator missing" in report


def test_pause_for_unclear_cause_then_stop_for_safety() -> None:
    assert record(start()) == 0
    assert record(decision("C0")) == 0
    assert record(fault("C0", "unknown")) == 0
    assert record(decision("C0", attempt=2)) == 1
    assert record(fault("C1", "environment")) == 1
    assert record(fault("C0", "environment")) == 0
    assert record(decision("C1")) == 0
    assert record(fault("C1", "safety")) == 0
    assert record(decision("C2")) == 1
    assert record(fault("C1", "automation")) == 1
    assert record(dict(kind="review", evidence="Done", resolved=[])) == 1


def multi_page_start(pages_by_case: list[tuple[str, list[str]]]) -> dict[str, object]:
    pages = list(dict.fromkeys(p for _, ps in pages_by_case for p in ps))
    return start("run") | dict(
        pages=pages,
        cases=[
            dict(id=cid, intent="CHECK BEHAVIOR", criteria=["AC1"], pages=ps, prerequisites=["Viewer"])
            for cid, ps in pages_by_case
        ],
        selected=[cid for cid, _ in pages_by_case],
        gaps=["Opening note"],
    )


def test_page_scoped_automation_stop_lets_unrelated_pages_finish() -> None:
    scope = multi_page_start(
        [
            ("C0", ["/broken"]),
            ("C1", ["/broken"]),
            ("C2", ["/broken"]),
            ("C3", ["/broken"]),
            ("C4", ["/healthy"]),
            ("C5", ["/broken", "/healthy"]),
        ]
    )
    assert record(scope) == 0
    for case in ("C0", "C1", "C2"):
        assert record(decision(case)) == 0
        assert record(fault(case, "automation")) == 0
    assert record(decision("C3")) == 1
    assert record(decision("C5")) == 1
    assert record(decision("C4")) == 0
    assert record(decision("C3")) == 1
    assert (
        record(
            dict(
                kind="review",
                item="g1",
                source="user",
                reference="Confirmed",
                resolved=["Opening note"],
                evidence="Confirmed",
            )
        )
        == 0
    )


def test_unknown_fault_isolates_case_until_three_distinct_pages_and_allows_review() -> None:
    scope = multi_page_start([("C0", ["/a"]), ("C1", ["/b"]), ("C2", ["/c"]), ("C3", ["/d"])])
    assert record(scope) == 0
    assert record(decision("C0")) == 0
    assert record(fault("C0", "unknown")) == 0
    assert record(decision("C0", attempt=2)) == 1
    assert (
        record(
            dict(
                kind="review",
                item="g1",
                source="user",
                reference="Confirmed",
                resolved=["Opening note"],
                evidence="Confirmed",
            )
        )
        == 0
    )
    assert record(decision("C1")) == 0
    assert record(fault("C1", "unknown")) == 0
    assert record(decision("C2")) == 0
    assert record(fault("C2", "unknown")) == 0
    assert record(decision("C3")) == 1
    assert record(dict(kind="review", evidence="Later", resolved=[])) == 1


def test_different_causes_and_unrelated_blocks_break_the_streak() -> None:
    assert record(start()) == 0
    for i, category in enumerate(
        (
            "automation",
            "automation",
            "environment",
            "environment",
            "independent",
            "environment",
            "environment",
        )
    ):
        case = f"C{i}"
        assert record(decision(case)) == 0
        assert record(fault(case, category)) == 0
    assert record(decision("C7")) == 0


@pytest.mark.parametrize("category", ["safety", "independent"])
def test_frost_fault_errors(category: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert record(start()) == 0
    assert record(decision("C0")) == 0
    for change, field in (
        (dict(cause="bad frost"), "cause"),
        (dict(category="glacier"), "category"),
        (dict(basis=""), "basis"),
    ):
        assert record(fault("C0", category) | change) == 1
        error = capsys.readouterr().err
        assert field in error and "bad frost" not in error and "glacier" not in error
    assert (
        record(dict(kind="review", resolved=["Uncertain action on coil. Never replay."], evidence="Fog")) == 1
    )
    assert "resolved" in capsys.readouterr().err
    assert record(fault("C0", category)) == 0


@pytest.mark.parametrize("category", ["automation", "environment"])
def test_fault_source(category: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert record(start()) == record(decision("C0")) == 0
    bad = fault("C0", category)
    del bad["independent_evidence"]
    assert record(bad) == 1 and "fault.independent_evidence" in capsys.readouterr().err
    assert record(bad | {"independent_evidence": bad["basis"]}) == 1
    assert record(fault("C0", category)) == 0
