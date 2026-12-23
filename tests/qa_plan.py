"""Tier 1. Score planning output offline, with no model, browser or network.

uv run --no-sync python tests/qa.py plan NEW_FOLDER
"""

import json
import re
import sqlite3
import subprocess
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, NamedTuple

import msgspec

import qa_rubric
from check_release import code_lines
from dokimos.codemap.sync import sync_repos
from dokimos.core.config import WorkspaceConfig, load_config
from dokimos.core.obligations import render_inventory
from dokimos.core.plan import (
    CoverageLedger,
    LedgerObligation,
    PlanUpdate,
    apply_save,
    check_stale,
    seed_ledger,
)
from dokimos.store import db
from dokimos.surface import build_info
from dokimos.surface.context_packet import PacketRequest, obligations, packet
from qa_apps import APPS, workspace, write
from qa_rubric import Observation, Unit

ROOT = Path(__file__).resolve().parents[1]
WAY = ROOT.parent / "dokimos-test-app"
RUNS = 3
NOTE = (
    "Every fraction is [hits, total] against the frozen reference rubric in tests/qa_rubric.json. "
    "None of them measures how much of an application is covered."
)
SITE = re.compile(r"\(?\b[\w-]+:[\w./-]+\.\w+:\d+\)?")


class Subject(NamedTuple):
    """One ticket with its own freshly mapped application."""

    conn: sqlite3.Connection
    config: WorkspaceConfig
    request: PacketRequest
    root: Path


class Surface(NamedTuple):
    """How to read one planning output.

    `remember` runs before the ticket's code edit, and `read` gets what it returned.
    """

    read: Callable[[Subject, object], Observation]
    remember: Callable[[Subject], object] = lambda _: None


def section(body: str, title: str) -> list[str]:
    text = ("\n" + body).partition(f"\n## {title}")[2].partition("\n")[2]
    lines = text.partition("</untrusted_evidence>")[0].splitlines()
    return [line for line in lines if line.strip() and "<untrusted_evidence>" not in line]


def _unit(page: str, line: str) -> Unit:
    return Unit(page, " ".join(SITE.sub("", line).split()), " ".join(SITE.findall(line)))


def _file(line: str) -> str:
    match = SITE.search(line)
    return match[0].strip("()").rpartition(":")[0] if match else ""


def _tests(line: str) -> list[Unit]:
    listed = line.partition("Existing Tests (")[2].partition(")")[2].removesuffix("…")
    return [Unit("", entry.strip()) for entry in listed.split("; ") if " — " in entry]


def _chain(line: str, page: str) -> Iterator[Unit]:
    """The conditions a chain line lists, and the requests it links. Its other links state no rule."""
    owner, _, targets = line.partition(" -> ")
    if re.search(r"\b(?:checks|if)\b", targets):
        yield _unit(page, targets)
    if " /" in " " + targets and not owner.startswith(("api ", "route ")):
        yield _unit(page, f"{owner} requests {targets}")


def _rules(body: str, owners: dict[str, str]) -> list[Unit]:
    """Candidate Rules, prerequisites and the conditions inside the component chain."""
    units, page = [], ""
    for line in section(body, "Candidate Rules"):
        if line.startswith("  "):
            units.append(_unit(page, line))
        else:
            page = line.strip() if line.startswith("/") else ""
    for line in section(body, "Rules and Prerequisites"):
        if not line.startswith(("Notice:", "Gap:")) and line != "None":
            match = re.match(r"(/\S*) ", line)
            units.append(_unit(match[1] if match else owners.get(_file(line), ""), line))
    for line in section(body, "Component-to-Backend"):
        units += _chain(line, owners.get(_file(line), ""))
    return units


def observe(body: str) -> Observation:
    """Read a Context Packet's own sections. A rule from a Page's own component belongs to that Page."""
    views, tests = [], []
    owners: dict[str, str] = {}
    for line in section(body, "Impacted Pages"):
        if match := re.match(r"(/\S*)", line):
            views.append(_unit(match[1], line.partition("Existing Tests (")[0].rstrip(" ·")))
            owners[_file(line)] = match[1] if _file(line) not in owners else ""
        tests += _tests(line)
    units = _rules(body, owners)
    ticket = [Unit("", line) for line in section(body, "Ticket & Acceptance Criteria")]
    approved = [unit for unit in units if unit.text.startswith("Requirement")]
    pages = [view.page for view in views]
    return Observation(pages, units, tests, views, [*ticket, *approved], size=len(body.encode()))


def read_packet(subject: Subject, _: object) -> Observation:
    return observe(packet(subject.conn, subject.config, subject.request))


def _known(page: dict[str, Any]) -> Iterator[Unit]:
    """What the inventory says about one Page's Obligations, once for each Page that reaches them."""
    for item in page["obligations"]:
        for route in (page["route"], *item.get("also", ())):
            yield Unit(route, item["text"], item.get("source", ""))
            for seed in item.get("seeds", ()):
                field = item["text"].partition(" ")[0]
                yield Unit(route, f"{field} {seed['case']} {seed['value']}", item.get("source", ""))


def observe_inventory(text: str) -> Observation:
    """Read an Obligation Inventory from its fenced JSON, never from its text layout."""
    found = json.loads(text.removeprefix("<untrusted_evidence>").removesuffix("</untrusted_evidence>"))
    units: list[Unit] = []
    tests, views = [], []
    for page in found["pages"]:
        units += _known({"obligations": ()} | page)
        tests += [Unit(page["route"], f"{t['file']} — {t['title']}") for t in page.get("tests", ())]
        shown = [page["route"], page.get("reason", ""), page.get("component", ""), *page.get("views", ())]
        views.append(Unit(page["route"], " · ".join(filter(None, shown))))
    units += _known({"route": "", "obligations": found["general"]})
    approved = [unit for unit in units if unit.text.startswith("Requirement")]
    return Observation([v.page for v in views], units, tests, views, approved, size=len(text.encode()))


def read_obligations(subject: Subject, _: object) -> Observation:
    return observe_inventory(render_inventory(obligations(subject.conn, subject.config, subject.request)))


def _row_text(row: LedgerObligation) -> str:
    """What the row itself states. A suggested value repeats its rule, which has its own row."""
    rule, _, value = row.text.partition(" → try ")
    return f"{rule.partition(' ')[0]} {value.partition(' (')[0]}" if row.parent else row.text


def _seeded(subject: Subject) -> CoverageLedger:
    found = obligations(subject.conn, subject.config, subject.request)
    target = subject.request.target or ""
    return seed_ledger(found, plan_id="qa", ticket=target, target=target, dokimos_build="qa")


def remember_ledger(subject: Subject) -> CoverageLedger:
    """Save one Test Case for each Obligation, before the ticket's code edit."""
    ledger = _seeded(subject)
    cases = [
        {
            "id": f"C{i}",
            "obligation_ids": [row.id],
            "status": "PLANNED",
            "intent": "CHECK BEHAVIOR",
            "priority": "P1",
            "source": "qa",
            "pages": [row.page or "/"],
            "steps": f"Check {i}",
            "expected": "holds",
        }
        for i, row in enumerate(ledger.obligations)
    ]
    return apply_save(ledger, msgspec.convert({"cases": cases}, PlanUpdate))[0]


def read_ledger(subject: Subject, saved: object) -> Observation:
    """Read the rows a fresh plan holds, and the rows behind each Stale Case of the saved one."""
    assert isinstance(saved, CoverageLedger)
    ledger = _seeded(subject)
    report = check_stale(saved, obligations(subject.conn, subject.config, subject.request))
    rows = {row.id: row for row in saved.obligations}
    units = [Unit(p, _row_text(row), row.source) for row in ledger.obligations for p in (row.page, *row.also)]
    flagged = {key for keys in report.stale.values() for key in keys}
    views = []
    for page in ledger.pages:
        shown = [page.route, page.reason, page.component, *page.views]
        views.append(Unit(page.route, " · ".join(filter(None, shown))))
    return Observation(
        [page.route for page in ledger.pages],
        units,
        views=views,
        stale=[Unit(rows[key].page, _row_text(rows[key])) for key in sorted(flagged)],
        size=len(msgspec.json.encode(ledger)),
        kinds=Observation().kinds - {"existing_test"},
    )


SURFACES = {
    "context_packet": Surface(read_packet),
    "obligation_inventory": Surface(read_obligations),
    "coverage_ledger": Surface(read_ledger, remember_ledger),
}


def _measure(surface: Surface, subject: Subject, saved: object, ticket: dict[str, Any], items: Any) -> Any:
    runs, seconds = [], []
    for _ in range(RUNS):
        start = time.perf_counter()
        runs.append(surface.read(subject, saved))
        seconds.append(time.perf_counter() - start)
    return qa_rubric.score(ticket, items, runs[0]) | {
        "jaccard_n3": qa_rubric.overlap([qa_rubric.found_items(ticket, items, seen) for seen in runs]),
        "bytes": runs[0].size,
        "seconds": round(sorted(seconds)[RUNS // 2], 4),
        "tokens": 0,
        "cost_usd": 0,
        "browser_calls": 0,
    }


def stress(
    surfaces: dict[str, Surface], names: Iterable[str] = tuple(APPS), rubric: dict[str, Any] | None = None
) -> dict[str, dict[str, Any]]:
    """Score each surface on fresh copies of the compact fictional applications."""
    rubric = rubric or qa_rubric.load()[0]
    results: dict[str, dict[str, Any]] = {name: {} for name in surfaces}
    for name in names:
        app, entries = APPS[name], rubric["apps"][name]
        with TemporaryDirectory() as temp:
            root = Path(temp)
            config = workspace(root, app)
            with closing(db.connect(root / ".dokimos/state.db")) as conn:
                sync_repos(conn, config.repos)
                ticket = root / "ticket.md"
                ticket.write_text(app.ticket)
                subject = Subject(conn, config, PacketRequest(name, paste=f"@{ticket}"), root)
                saved = {key: surface.remember(subject) for key, surface in surfaces.items()}
                write(root, app.edit or {})
                sync_repos(conn, config.repos)
                for key, surface in surfaces.items():
                    results[key][name] = _measure(
                        surface, subject, saved[key], entries["tickets"][name], entries["items"]
                    )
    return results


def _way_config(root: Path, way: Path) -> WorkspaceConfig:
    private = root / ".dokimos"
    private.mkdir(mode=0o700)
    config = private / "config.toml"
    config.write_text(
        f'[app]\nbase_url="http://127.0.0.1:5173"\n[[repos]]\nid="web"\nroot="{way}"\nrole="frontend"\n'
    )
    config.chmod(0o600)
    return load_config(config)


def wayline(surfaces: dict[str, Surface], way: Path, rubric: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Score each surface on the nine practice tickets. Reads Wayline, writes only a temporary Workspace."""
    entries = rubric["apps"]["wayline"]
    results: dict[str, dict[str, Any]] = {name: {} for name in surfaces}
    with TemporaryDirectory() as temp:
        root = Path(temp)
        config = _way_config(root, way)
        with closing(db.connect(root / ".dokimos/state.db")) as conn:
            sync_repos(conn, config.repos)
            for name, ticket in entries["tickets"].items():
                request = PacketRequest(name, paste=f"@{way}/scenarios/{name}.md")
                subject = Subject(conn, config, request, root)
                for key, surface in surfaces.items():
                    saved = surface.remember(subject)
                    results[key][name] = _measure(surface, subject, saved, ticket, entries["items"])
    return results


def drift(app: str, entries: dict[str, Any], way: Path = WAY) -> list[str]:
    """Rubric entries whose quoted evidence is gone, so the frozen answer no longer describes the app."""
    names = {item["file"] for item in entries["items"].values()}
    if app == "wayline":
        sources = {name: (way / name).read_text() for name in names if (way / name).is_file()}
    else:
        sources = {**APPS[app].files, **(APPS[app].edit or {}), "ticket": APPS[app].ticket}
    return qa_rubric.unquoted(entries["items"], sources)


def _git(root: Path, *args: str) -> str:
    return subprocess.check_output(["/usr/bin/git", *args], cwd=root, text=True, timeout=30).strip()  # noqa: S603 - fixed read-only Git commands


def _way_status(way: Path, rubric: dict[str, Any]) -> dict[str, Any]:
    if not (way / "scenarios").is_dir():
        reason = f"Practice app not found at {way}. Its nine tickets were not scored."
        return {"status": "skipped", "reason": reason}
    entries = rubric["apps"]["wayline"]
    return {
        "status": "scored",
        "revision": _git(way, "rev-parse", "HEAD"),
        "rubric_revision": entries["revision"],
        "local_changes": bool(_git(way, "status", "--porcelain")),
        "rubric_entries_no_longer_in_source": drift("wayline", entries, way),
    }


def _revision() -> str:
    """The last commit that changed production code, so test and doc commits leave a report comparable."""
    changed = _git(ROOT, "status", "--porcelain", "lib", "hooks")
    commit = _git(ROOT, "log", "-1", "--format=%H", "--", "lib", "hooks")
    return commit + (" with local changes" if changed else "")


def production_lines() -> int:
    return sum(code_lines(p.read_text()) for d in ("lib", "hooks") for p in (ROOT / d).rglob("*.py"))


def benchmark(surfaces: dict[str, Surface] | None = None, way: Path = WAY) -> dict[str, Any]:
    surfaces = surfaces or SURFACES
    rubric, digest = qa_rubric.load()
    status = _way_status(way, rubric)
    results = stress(surfaces, rubric=rubric)
    if status["status"] == "scored":
        for name, tickets in wayline(surfaces, way, rubric).items():
            results[name] = tickets | results[name]
    report: dict[str, Any] = {
        name: {"status": "scored", "totals": qa_rubric.totals(tickets.values()), "tickets": tickets}
        for name, tickets in results.items()
    }
    return {
        "note": NOTE,
        "rubric_sha256": digest,
        "production_revision": _revision(),
        "build": build_info(),
        "production_lines": production_lines(),
        "wayline": status,
        "surfaces": report,
    }
