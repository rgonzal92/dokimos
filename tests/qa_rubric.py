"""Score planning output against a frozen reference rubric. All fractions are [hits, total].

A total counts rubric entries, so it never describes how much of an application is covered.
"""

import json
import re
from collections.abc import Iterable, Sequence
from hashlib import sha256
from pathlib import Path
from typing import Any, NamedTuple

RUBRIC = Path(__file__).with_name("qa_rubric.json")
# Requirements come straight from ticket text, so only a surface that plans cases can earn them.
KINDS = (
    "page",
    "rule",
    "condition",
    "boundary",
    "enum",
    "transition",
    "existing_test",
    "affected_view",
    "requirement",
)
NOT_OBLIGATIONS = {"page", "existing_test", "affected_view"}
Fraction = list[int]


class Unit(NamedTuple):
    """One statement a surface makes. An empty page means the surface named none."""

    page: str
    text: str
    source: str = ""


class Observation(NamedTuple):
    """What one planning surface states, in a form shared by every surface."""

    pages: Sequence[str] = ()
    units: Sequence[Unit] = ()
    tests: Sequence[Unit] = ()
    views: Sequence[Unit] = ()
    # Text presented as a confirmed expectation. Everything else is a suggestion.
    expected: Sequence[Unit] = ()
    # Statements flagged as stale after a code edit. None when the surface tracks no saved cases.
    stale: Sequence[Unit] | None = None
    size: int = 0
    kinds: frozenset[str] = frozenset(KINDS) - {"requirement"}


def _normal(text: str) -> str:
    return " ".join(text.replace("'", '"').split()).casefold()


def _has(text: str, term: str) -> bool:
    """Match whole words and numbers, so a limit of 5 never matches 50 or 1.5."""
    term = _normal(term)
    before = r"(?<!\w)(?<!\d\.)" if term[0].isalnum() else ""
    after = r"(?!\w|\.\d)" if term[-1].isalnum() else ""
    return re.search(before + re.escape(term) + after, text) is not None


def states(item: dict[str, Any], unit: Unit) -> bool:
    """Whether the unit holds every term of one accepted wording, on an accepted page."""
    if unit.page and item["pages"] and unit.page not in item["pages"]:
        return False
    text = _normal(unit.text)
    return any(all(_has(text, term) for term in wording) for wording in item["match"])


def _label(unit: Unit) -> str:
    return f"{unit.page}: {unit.text}" if unit.page else unit.text


def _statements(seen: Observation, kind: str) -> Sequence[Unit]:
    return {"existing_test": seen.tests, "affected_view": seen.views}.get(kind, seen.units)


def _measured(ticket: dict[str, Any], items: dict[str, Any], seen: Observation) -> list[str]:
    return [name for name in ticket["items"] if items[name]["kind"] in seen.kinds]


def found_items(ticket: dict[str, Any], items: dict[str, Any], seen: Observation) -> set[str]:
    """Rubric entries this surface states: its pages by route, everything else by item ID."""
    return (set(ticket["pages"]) & set(seen.pages)) | {
        name
        for name in _measured(ticket, items, seen)
        if any(states(items[name], unit) for unit in _statements(seen, items[name]["kind"]))
    }


def _precision(
    ticket: dict[str, Any], items: dict[str, Any], seen: Observation
) -> tuple[dict[str, Fraction], list[str]]:
    wanted = [items[name] for name in _measured(ticket, items, seen)]
    groups = {
        "obligation": (seen.units, [i for i in wanted if i["kind"] not in NOT_OBLIGATIONS]),
        "existing_test": (seen.tests, [i for i in wanted if i["kind"] == "existing_test"]),
    }
    pages = set(seen.pages)
    result = {"page": [len(pages & set(ticket["pages"])), len(pages)]}
    extra = sorted(pages - set(ticket["pages"]))
    for name, (units, accepted) in groups.items():
        distinct = {_label(unit): unit for unit in units}
        wrong = [label for label, unit in distinct.items() if not any(states(i, unit) for i in accepted)]
        if distinct:
            result[name] = [len(distinct) - len(wrong), len(distinct)]
        extra += wrong
    return result, sorted(extra)


def _duplicates(seen: Observation) -> int:
    repeats = len(seen.pages) - len(set(seen.pages))
    return repeats + sum(len(units) - len(set(units)) for units in (seen.units, seen.tests))


def _expectations(ticket: dict[str, Any], seen: Observation) -> dict[str, Any]:
    """A code value that contradicts the ticket may be suggested, never presented as the expected result."""
    conflicts = ticket.get("conflicts", {})
    wrong = sorted(n for n, item in conflicts.items() if any(states(item, u) for u in seen.expected))
    raised = {n for n, item in conflicts.items() if any(states(item, u) for u in seen.units)}
    return {
        "unsupported_expected": wrong,
        "conflicts_raised_as_unconfirmed": [len(raised - set(wrong)), len(conflicts)],
    }


def _staleness(ticket: dict[str, Any], items: dict[str, Any], seen: Observation) -> dict[str, Any]:
    edit = ticket.get("edit")
    if not edit:
        return {}
    outdated = edit["outdated"]
    shown = sorted(n for n, item in outdated.items() if any(states(item, u) for u in seen.units))
    result: dict[str, Any] = {"outdated_rules_shown": shown}
    if seen.stale is None:
        return result | {"stale_case": "not available"}
    flagged = {n for n, item in outdated.items() if any(states(item, u) for u in seen.stale)}
    wrong = sorted(n for n in edit["unchanged"] if any(states(items[n], u) for u in seen.stale))
    return result | {
        "stale_case": {
            "recall": [len(flagged), len(outdated)],
            "missing": sorted(set(outdated) - flagged),
            "wrongly_flagged": wrong,
        }
    }


def score(ticket: dict[str, Any], items: dict[str, Any], seen: Observation) -> dict[str, Any]:
    """Compare one surface with one ticket's frozen entries."""
    found = found_items(ticket, items, seen)
    recall = {"page": [len(found & set(ticket["pages"])), len(ticket["pages"])]}
    constructs: dict[str, Fraction] = {}
    missing = [page for page in ticket["pages"] if page not in found]
    for name in _measured(ticket, items, seen):
        item = items[name]
        totals = [recall.setdefault(item["kind"], [0, 0])]
        if tag := item.get("construct"):
            totals.append(constructs.setdefault(tag, [0, 0]))
        for total in totals:
            total[0] += name in found
            total[1] += 1
        if name not in found:
            missing.append(name)
    precision, extra = _precision(ticket, items, seen)
    return {
        "rubric_recall": recall,
        "rubric_precision": precision,
        "constructs": constructs,
        "missing_items": missing,
        "missing_critical": [n for n in missing if items.get(n, {}).get("critical")],
        "extra_items": extra,
        "duplicates": _duplicates(seen),
        "not_measured": sorted({items[name]["kind"] for name in ticket["items"]} - seen.kinds),
        **_expectations(ticket, seen),
        **_staleness(ticket, items, seen),
    }


def overlap(runs: Sequence[Iterable[str]]) -> dict[str, Any]:
    """Jaccard overlap: entries found by every run over entries found by any, then for each pair."""
    sets = [set(run) for run in runs]
    pairs = [[len(a & b), len(a | b)] for i, a in enumerate(sets) for b in sets[i + 1 :]]
    return {"all": [len(set.intersection(*sets)), len(set.union(*sets))], "pairs": pairs}


def totals(results: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Add up the exact counts of several tickets."""
    sums: dict[str, Any] = {name: {} for name in ("rubric_recall", "rubric_precision", "constructs")}
    counts = dict.fromkeys(("missing_critical", "unsupported_expected", "missing_items", "extra_items"), 0)
    amounts = dict.fromkeys(("duplicates", "bytes", "tokens", "cost_usd", "browser_calls"), 0)
    tickets, seconds = 0, 0.0
    for result in results:
        tickets += 1
        seconds += result["seconds"]
        for name, groups in sums.items():
            for group, (hits, total) in result[name].items():
                old = groups.get(group, [0, 0])
                groups[group] = [old[0] + hits, old[1] + total]
        for name in counts:
            counts[name] += len(result[name])
        for name in amounts:
            amounts[name] += result[name]
    return {"tickets": tickets, **sums, **counts, **amounts, "seconds": round(seconds, 4)}


def load(path: Path = RUBRIC) -> tuple[dict[str, Any], str]:
    raw = path.read_bytes()
    return json.loads(raw), sha256(raw).hexdigest()


def unquoted(items: dict[str, Any], sources: dict[str, str]) -> list[str]:
    """Rubric entries whose quoted evidence no longer appears in the ticket or application source."""
    return [n for n, i in items.items() if i["quote"] not in sources.get(i["file"], "")]
