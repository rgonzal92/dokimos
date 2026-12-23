"""Print a Tier 1 report and compare it with an earlier one, ticket by ticket."""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import qa_rubric

BASELINE = Path(__file__).with_name("qa_baseline.json")
FRACTIONS = ("rubric_recall", "rubric_precision", "constructs")
COUNTS = (
    "missing_critical",
    "missing_items",
    "extra_items",
    "unsupported_expected",
    "duplicates",
    "bytes",
    "seconds",
)


def _changes(before: dict[str, Any], after: dict[str, Any], field: str) -> dict[str, list[str]]:
    """Entries of `field` that only the later report has, by ticket."""
    new = {name: sorted(set(after[name][field]) - set(before[name][field])) for name in before}
    return {name: entries for name, entries in new.items() if entries}


def _surface(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    old, new = before.get("tickets"), after.get("tickets")
    if new is None:
        return {"status": "not available in either report" if old is None else "missing from the new report"}
    if old is None:
        return {"status": "first measured in the new report", "totals": after["totals"]}
    shared = [name for name in new if name in old]
    old, skipped = {name: old[name] for name in shared}, sorted(old.keys() ^ new.keys())
    new = {name: new[name] for name in shared}
    sums = qa_rubric.totals(old.values()), qa_rubric.totals(new.values())
    result: dict[str, Any] = {"status": "compared", "tickets_compared": shared}
    result["tickets_not_compared"] = skipped
    for field in FRACTIONS:
        groups = dict.fromkeys([*sums[0][field], *sums[1][field]])
        result[field] = {group: [total[field].get(group, [0, 0]) for total in sums] for group in groups}
    result |= {field: [total[field] for total in sums] for field in COUNTS}
    return result | {
        "recovered": _changes(new, old, "missing_items"),
        "lost": _changes(old, new, "missing_items"),
        "new_extra": _changes(old, new, "extra_items"),
        "removed_extra": _changes(new, old, "extra_items"),
    }


def compare(before: dict[str, Any], after: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Compare only tickets scored in both reports, so a skipped app never looks like a loss."""
    if before["rubric_sha256"] != after["rubric_sha256"]:
        raise ValueError("These reports use different rubrics. Score both revisions with the same rubric.")
    names = dict.fromkeys([*before["surfaces"], *after["surfaces"]])
    return {
        name: _surface(before["surfaces"].get(name, {}), after["surfaces"].get(name, {})) for name in names
    }


def _way_note(report: dict[str, Any]) -> list[str]:
    way = report["wayline"]
    if way["status"] == "skipped":
        return [f"WAYLINE SKIPPED. {way['reason']}"]
    lines = [f"Wayline {way['revision']}" + (" with local changes" if way["local_changes"] else "")]
    if gone := way["rubric_entries_no_longer_in_source"]:
        lines.append(f"Wayline changed since the rubric was written. No longer in source: {', '.join(gone)}")
    return lines


def _special(tickets: dict[str, dict[str, Any]]) -> Iterator[str]:
    """Checks that only the conflicting ticket and the edited application can answer."""
    for name, ticket in tickets.items():
        if ticket["conflicts_raised_as_unconfirmed"][1]:
            yield f"  conflicts_raised_as_unconfirmed {name} {ticket['conflicts_raised_as_unconfirmed']}"
        for field in ("stale_case", "outdated_rules_shown"):
            if field in ticket:
                yield f"  {field} {name} {ticket[field]}"


def summary(report: dict[str, Any]) -> Iterator[str]:
    yield report["note"]
    yield from _way_note(report)
    yield f"Dokimos {report['production_revision']}, production_lines {report['production_lines']}"
    for name, surface in report["surfaces"].items():
        yield ""
        if surface["status"] != "scored":
            yield f"{name}: {surface['status']}. {surface['reason']}"
            continue
        totals = surface["totals"]
        yield f"{name}: {totals['tickets']} tickets"
        for field in FRACTIONS:
            yield from (f"  {field} {group} {value}" for group, value in totals[field].items())
        for field in (*COUNTS, "tokens", "cost_usd", "browser_calls"):
            yield f"  {field} {totals[field]}"
        yield from _special(surface["tickets"])
        runs = [ticket["jaccard_n3"]["all"] for ticket in surface["tickets"].values()]
        yield f"  jaccard_n3 {[sum(run[0] for run in runs), sum(run[1] for run in runs)]}"


def _entries(title: str, tickets: dict[str, list[str]]) -> Iterator[str]:
    for ticket, items in tickets.items():
        yield from (f"  {title} {ticket} {item}" for item in items)


def differences(changes: dict[str, dict[str, Any]]) -> Iterator[str]:
    for name, change in changes.items():
        yield f"{name}: {change['status']}"
        if change["status"] != "compared":
            continue
        if skipped := change["tickets_not_compared"]:
            yield f"  scored in only one report, left out: {', '.join(skipped)}"
        for field in FRACTIONS:
            for group, (old, new) in change[field].items():
                if old != new:
                    yield f"  {field} {group} {old} -> {new}"
        for field in COUNTS:
            old, new = change[field]
            if old != new:
                yield f"  {field} {old} -> {new}"
        for title in ("recovered", "lost", "new_extra", "removed_extra"):
            yield from _entries(title, change[title])


def show(report: dict[str, Any], baseline: Path) -> dict[str, dict[str, Any]]:
    print(*summary(report), sep="\n")
    before = json.loads(baseline.read_text())
    changes = compare(before, report)
    print(f"\nCompared with {baseline} (Dokimos {before['production_revision']})")
    old, new = before["wayline"].get("revision"), report["wayline"].get("revision")
    if old and new and old != new:
        print(f"Wayline differs, so its changes may not come from Dokimos: {old} -> {new}")
    print(*differences(changes), sep="\n")
    return changes
