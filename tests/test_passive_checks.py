"""Grade, count and describe the evidence of the two passive checks without a browser or a report."""

from typing import Any

import pytest

from dokimos.core.accessibility import AccessibilityCheck, RuleResult, ScanResult
from dokimos.core.api import ApiCheck, ApiResult

SAVE = ApiCheck("PATCH", "/orders/:id", 200)
LABEL = "API PATCH /orders/:id 200"


@pytest.mark.parametrize(
    ("results", "verdict"),
    [
        ([ApiResult(200)], "PASS"),
        ([ApiResult(201)], "FAIL"),
        ([ApiResult(gap="ambiguous")], "BLOCKED"),
        ([None], "BLOCKED"),
        ([], "BLOCKED"),
        ([ApiResult(200), ApiResult(200)], "BLOCKED"),
        ([ApiResult(201), ApiResult(201)], "BLOCKED"),
    ],
)
def test_an_api_check_credits_one_known_response(results: list[ApiResult | None], verdict: str) -> None:
    assert SAVE.verdict(results) == verdict


def test_an_api_check_counts_and_describes_each_result() -> None:
    results = {"b1": ApiResult(200), "b2": ApiResult(201), "b3": ApiResult(gap="redirect"), "b4": None}
    assert [SAVE.outcome(result) for result in results.values()] == ["matched", "mismatched", "gap", "gap"]
    assert list(SAVE.report(results)) == [
        f"{LABEL} · observed 200 · batch b1",
        f"{LABEL} · observed 201 · batch b2",
        f"{LABEL} · Gap · redirect · batch b3",
        f"{LABEL} · Gap · no evidence · batch b4",
    ]


@pytest.mark.parametrize(
    ("requires", "planned", "missing"),
    [
        ("status", "one response to the click", "no selected action"),
        ("readback", *["Independent API reads are disabled. The saved value remains unverified."] * 2),
    ],
)
def test_an_api_check_names_its_gap(requires: Any, planned: str, missing: str) -> None:
    check = ApiCheck("PATCH", "/orders/:id", 200, requires)
    assert check.proof() == f"{LABEL} · {planned}"
    assert list(check.report({})) == [f"{LABEL} · Gap · {missing}"]


def scan(outcome: Any = "passed", gap: Any = "", *, advisory: Any = "passed") -> ScanResult:
    """A scan where only `label` has the given outcome and every other rule has the advisory one."""
    rules: tuple[Any, ...] = ("button-name", "label", "image-alt", "color-contrast")
    found = {rule: outcome if rule == "label" else advisory for rule in rules}
    rows = (RuleResult(r, o, "none", int(o != "inapplicable"), "document") for r, o in found.items())
    return ScanResult(gap, tuple(rows))


@pytest.mark.parametrize(
    ("scans", "verdict"),
    [
        ([scan()], "PASS"),
        ([scan(advisory="violation")], "PASS"),
        ([scan("violation")], "FAIL"),
        ([scan("violation", "truncated")], "BLOCKED"),
        ([scan("manual review")], "BLOCKED"),
        ([scan("inapplicable")], "BLOCKED"),
        ([scan(gap="frames omitted")], "BLOCKED"),
        ([None], "BLOCKED"),
        ([], "BLOCKED"),
        ([scan(), None], "BLOCKED"),
        ([None, scan("violation")], "FAIL"),
    ],
)
def test_an_accessibility_check_grades_only_its_required_rule(
    scans: list[ScanResult | None], verdict: str
) -> None:
    assert AccessibilityCheck("label").verdict(scans) == verdict
    assert AccessibilityCheck().verdict(scans) == "PASS"


def test_an_accessibility_check_counts_a_partial_scan_as_a_gap_and_its_rules() -> None:
    check = AccessibilityCheck("label")
    assert list(check.outcomes(None)) == ["gap"]
    assert list(check.outcomes(scan("violation"))) == ["passed", "violation", "passed", "passed"]
    assert list(check.outcomes(scan(gap="truncated"))) == ["gap", *["passed"] * 4]


def test_an_accessibility_check_reports_gaps_and_repeats_rows_only_in_a_new_state() -> None:
    check = AccessibilityCheck("label", "dialog", ("#orders",))
    label = "Accessibility label in #orders > dialog"
    row = RuleResult("label", "violation", "serious", 2, "element 4", (4, 9))
    advice = RuleResult("image-alt", "passed", "none", 1, "element 5", (5,))
    partial = ScanResult("truncated", (row, advice))
    scans = [("s1", "b1", partial), ("s1", "b2", partial), ("s2", "b3", partial), ("s2", "b4", None)]
    rows = "Required label violation (2, serious, elements 4, 9)"
    rows += " · Advisory image-alt passed (1, none, element 5)"
    assert list(check.report(scans)) == [
        f"b1 · {label} · axe-core 4.14.1 · {rows} · Gap: truncated",
        f"b2 · {label} · axe-core 4.14.1 · Gap: truncated",
        f"b3 · {label} · axe-core 4.14.1 · {rows} · Gap: truncated",
        f"b4 · {label} · Gap: unavailable",
    ]
    assert len(list(check.report([("s1", "b1", scan()), ("s1", "b2", scan())]))) == 1


def test_only_a_required_rule_needs_confirmation_and_a_scan() -> None:
    required, advice = AccessibilityCheck("label"), AccessibilityCheck()
    assert required.confirmation() == "Accessibility label in document"
    assert list(required.report([])) == ["Accessibility label in document · Gap · no scan recorded"]
    assert advice.confirmation() == "" and list(advice.report([])) == []
    assert advice.proof() == "Accessibility advisory in document · scan at a UI Check"
