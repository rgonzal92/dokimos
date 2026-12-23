"""Tier 2. Score the Test Plans that live generation sessions saved. Scoring itself is free and offline.

A requirement counts as covered when one planned case holds every term of an accepted wording.
Repeat runs compare the Obligations that each saved Coverage Ledger marks covered.
Read the listed cases before trusting a miss: a plan can use words the frozen rubric does not know.
"""

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any, NamedTuple

import msgspec

import qa_rubric
from dokimos.core.files import read_regular
from dokimos.core.plan import CoverageLedger
from qa_plan import NOTE, production_lines
from qa_rubric import Observation, Unit
from qa_site import job_attempts, job_ticket, verify_job

# A ledger marks code-derived entries covered by ID, and the frozen rubric knows only their wording.
MEASURED = frozenset({"page", "requirement"})
ROUTE = re.compile(r"(?<![\w.:/-])/[a-z][\w-]*(?:/[\w:-]+)*(?![\w./])")
RECORD = re.compile(r"(?<=/)(?:\d+|:\w+)(?=/|$)")
# Only these can turn a suggestion into an expected result. A ticket alone cannot (ADR-0015).
AUTHORITY = re.compile(r"\buser\b|\brequirement \[|\btrusted jira\b", re.I)
REFERENCE = re.compile(r"\b[A-Z]{1,2}\d+\b")


class Plan(NamedTuple):
    seen: Observation
    statuses: dict[str, int]
    unsupported: list[str]


def _cells(line: str) -> list[str]:
    return [cell.strip().replace("\\|", "|") for cell in re.split(r"(?<!\\)\|", line.strip())[1:-1]]


def _tables(text: str) -> list[dict[str, str]]:
    """Every Markdown table row, keyed by its lowercase column titles."""
    rows, titles = [], list[str]()
    for line in text.splitlines():
        if not line.lstrip().startswith("|"):
            titles = []
        elif not titles:
            titles = [title.lower() for title in _cells(line)]
        elif not re.fullmatch(r"[\s|:-]+", line):
            rows.append(dict(zip(titles, _cells(line), strict=False)))
    return rows


def _pages(text: str, names: dict[str, str]) -> set[str]:
    found = {RECORD.sub(":id", route) for route in ROUTE.findall(text)}
    for route, name in sorted(names.items(), key=lambda pair: -len(pair[1])):
        text, count = re.subn(rf"\b{re.escape(name)}\b", " ", text)
        if count:
            found.add(route)
    return found


def _supported(source: str, text: str, cases: set[str]) -> bool:
    """Whether the cited source, or a line that defines it, names an authority for the expected result."""
    names = set(REFERENCE.findall(source)) - cases
    cited = [line for line in text.splitlines() for name in names if re.match(rf"\W*{name}\b", line)]
    return any(AUTHORITY.search(line) for line in [source, *cited])


def observe_plan(text: str, names: dict[str, str]) -> Plan:
    rows = _tables(text)
    cases = [row for row in rows if {"id", "expected", "status"} <= row.keys()]
    statuses = Counter(re.split(r"\W", row["status"], maxsplit=1)[0].upper() for row in cases)
    live = [row for row in cases if not row["status"].upper().startswith("BLOCKED")]
    units = [
        Unit("", " ".join(row.get(k, "") for k in ("prerequisites", "steps & data", "expected")), row["id"])
        for row in live
    ]
    pages = _pages("\n".join(unit.text for unit in units), names)
    planned = [row for row in live if row["status"].upper().startswith("PLANNED")]
    ids = {row["id"] for row in cases}
    unsupported = [row["id"] for row in planned if not _supported(row.get("source", ""), text, ids)]
    seen = Observation(sorted(pages), units, size=len(text.encode()), kinds=MEASURED)
    return Plan(seen, dict(statuses), unsupported)


def _usage(folder: Path, job: dict[str, Any]) -> dict[str, Any]:
    if not (folder / "usage.json").exists():
        return {}
    record = dict(json.loads(read_regular(folder / "usage.json", limit=1024 * 1024, private=False)))
    inputs = (("task", "command"), ("revision", "revision"), ("instructions", "instructions"))
    if any(record.get(k) != job[j] for k, j in inputs):
        raise ValueError("session inputs differ from frozen job")
    return record


def _read(folder: Path, usage: dict[str, Any], names: dict[str, str]) -> tuple[str, Plan]:
    empty = Plan(Observation(kinds=MEASURED), {}, [])
    if usage.get("complete") is not True:
        return "session missing or incomplete", empty
    plans = sorted((folder / "plans").glob("*.md"))
    if len(plans) != 1:
        return f"expected one saved plan, found {len(plans)}", empty
    text = read_regular(plans[0], limit=1024 * 1024, private=False).decode()
    return "complete", observe_plan(text, names)


def _covered(folder: Path) -> set[str] | None:
    """The Obligations this run's one saved ledger marks covered, or None without a readable ledger."""
    files = sorted((folder / "plans").glob("*.plan.json"))
    if len(files) != 1:
        return None
    raw = read_regular(files[0], limit=8 * 1024 * 1024, private=False)
    try:
        ledger = msgspec.json.decode(raw, type=CoverageLedger)
    except msgspec.DecodeError:
        return None
    return {row.id for row in ledger.obligations if row.disposition == "covered"}


def _run(folder: Path, job: dict[str, Any], app: dict[str, Any]) -> dict[str, Any]:
    ticket, items = app["tickets"][job_ticket(job["command"])], app["items"]
    usage = _usage(folder, job)
    status, plan = _read(folder, usage, app["page_names"])
    result = qa_rubric.score(ticket, items, plan.seen)
    wanted = [items[name] for name in ticket["items"] if items[name]["kind"] == "requirement"]
    units = plan.seen.units
    tokens = usage.get("usage")
    return {
        "status": status,
        **{k: result[k] for k in ("rubric_recall", "rubric_precision", "missing_items", "missing_critical")},
        "not_measured": result["not_measured"],
        "extra_pages": sorted(set(plan.seen.pages) - set(ticket["pages"])),
        "cases": plan.statuses,
        "irrelevant_cases": [u.source for u in units if not any(qa_rubric.states(i, u) for i in wanted)],
        "duplicates": len(units) - len({" ".join(u.text.casefold().split()) for u in units}),
        "unsupported_expected": plan.unsupported,
        "plan_bytes": plan.seen.size,
        "seconds": usage.get("seconds"),
        "tokens": sum(v for k, v in tokens.items() if k.endswith("_tokens")) if tokens else None,
        "cost_usd": usage.get("cost"),
        "browser_calls": usage.get("browser_calls"),
    }


def _repeats(out: Path, runs: list[dict[str, Any]]) -> object:
    """How far the runs cover the same Obligations, once every run finished and kept its ledger."""
    count, finished = len(runs), sum(run["status"] == "complete" for run in runs)
    if finished < count:
        return f"not available. {finished} of {count} runs finished with one plan."
    kept = [_covered(out / f"0-{attempt}") for attempt in range(1, count + 1)]
    known = [covered for covered in kept if covered is not None]
    if len(known) < count:
        return f"not available. {len(known)} of {count} runs kept a readable .plan.json file."
    return qa_rubric.overlap(known)


def score_plans(out: Path, rubric: dict[str, Any] | None = None) -> dict[str, Any]:
    """Score every requested run. A missing one keeps its place in each total."""
    job = verify_job(out)
    app = (rubric or qa_rubric.load()[0])["apps"]["wayline"]
    count = job_attempts(job["command"])
    runs = [_run(out / f"0-{attempt}", job, app) for attempt in range(1, count + 1)]
    report = {
        "note": NOTE,
        "command": job["command"],
        "revision": job["revision"],
        "build": job["build"],
        "jaccard_n3": _repeats(out, runs),
        "runs": runs,
        "production_lines": production_lines(),
    }
    for name in ("tokens", "cost_usd", "seconds", "browser_calls"):
        known = [run[name] for run in runs if run[name] is not None]
        report["known_" + name] = sum(known)
        report[name] = sum(known) if len(known) == count else None
    (out / "planning.json").write_text(json.dumps(report, indent=1) + "\n")
    return report
