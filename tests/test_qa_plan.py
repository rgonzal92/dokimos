"""Check the offline planning benchmark's own scoring, never today's Dokimos results."""

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from qa_plan import Subject

ITEMS: dict[str, Any] = {
    "seats.min": {"kind": "rule", "pages": ["/forms"], "match": [["seats", "min", "5"]]},
    "seats.over": {
        "kind": "boundary",
        "pages": ["/forms"],
        "match": [["seats", "251"]],
        "critical": True,
        "construct": "ts-guard",
    },
    "role.admin": {"kind": "condition", "pages": [], "match": [['role === "Admin"'], ["Admin only"]]},
}
TICKET: dict[str, Any] = {"pages": ["/forms", "/help"], "items": list(ITEMS), "tests": []}


def test_score_counts_against_the_rubric_and_keeps_known_misses_visible() -> None:
    from qa_rubric import Observation, Unit, score

    seen = Observation(
        pages=["/forms", "/forms", "/other"],
        units=[
            Unit("/forms", "seats min 5", "a:1"),
            Unit("/forms", "seats min 5", "a:1"),
            Unit("/help", "seats 251", "a:2"),
            Unit("", "checks role === 'Admin'", "a:3"),
        ],
    )
    result = score(TICKET, ITEMS, seen)
    assert result["rubric_recall"] == {
        "page": [1, 2],
        "rule": [1, 1],
        "boundary": [0, 1],
        "condition": [1, 1],
    }
    assert result["rubric_precision"] == {"page": [1, 2], "obligation": [2, 3]}
    assert result["missing_items"] == ["/help", "seats.over"]
    assert result["missing_critical"] == ["seats.over"]
    assert result["extra_items"] == ["/help: seats 251", "/other"]
    assert result["duplicates"] == 2
    assert result["constructs"] == {"ts-guard": [0, 1]}


def test_terms_match_whole_values_only() -> None:
    from qa_rubric import Observation, Unit, score

    dotted = score(TICKET, ITEMS, Observation(units=[Unit("/forms", "form.seats min 5")]))
    assert dotted["rubric_recall"]["rule"] == [1, 1]
    for text in ("seats min 50", "seats min 15", "seats minimum 5", "seats min 5.5", "seats min 1.5"):
        result = score(TICKET, ITEMS, Observation(units=[Unit("/forms", text)]))
        assert result["rubric_recall"]["rule"] == [0, 1], text


def test_stale_flags_separate_changed_rules_from_moved_ones() -> None:
    from qa_rubric import Observation, Unit, score

    moved = {"kind": "rule", "pages": [], "match": [["total > 100"]]}
    old = {"kind": "rule", "pages": [], "match": [["coupon max 30"]]}
    ticket = {"pages": [], "items": ["moved"], "edit": {"outdated": {"old": old}, "unchanged": ["moved"]}}
    seen = Observation(units=[Unit("", "coupon max 50")])
    assert score(ticket, {"moved": moved}, seen)["stale_case"] == "not available"
    both = seen._replace(stale=[Unit("", "coupon max 30"), Unit("", "total > 100")])
    result = score(ticket, {"moved": moved}, both)
    assert result["stale_case"] == {"recall": [1, 1], "missing": [], "wrongly_flagged": ["moved"]}
    assert result["outdated_rules_shown"] == []


def test_code_values_that_contradict_the_ticket_must_stay_suggestions() -> None:
    from qa_rubric import Observation, Unit, score

    ticket = {"pages": [], "items": [], "conflicts": {"cutoff": {"pages": [], "match": [["24"]]}}}
    rule = Unit("/cancel", "hoursLeft < 24")
    suggested = score(ticket, {}, Observation(units=[rule]))
    assert suggested["unsupported_expected"] == []
    assert suggested["conflicts_raised_as_unconfirmed"] == [1, 1]
    confirmed = score(ticket, {}, Observation(units=[rule], expected=[rule]))
    assert confirmed["unsupported_expected"] == ["cutoff"]
    assert confirmed["conflicts_raised_as_unconfirmed"] == [0, 1]


def test_overlap_uses_only_shared_entries() -> None:
    from qa_rubric import overlap

    assert overlap([{"a", "b"}, {"b", "c"}, {"b"}]) == {"all": [1, 3], "pairs": [[1, 3], [1, 2], [1, 2]]}


def test_offline_benchmark_reads_every_stress_app_and_says_what_it_skipped(tmp_path: Path) -> None:
    from qa_plan import benchmark

    report = benchmark(way=tmp_path / "absent")
    assert report["wayline"]["status"] == "skipped" and "not found" in report["wayline"]["reason"]
    packet = report["surfaces"]["context_packet"]
    assert set(packet["tickets"]) == {"roles", "forms", "recovery", "conflict", "defect", "defect-edited"}
    for result in packet["tickets"].values():
        assert result["tokens"] == 0 and result["bytes"] <= 7500
        assert result["jaccard_n3"]["all"][0] == result["jaccard_n3"]["all"][1] > 0
    assert packet["tickets"]["roles"]["rubric_recall"]["page"] == [2, 2]
    inventory = report["surfaces"]["obligation_inventory"]
    assert set(inventory["tickets"]) == set(packet["tickets"])
    for kind in ("page", "rule", "boundary", "condition", "transition", "affected_view", "existing_test"):
        found, before = (s["totals"]["rubric_recall"][kind] for s in (inventory, packet))
        assert found[0] >= before[0] and found[1] == before[1], kind
    assert not inventory["totals"]["unsupported_expected"]
    ledger = report["surfaces"]["coverage_ledger"]
    kept = ledger["totals"]["rubric_recall"]
    assert kept == {k: v for k, v in inventory["totals"]["rubric_recall"].items() if k != "existing_test"}
    stale = ledger["tickets"]["defect-edited"]["stale_case"]
    assert stale["recall"][0] == stale["recall"][1] > 0 and not stale["wrongly_flagged"]


def test_a_new_surface_scores_against_the_same_rubric() -> None:
    from qa_plan import Surface, stress
    from qa_rubric import Observation, Unit

    def remember(subject: Subject) -> object:
        return (subject.root / "web/Checkout.tsx").read_text()

    def read(subject: Subject, saved: object) -> Observation:
        now = (subject.root / "web/Checkout.tsx").read_text()
        stale = [Unit("/checkout", "coupon max 30")] if "max(30)" in str(saved) and "max(50)" in now else []
        return Observation(pages=["/checkout"], stale=stale)

    results = stress({"ledger": Surface(read, remember)}, ["defect-edited"])
    edited = results["ledger"]["defect-edited"]
    assert edited["stale_case"]["recall"] == [1, 1]
    assert edited["rubric_recall"]["page"] == [1, 1]


def test_packet_statements_keep_the_page_they_belong_to() -> None:
    from qa_plan import observe
    from qa_rubric import Unit

    body = """## Ticket & Acceptance Criteria
<untrusted_evidence>
Seats start at 5.
</untrusted_evidence>

## Impacted Pages & Iframes (with sample URLs)
<untrusted_evidence>
/forms Forms → Table · component web:Forms.tsx:3
  Existing Tests (2) forms.spec.ts — saves a form; list.spec.ts — opens a list …
/help · component web:Help.tsx:1 · Existing Tests (0 indexed)
</untrusted_evidence>

## Component-to-Backend Chain (repo:path:line)
<untrusted_evidence>
component Table (web:Table.tsx:2) -> Row
function save (web:Help.tsx:9) -> checks !ready
</untrusted_evidence>

## Candidate Rules by Page (Constraints, Conditions & Edge-Case Seeds)
<untrusted_evidence>
/forms
  seats min 5 (web:Forms.tsx:4)
Other matched code
  Limit max 9 (api:Limit.cs:2)
Notice: 4 more rules: run trace
</untrusted_evidence>

## Rules and Prerequisites
<untrusted_evidence>
/help reads flag beta
Forms event button.onClick save if ready (web:Forms.tsx:8)
Gap: 1 ticket route unresolved. Run trace.
</untrusted_evidence>
"""
    seen = observe(body)
    assert list(seen.pages) == ["/forms", "/help"]
    assert [(u.page, u.text) for u in seen.units] == [
        ("/forms", "seats min 5"),
        ("", "Limit max 9"),
        ("/help", "/help reads flag beta"),
        ("/forms", "Forms event button.onClick save if ready"),
        ("/help", "checks !ready"),
    ]
    assert [u.text for u in seen.tests] == ["forms.spec.ts — saves a form", "list.spec.ts — opens a list"]
    assert Unit("/forms", "/forms Forms → Table · component") in [u._replace(source="") for u in seen.views]
    assert [u.text for u in seen.expected] == ["Seats start at 5."]


def test_requirements_earn_nothing_from_a_surface_that_plans_no_cases() -> None:
    from qa_rubric import KINDS, Observation, Unit, found_items, score

    items = {"1": {"kind": "requirement", "pages": [], "match": [["reload"]]}}
    ticket = {"pages": [], "items": ["1"]}
    seen = Observation(units=[Unit("", "reload keeps it")])
    result = score(ticket, items, seen)
    assert result["not_measured"] == ["requirement"] and "requirement" not in result["rubric_recall"]
    assert found_items(ticket, items, seen) == set()
    assert result["rubric_precision"]["obligation"] == [0, 1]
    planned = score(ticket, items, seen._replace(kinds=frozenset(KINDS)))
    assert planned["rubric_recall"]["requirement"] == [1, 1]


def report(digest: str = "a", **tickets: tuple[list[str], list[str]]) -> dict[str, Any]:
    from qa_rubric import Observation, Unit, score, totals

    scored = {}
    for name, (texts, pages) in tickets.items():
        seen = Observation(pages=pages, units=[Unit("/forms", text) for text in texts], size=100)
        scored[name] = score(TICKET, ITEMS, seen) | dict(
            seconds=0.5, bytes=100, tokens=0, cost_usd=0, browser_calls=0, not_measured=[]
        )
    surface = {"status": "scored", "totals": totals(scored.values()), "tickets": scored}
    return {
        "rubric_sha256": digest,
        "production_lines": 10,
        "wayline": {"status": "skipped", "reason": "absent"},
        "surfaces": {"context_packet": surface, "coverage_ledger": {"status": "not available"}},
    }


def test_comparison_shows_equal_totals_hiding_a_lost_rule() -> None:
    from qa_compare import compare

    before = report(one=(["seats min 5"], ["/forms"]))
    after = report(one=(["seats 251", "noise"], ["/forms"]), two=(["noise"], []))
    change = compare(before, after)["context_packet"]
    assert change["tickets_compared"] == ["one"] and change["tickets_not_compared"] == ["two"]
    assert change["recovered"] == {"one": ["seats.over"]}
    assert change["lost"] == {"one": ["seats.min"]}
    assert change["new_extra"] == {"one": ["/forms: noise"]}
    assert change["rubric_recall"]["boundary"] == [[0, 1], [1, 1]]
    assert change["constructs"] == {"ts-guard": [[0, 1], [1, 1]]}


def test_comparison_refuses_a_different_rubric_and_names_unmeasured_surfaces() -> None:
    from qa_compare import compare

    one = report(one=([], []))
    assert compare(one, one)["coverage_ledger"] == {"status": "not available in either report"}
    with pytest.raises(ValueError, match="different rubrics"):
        compare(one, report("b", one=([], [])))


def test_plan_command_saves_a_report_and_leaves_skipped_tickets_out(tmp_path: Path) -> None:
    out = tmp_path / "plan"
    absent = str(tmp_path / "absent")
    command = [sys.executable, "tests/qa.py", "plan", str(out), "--wayline", absent]
    result = subprocess.run(command, capture_output=True, text=True, timeout=60)  # noqa: S603 - fixed offline benchmark
    assert result.returncode == 0, result.stderr
    saved = json.loads((out / "plan.json").read_text())
    hits, total = saved["surfaces"]["context_packet"]["totals"]["rubric_recall"]["page"]
    assert f"rubric_recall page [{hits}, {total}]" in result.stdout
    assert "WAYLINE SKIPPED" in result.stdout and "coverage_ledger" in result.stdout
    assert "stale_case defect-edited not available" in result.stdout
    assert "%" not in result.stdout.partition("Compared with")[0]
    changes = json.loads((out / "changes.json").read_text())["context_packet"]
    assert len(changes["tickets_compared"]) == 6 and "FLEET-101" in changes["tickets_not_compared"]


def test_committed_baseline_uses_the_committed_rubric() -> None:
    from qa_compare import BASELINE
    from qa_rubric import load

    baseline = json.loads(BASELINE.read_text())
    rubric, digest = load()
    assert baseline["rubric_sha256"] == digest
    wanted = {name for app in rubric["apps"].values() for name in app["tickets"]}
    assert set(baseline["surfaces"]["context_packet"]["tickets"]) == wanted and len(wanted) == 15


def test_frozen_answers_quote_their_ticket_or_source() -> None:
    from qa_apps import APPS
    from qa_plan import drift
    from qa_rubric import load

    apps = load()[0]["apps"]
    assert {name: drift(name, apps[name]) for name in APPS} == {name: [] for name in APPS}
    changed = {"items": {"gone": {"file": "web/Billing.tsx", "quote": "no such rule"}}}
    assert drift("roles", changed) == ["gone"]
