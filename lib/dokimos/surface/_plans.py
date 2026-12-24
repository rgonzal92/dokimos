"""Commands that seed, save, confirm, check and start saved Test Plans."""

from __future__ import annotations

import argparse
import re
import secrets
import sys
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import closing, nullcontext
from pathlib import Path
from typing import TYPE_CHECKING

from dokimos.core import SettingsError
from dokimos.core.build import running_build
from dokimos.store import db

if TYPE_CHECKING:
    from dokimos.core.config import WorkspaceConfig
    from dokimos.core.obligations import ObligationInventory
    from dokimos.core.plan import BatchSelection, CoverageLedger, PriorRun, StaleReport
    from dokimos.core.report import Start
    from dokimos.jira.client import Ticket
    from dokimos.surface._plan_files import PlanFolder
    from dokimos.surface.context_packet import Briefing

ACTIONS = ("seed", "save", "confirm", "check", "start")
_LINES = 400
_ROWS = 100


def words(argv: Sequence[str]) -> list[str]:
    """Join `plans <action>` into the one command name the parser knows."""
    if argv[:1] == ["plans"] and argv[1:2] and argv[1] in ACTIONS:
        return [f"plans {argv[1]}", *argv[2:]]
    return list(argv)


def configure(
    commands: argparse._SubParsersAction[argparse.ArgumentParser], diff_base: Callable[[str], str]
) -> None:
    plans = commands.add_parser("plans", help="List or verify saved Test Plans under .dokimos/plans")
    plans.add_argument("path", nargs="?", help="Direct .dokimos/plans/<file> path to verify")
    plans.add_argument("--init", action="store_true", help="Create missing .dokimos/plans directory (0700)")
    seed = commands.add_parser("plans seed", help="Start a plan that lists every mapped obligation")
    given = seed.add_mutually_exclusive_group(required=True)
    given.add_argument("target", nargs="?", help="Ticket, route or symbol")
    given.add_argument("--diff", metavar="BASE", type=diff_base, help="Use files changed since this branch")
    seed.add_argument("--name", help="Plan name. Default is the target and a random suffix")
    save = commands.add_parser("plans save", help="Merge obligations, cases and Dispositions as JSON")
    confirm = commands.add_parser("plans confirm", help="Record the user's answers for UNCONFIRMED cases")
    check = commands.add_parser("plans check", help="Find Stale Cases since the plan was seeded")
    start = commands.add_parser("plans start", help="Choose the next cases and record the start of a run")
    for command in (save, confirm, check, start):
        command.add_argument("plan", help="Plan name or .dokimos/plans/<file> path")
    for command in (save, confirm):
        command.add_argument("--record", required=True, metavar="JSON", help="Redacted JSON to merge")
    for command in (seed, check):
        command.add_argument("--paste", metavar="@FILE", help="Use a local ticket instead of Jira")
        command.add_argument(
            "--no-sync", action="store_true", help="Read the saved map read-only without syncing sources"
        )
    _start_options(start)


def _start_options(start: argparse.ArgumentParser) -> None:
    target = start.add_mutually_exclusive_group(required=True)
    target.add_argument("--run", help="Record the start under this fresh run ID and link it to the plan")
    target.add_argument("--emit-only", action="store_true", help="Print the start JSON and change nothing")
    start.add_argument("--mode", choices=("smoke", "regression", "comprehensive"), default="regression")
    start.add_argument("--batch-size", type=int, default=0, help="Default 7 for smoke, otherwise 20")
    start.add_argument("--command", dest="report", choices=("run", "test"), default="run")
    chosen = start.add_mutually_exclusive_group()
    chosen.add_argument("--next-batch", action="store_true", help="Skip cases with a live PASS or FAIL")
    chosen.add_argument("--cases", nargs="+", default=[], metavar="ID", help="Run exactly these cases")
    start.add_argument(
        "--prior-runs",
        nargs="+",
        default=[],
        metavar="RUN",
        help="Count these runs, not the linked ones",
    )


def _legacy(args: argparse.Namespace) -> None:
    from dokimos.core.sanitize import mask
    from dokimos.surface._plan_files import plan_folder

    if args.init and args.path:
        raise SettingsError("Use --init without a plan path.")
    with plan_folder(create=args.init, write=True) as folder:
        if args.path:
            parts = Path(args.path).parts
            if len(parts) != 3 or parts[:2] != (".dokimos", "plans") or parts[2] in ("", ".", ".."):
                raise SettingsError("Use a direct regular file path under .dokimos/plans/.")
            if folder.read(parts[2]) is None:
                raise SettingsError("Plan path is missing, linked or unreadable.")
            print(f"OK .dokimos/plans/{mask(parts[2]).replace(chr(10), ' ')}")
            return
        names = folder.recent()
    if not names:
        print("No saved plans in .dokimos/plans")
    for name in names[:5]:
        print(f".dokimos/plans/{mask(name).replace(chr(10), ' ')}")


def _show(lines: Iterable[str]) -> None:
    from dokimos.core.sanitize import fence

    print(fence("\n".join(lines), _LINES, 200 * _LINES, whole_lines=True))


def _decode[T](raw: str, kind: type[T]) -> T:
    """Read the agent's JSON. An error names the position and our own fields, never the input."""
    import msgspec

    from dokimos.core.report import expected_value

    try:
        return msgspec.json.decode(raw, type=kind)
    except msgspec.ValidationError as exc:
        message, _, path = str(exc).partition(" - at `$")
        place = path.rstrip("`").lstrip(".") or "the JSON"
        missing = re.fullmatch(r"Object missing required field `(\w+)`", message)
        if message.startswith("Object contains unknown field"):
            hint = "Use only the documented fields"
        else:
            hint = f"Supply {missing[1] if missing else expected_value(kind, path)}"
        raise SettingsError(f"Invalid --record at {place}. {hint}. See skills/run/ledger.md.") from None
    except msgspec.MsgspecError:
        raise SettingsError("Invalid --record. Supply one valid JSON value.") from None


def _inventory(
    args: argparse.Namespace, cfg: WorkspaceConfig, database: Path, target: str, base: str
) -> tuple[ObligationInventory, bool]:
    """Everything behind the target, and whether its ticket could be read."""
    from dokimos.jira.client import read_ticket
    from dokimos.surface.context_packet import PacketRequest, obligations

    failed = False

    def fetch(key: str, jira: object, paste: str | None) -> Ticket:
        nonlocal failed
        ticket = read_ticket(key, cfg.jira, paste)
        failed = ticket.failed
        return ticket

    request = PacketRequest(None if base else target, args.paste, base or None)
    with nullcontext(database) if args.no_sync else closing(db.connect(database)) as source:
        found = obligations(source, cfg, request, fetch_ticket=fetch)
    return found, not failed


def _fresh_name(target: str) -> str:
    from dokimos.core.sanitize import shown

    slug = re.sub(r"[^A-Za-z0-9]+", "-", target).strip("-")[:40].strip("-")
    return f"{slug if slug and shown(slug) == slug else 'plan'}-{secrets.token_hex(4)}"


def _free_name(given: str, name: str | None) -> str:
    """Refuse an unsafe target or a used name before any lookup starts."""
    from dokimos.core.sanitize import evidence_text
    from dokimos.surface._plan_files import plan_folder, plan_name

    if not given or evidence_text(given) != given or not given.isprintable():
        raise SettingsError("Supply one short target without private values.")
    name = plan_name(name) if name is not None else _fresh_name(given)
    with plan_folder(create=True, write=True) as folder:
        folder.check_free(name)
    return name


def _create(
    args: argparse.Namespace,
    cfg: WorkspaceConfig,
    name: str,
    found: ObligationInventory | Briefing,
    clock: Callable[[], int],
    build: Callable[[], str],
) -> None:
    """Save the new plan and print the IDs it holds."""
    import msgspec

    from dokimos import __version__
    from dokimos.core.plan import render_markdown, seed_ledger
    from dokimos.jira.client import ticket_key
    from dokimos.surface._intent import ticket_goal
    from dokimos.surface._plan_files import plan_folder
    from dokimos.surface.context_packet import Briefing

    target, base = (args.target or "").strip(), (args.diff or "").strip()
    ledger = seed_ledger(
        found.obligations if isinstance(found, Briefing) else found,
        plan_id=name,
        ticket="" if base else ticket_key(target, cfg.jira),
        target=target or f"changes since {base}",
        dokimos_build=f"{__version__} build={build()}",
    )
    ledger = msgspec.structs.replace(ledger, base=base, pasted=args.paste is not None, created_ms=clock())
    if isinstance(found, Briefing) and args.goal:
        goal = ticket_goal(found.ticket, ledger.ticket, cfg, args.goal, found.fix)
        ledger = msgspec.structs.replace(ledger, default_goal=goal, explicit_goal=args.goal != "auto")
        _show(["Case Intent: " + " · ".join(goal)])
    with plan_folder(write=True) as folder:
        folder.save(ledger, render_markdown(ledger), create=True)
    print(f"Seeded .dokimos/plans/{name}.plan.json with {name}.md beside it.")
    _show([ledger.tally(), *(f"Gap: {gap.text}" for gap in ledger.gaps), *ledger.notes, *_rows(ledger)])


def _rows(ledger: CoverageLedger) -> Iterator[str]:
    """Each Obligation after its ID, under its Page. A suggested value's ID adds a colon and its name."""
    suggested: dict[str, list[str]] = {}
    for row in ledger.obligations:
        if row.parent:
            suggested.setdefault(row.parent, []).append(row.id.removeprefix(row.parent + ":"))
    page = None
    for row in ledger.obligations:
        if row.parent:
            continue
        if row.page != page:
            page = row.page
            yield f"Obligations on {page}" if page else "Obligations on no listed Page"
        values = f" · try: {', '.join(suggested[row.id])}" if row.id in suggested else ""
        yield f"{row.id} {row.text}" + (f" ({row.source})" if row.source else "") + values


def _seed(
    args: argparse.Namespace, database: Path, clock: Callable[[], int], build: Callable[[], str]
) -> None:
    from dokimos.core.config import load_config

    target, base = (args.target or "").strip(), (args.diff or "").strip()
    name = _free_name(target or base, args.name)
    cfg = load_config()
    found, _ = _inventory(args, cfg, database, target, base)
    _create(args, cfg, name, found, clock, build)


def seed_context(
    args: argparse.Namespace,
    cfg: WorkspaceConfig,
    database: Path,
    *,
    clock: Callable[[], int] = db.now_ms,
    build: Callable[[], str] = running_build,
) -> int:
    """Print the Context Packet, then seed a plan from the same lookup unless its ticket was not read."""
    from dokimos.surface.context_packet import PacketRequest, briefing

    name = _free_name((args.target or args.diff or "").strip(), args.seed)
    request = PacketRequest(args.target, args.paste, args.diff)
    with nullcontext(database) if args.no_sync else closing(db.connect(database)) as source:
        found = briefing(source, cfg, request)
    print(found.text)
    if found.ticket.failed:
        raise SettingsError("No plan was seeded, because the ticket could not be read. Retry or use --paste.")
    _create(args, cfg, name, found, clock, build)
    return 0


def _saved(name: str, ledger: CoverageLedger, kept: str) -> None:
    print(f"Saved .dokimos/plans/{name}.plan.json ({'final' if ledger.final else 'draft'}) with {name}.md.")
    _show_preserved(name, kept)


def _show_preserved(name: str, kept: str) -> None:
    if kept:
        print(f"{name}.md had other edits. They are kept in .dokimos/plans/{kept} and are not in the ledger.")


def _save(args: argparse.Namespace, database: Path) -> None:
    from dokimos.codemap.pwtest import verify_citations
    from dokimos.core.plan import PlanUpdate, apply_save, render_markdown
    from dokimos.core.report import CITED_FILE_CAP
    from dokimos.surface._plan_files import plan_folder, plan_name

    name, update = plan_name(args.plan), _decode(args.record, PlanUpdate)
    with plan_folder(write=True) as folder:
        verified = verify_citations(database, update.citations())
        ledger, summary = apply_save(folder.load(name), update, verified=verified)
        kept = folder.save(ledger, render_markdown(ledger))
    _saved(name, ledger, kept)
    lines = [ledger.tally()]
    lines.append("Cases: " + (" · ".join(f"{k} {n}" for k, n in sorted(summary.cases.items())) or "none"))
    lines += [f"Merged {repeat} into {first}" for repeat, first in summary.merged.items()]
    if summary.unopened:
        lines.append(
            f"Not checked: {len(summary.unopened)} citations. One save opens at most {CITED_FILE_CAP} "
            f"test files. Save them again: {', '.join(summary.unopened)}"
        )
    _show(lines)


def _confirm(args: argparse.Namespace) -> None:
    from dokimos.core.plan import Confirmation, apply_confirm, render_markdown
    from dokimos.core.sanitize import shown
    from dokimos.surface._plan_files import plan_folder, plan_name

    name, answers = plan_name(args.plan), _decode(args.record, tuple[Confirmation, ...])
    with plan_folder(write=True) as folder:
        ledger = apply_confirm(folder.load(name), answers)
        kept = folder.save(ledger, render_markdown(ledger))
    count = len(answers)
    noun = "case" if count == 1 else "cases"
    ids = ", ".join(shown(answer.id.strip()) for answer in answers)
    print(f"Confirmed {count} {noun}: {ids}.")
    _show_preserved(name, kept)


def _some(title: str, lines: Sequence[str]) -> Iterator[str]:
    if lines:
        yield f"{title} ({len(lines)})"
        yield from (f"  {line}" for line in lines[:_ROWS])
        if len(lines) > _ROWS:
            yield f"  {len(lines) - _ROWS} more are not shown"


def _findings(report: StaleReport) -> Iterator[str]:
    now = {change.row.id: (change.row.text, change.now or "removed") for change in report.changed}
    for case, rows in report.stale.items():
        yield f"Stale Case {case}: " + "; ".join(f"{now[key][0]} → {now[key][1]}" for key in rows)
    if not report.stale:
        yield "No case has a changed rule."
    if report.review:
        yield f"Not checked, behind a lookup limit or a missing map: {', '.join(report.review)}"
    linked = {key for rows in report.stale.values() for key in rows}
    changed = [f"{old} → {new}" for key, (old, new) in now.items() if key not in linked]
    yield from _some("Changed rules without a case", changed)
    yield from _some("New since the plan", [f"{row.id} {row.text}" for row in report.added])
    yield from _some("Not checked", [f"{row.id} {row.text}" for row in report.unchecked])
    if report.claims:
        yield f"{report.claims} ticket and agent claims are not in the map. Review them against the ticket."


def _check(args: argparse.Namespace, database: Path) -> None:
    from dokimos.codemap.pwtest import verify_citations
    from dokimos.core.config import load_config
    from dokimos.core.plan import check_stale
    from dokimos.surface._plan_files import plan_folder, plan_name

    with plan_folder(write=not args.no_sync) as folder:
        if folder.notice:
            print(folder.notice, file=sys.stderr)
        ledger = folder.load(plan_name(args.plan))
    if ledger.pasted and args.paste is None:
        raise SettingsError("This plan came from a pasted ticket. Supply that ticket again with --paste.")
    found, read = _inventory(args, load_config(), database, ledger.target, ledger.base)
    if not read:
        raise SettingsError("Cannot read the ticket, so its Pages are unknown. Retry or use --paste.")
    report = check_stale(ledger, found)
    cited = {row.id: row.citation for row in ledger.obligations if row.citation}
    result = verify_citations(database, cited)
    lost = [key for key in cited if key in result and result[key] is None]
    stale = [key for key in cited if key not in lost and not result.get(key)]
    same = "unchanged" if report.same_generation else "changed"
    lines = [f"Source Map {report.generation or 'missing'} ({same} since the plan)", *_findings(report)]
    if stale:
        lines.append(f"{len(stale)} automated or cited rows no longer match their test: {', '.join(stale)}")
    if lost:
        lines.append(f"{len(lost)} citations were not checked, over the file limit: {', '.join(lost)}")
    _show([*lines, *(f"Gap: {gap}" for gap in found.gaps)])


def _prior_runs(
    folder: PlanFolder, ledger: CoverageLedger, named: list[str]
) -> tuple[list[PriorRun], list[str]]:
    """The named or linked runs with their verdicts, and the linked ones that could not be read."""
    from dokimos.core.plan import PriorRun
    from dokimos.core.report import load_run

    found, unreadable = [], []
    for run in dict.fromkeys(named or ledger.run_ids):
        try:
            evidence = load_run(run, allow_batch=bool(named) and run not in ledger.run_ids)
            verdicts = {key: evidence.verdict(key) for key in evidence.start.selected}
        except (OSError, ValueError) as exc:
            if named:
                raise SettingsError("Cannot read a run named in --prior-runs. Check its ID.") from exc
            unreadable.append(run)
            continue
        found.append((evidence.run, evidence.start, verdicts))
    links = folder.linking({name: start.plan_link for name, start, _ in found}, ledger)
    prior = [PriorRun(name, start, results, links.get(name)) for name, start, results in found]
    return prior, unreadable


def _handoff(run: str, picked: BatchSelection, revision: str, started_ms: int = 0) -> object:
    """What the runner needs from the plan, so it never has to read the saved file."""
    ledger, start = picked.ledger, picked.start
    cases = {case.id: case for case in ledger.cases}
    outside = [row for row in ledger.obligations if row.disposition == "outside_browser"]
    omitted = len(outside) - _ROWS
    return {
        "run": run,
        **({"started_ms": started_ms} if started_ms else {}),
        "plan": f".dokimos/plans/{ledger.plan_id}.md",
        "plan_build": ledger.dokimos_build,
        "cases": [cases[key].for_run() for key in picked.selected],
        "deferred": picked.deferred,
        "gaps": start.gaps,
        **({"advisories": start.advisories} if start.advisories else {}),
        "questions": start.questions,
        **({"inferred": ledger.inferred} if ledger.inferred else {}),
        **({"configured_revision": revision} if revision else {}),
        "notes": ledger.notes,
        "outside_browser": [
            {"check": row.text, "with": row.outside, "reason": row.reason} for row in outside[:_ROWS]
        ],
        **({"outside_browser_omitted": omitted} if omitted > 0 else {}),
    }


def _began(run: str, start: Start) -> bool:
    """Whether the journal already holds this start, so that its link must stay."""
    from dokimos.core.report import load_run

    try:
        saved = load_run(run).start
    except (OSError, ValueError):
        return False
    return saved.plan_link == start.plan_link


def _start(args: argparse.Namespace, database: Path) -> None:
    """Link the run to its plan before the journal exists, so a crash cannot hide a run that began."""
    from dokimos.core.plan import BatchRequest, completed, render_markdown, select_batch
    from dokimos.core.report import record_event
    from dokimos.core.sanitize import fence, fence_json
    from dokimos.surface._inference import evidence
    from dokimos.surface._plan_files import plan_folder, plan_name
    from dokimos.surface._report import authority, gitlab_history

    notice = kept = revision = ""
    started_ms = 0
    name, resume = plan_name(args.plan), args.next_batch or bool(args.prior_runs) and not args.cases
    link = "" if args.emit_only else secrets.token_hex(16)
    request = BatchRequest(args.mode, args.batch_size, resume, tuple(args.cases), args.report, link)
    with plan_folder(write=not args.emit_only) as folder:
        if folder.notice:
            print(folder.notice, file=sys.stderr)
        ledger = folder.load(name)
        prior, unreadable = _prior_runs(folder, ledger, args.prior_runs)
        inferred, lookup = (
            ({}, authority(database)) if args.emit_only else evidence(database, ledger, request)
        )
        picked = select_batch(ledger, request, completed=completed(ledger, prior), inferred=inferred)
        if not args.emit_only:
            linked = picked.ledger.linked(args.run, link)

            def committed(exc: BaseException) -> bool:
                return not isinstance(exc, SettingsError) and _began(args.run, picked.start)

            with folder.saving(linked, render_markdown(linked, picked), committed=committed) as kept:
                recorded = record_event(args.run, picked.start, history=gitlab_history, authority=lookup)
                notice, revision = recorded.notice, recorded.configured_revision
                started_ms = recorded.started_ms
            count = len(picked.selected)
            noun = "case" if count == 1 else "cases"
            print(f"Started {args.run} with {count} selected {noun} and linked it to plan {name}.")
    print(fence_json(picked.start if args.emit_only else _handoff(args.run, picked, revision, started_ms)))
    _show_preserved(name, kept)
    for run in unreadable:
        print(f"Run {run} has no complete journal, so none of its cases counts as done. Check it first.")
    if notice:
        print(fence(notice))


def run(
    args: argparse.Namespace,
    database: Path,
    *,
    clock: Callable[[], int] = db.now_ms,
    build: Callable[[], str] = running_build,
) -> int:
    action = args.command.partition(" ")[2]
    if not action:
        _legacy(args)
    elif action == "confirm":
        _confirm(args)
    elif action == "start":
        _start(args, database)
    elif action == "seed":
        _seed(args, database, clock, build)
    else:
        {"save": _save, "check": _check}[action](args, database)
    return 0
