"""Commands that seed, save, confirm, check and start saved Test Plans."""

from __future__ import annotations

import argparse
import secrets
import sys
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from dokimos.core import SettingsError
from dokimos.core.build import running_build
from dokimos.store import db
from dokimos.surface._plan_seed import inventory, seed_plan, show

if TYPE_CHECKING:
    from dokimos.core.plan import CoverageLedger, PriorRun, StaleReport
    from dokimos.core.report import Start
    from dokimos.store.plan_files import PlanFolder

ACTIONS = ("seed", "save", "confirm", "check", "start")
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
    from dokimos.store.plan_files import plan_folder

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


def _saved(name: str, ledger: CoverageLedger, kept: str) -> None:
    print(f"Saved .dokimos/plans/{name}.plan.json ({'final' if ledger.final else 'draft'}) with {name}.md.")
    _show_preserved(name, kept)


def _show_preserved(name: str, kept: str) -> None:
    if kept:
        print(f"{name}.md had other edits. They are kept in .dokimos/plans/{kept} and are not in the ledger.")


def _save(args: argparse.Namespace, database: Path) -> None:
    from dokimos.codemap.pwtest import assertion_line, verify_citations
    from dokimos.core.plan import apply_save, decode_update
    from dokimos.core.report import CITED_FILE_CAP
    from dokimos.store.plan_files import plan_folder, plan_name

    name, update = plan_name(args.plan), decode_update(args.record)
    with plan_folder(write=True) as folder:
        previous = folder.load(name)
        verified = verify_citations(database, update.citations(previous))
        ledger, summary = apply_save(previous, update, verified=verified, format_check=assertion_line)
        kept = folder.save(ledger)
    _saved(name, ledger, kept)
    lines = [ledger.tally()]
    lines.append("Cases: " + (" · ".join(f"{k} {n}" for k, n in sorted(summary.cases.items())) or "none"))
    lines += [f"Merged {repeat} into {first}" for repeat, first in summary.merged.items()]
    if summary.unopened:
        lines.append(
            f"Not checked: {len(summary.unopened)} citations. One save opens at most {CITED_FILE_CAP} "
            f"test files. Save them again: {', '.join(summary.unopened)}"
        )
    show(lines)


def _confirm(args: argparse.Namespace) -> None:
    from dokimos.core.plan import apply_confirm, decode_confirmations
    from dokimos.core.sanitize import shown
    from dokimos.store.plan_files import plan_folder, plan_name

    name, answers = plan_name(args.plan), decode_confirmations(args.record)
    with plan_folder(write=True) as folder:
        ledger = apply_confirm(folder.load(name), answers)
        kept = folder.save(ledger)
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
    for case, row in report.misplaced:
        pages = ", ".join((row.page, *row.also))
        yield f"Case {case} needs a Page for {row.id} {row.text}. Update pages ({pages}) or remove the link."
    if not report.stale and not report.misplaced:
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
    from dokimos.store.plan_files import plan_folder, plan_name

    with plan_folder(write=not args.no_sync) as folder:
        if folder.notice:
            print(folder.notice, file=sys.stderr)
        ledger = folder.load(plan_name(args.plan))
    if ledger.pasted and args.paste is None:
        raise SettingsError("This plan came from a pasted ticket. Supply that ticket again with --paste.")
    found, read = inventory(args, load_config(), database, ledger.target, ledger.base)
    if not read:
        raise SettingsError("Cannot read the ticket, so its Pages are unknown. Retry or use --paste.")
    cited = {row.id: row.citation for row in ledger.obligations if row.citation}
    report = check_stale(ledger, found, verify_citations(database, cited))
    same = "unchanged" if report.same_generation else "changed"
    lines = [f"Source Map {report.generation or 'missing'} ({same} since the plan)", *_findings(report)]
    if stale := report.stale_tests:
        lines.append(f"{len(stale)} automated or cited rows no longer match their test: {', '.join(stale)}")
    if lost := report.unchecked_tests:
        lines.append(f"{len(lost)} citations were not checked, over the file limit: {', '.join(lost)}")
    show([*lines, *(f"Gap: {gap}" for gap in found.gaps)])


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
    from dokimos.core.plan import BatchRequest, Inference, completed, runner_handoff, select_batch
    from dokimos.core.report import RecordResult, record_event
    from dokimos.core.sanitize import fence, fence_json
    from dokimos.store.plan_files import plan_folder, plan_name
    from dokimos.surface._inference import evidence
    from dokimos.surface._report import authority, gitlab_history

    kept, recorded = "", RecordResult()
    name, resume = plan_name(args.plan), args.next_batch or bool(args.prior_runs) and not args.cases
    link = "" if args.emit_only else secrets.token_hex(16)
    request = BatchRequest(args.mode, args.batch_size, resume, tuple(args.cases), args.report, link)
    with plan_folder(write=not args.emit_only) as folder:
        if folder.notice:
            print(folder.notice, file=sys.stderr)
        ledger = folder.load(name)
        prior, unreadable = _prior_runs(folder, ledger, args.prior_runs)
        inferred, read = (Inference(), None) if args.emit_only else evidence(database, ledger, request)
        picked = select_batch(ledger, request, completed=completed(ledger, prior), inferred=inferred)
        if not args.emit_only:
            linked = picked.ledger.linked(args.run, link)

            def committed(exc: BaseException) -> bool:
                return not isinstance(exc, SettingsError) and _began(args.run, picked.start)

            with folder.saving(linked, selection=picked, committed=committed) as kept:
                recorded = record_event(
                    args.run,
                    picked.start,
                    history=gitlab_history,
                    authority=authority(database),
                    evidence=read,
                )
            count = len(picked.selected)
            noun = "case" if count == 1 else "cases"
            print(f"Started {args.run} with {count} selected {noun} and linked it to plan {name}.")
    print(fence_json(picked.start if args.emit_only else runner_handoff(args.run, picked, recorded)))
    _show_preserved(name, kept)
    for run in unreadable:
        print(f"Run {run} has no complete journal, so none of its cases counts as done. Check it first.")
    if recorded.notice:
        print(fence(recorded.notice))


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
        seed_plan(args, database, clock, build)
    else:
        {"save": _save, "check": _check}[action](args, database)
    return 0
