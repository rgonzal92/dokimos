"""Commands for recording and reading local Findings."""

from __future__ import annotations

import argparse
import sys
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING

from dokimos.core import SettingsError
from dokimos.store import db

if TYPE_CHECKING:
    from dokimos.store.findings import Link, Proof

PAGE_SIZE = 20
HISTORY_SIZE = 5


def _page_number(text: str) -> int:
    try:
        return int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("expected a positive result page number") from None


def _http_status(text: str) -> int:
    from dokimos.core.models import HTTP_STATUSES

    try:
        status = int(text)
    except ValueError:
        status = 0
    if status not in HTTP_STATUSES:
        raise argparse.ArgumentTypeError("must be between 100 and 599")
    return status


def configure(actions: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    add = actions.add_parser("add", help="Record a finding or update its last sighting")
    for field in ("route", "title", "symptom"):
        add.add_argument("--" + field, required=True)
    add.add_argument("--severity", default="medium")
    add.add_argument("--ticket", dest="ticket_key")
    add.add_argument("--endpoint")
    add.add_argument("--http-status", type=_http_status)
    add.add_argument("--screenshot", dest="screenshot_path")
    add.add_argument("--batch", help="Final browser batch of a confirmed failure")
    add.add_argument("--trigger", default="")
    add.add_argument("--dependency", default="")
    verify = actions.add_parser("verify", help="Record a complete correction from one Run Report")
    verify.add_argument("id")
    verify.add_argument("--run", required=True)
    verify.add_argument("--trigger", required=True)
    verify.add_argument("--dependency", default="")
    listing = actions.add_parser("list")
    filters = listing.add_mutually_exclusive_group()
    filters.add_argument("--search")
    filters.add_argument("--route", help="List open Findings for this path or Page pattern")
    show = actions.add_parser("show")
    show.add_argument("id")
    for reader in (listing, show):
        reader.add_argument("--page", type=_page_number, default=1, help="Result page, starting at 1")


def _list_page(database: Path, args: argparse.Namespace) -> None:
    from dokimos.core.sanitize import cap_lines, evidence_text, fence, mask
    from dokimos.store import findings, navigation

    route = None
    page = args.page
    limit, offset = PAGE_SIZE + 1, (page - 1) * PAGE_SIZE
    with db.snapshot(database) as conn:
        db.validate_map(conn)
        if args.route is not None:
            path = mask(args.route).strip()
            if not path:
                raise SettingsError("Supply a route.")
            route = findings.finding_route(conn, path)
            if route is None:
                raise SettingsError(navigation.AMBIGUOUS_PAGE)
            rows = findings.open_findings_for_page(conn, route, limit, offset)
        elif args.search is not None:
            rows = findings.search_findings(conn, args.search, limit, offset)
        else:
            rows = findings.list_findings(conn, limit, offset)
    lines = []
    for row in rows[:PAGE_SIZE]:
        page_route = route if route is not None else row.route
        line = evidence_text(f"{row.finding_id} {row.status} {row.severity} {page_route} {row.title}")
        lines.append(cap_lines(" ".join(line.split()), max_chars=6000 // PAGE_SIZE - 1))
    print(fence("\n".join(lines)) if lines else "No findings.")
    if len(rows) > PAGE_SIZE:
        print(f"Continue with the same command and --page {page + 1}")


def _sighting(link: Link, p: Proof | None) -> str:
    label = f"{link.batch} {link.route} {'Correction' if link.verified else 'Failure'}"
    if not p:
        return label + " · Evidence unavailable or changed"
    return (
        f"{label} · {p.case} Attempt {p.attempt} · Revision {p.revision} · "
        f"{f'Versions {p.versions} · ' if p.versions else ''}Record {p.record} · "
        f"Source {p.source} · Run ticket {p.ticket or 'none'} · {p.screenshot} · Conditions {p.conditions} · "
        f"At {p.checkpoint} expected {p.expected} · Observed {p.actual} · Trigger {link.trigger} · "
        f"Dependency {link.dependency or 'unknown'} · Steps {p.steps} · {p.match_basis}"
    )


def _show(database: Path, key: str, page: int) -> int:
    from dokimos.core.sanitize import cap_lines, evidence_text, fence
    from dokimos.store import findings

    with db.snapshot(database) as conn:
        db.validate_map(conn)
        detail = findings.finding_detail(conn, key, HISTORY_SIZE, (page - 1) * HISTORY_SIZE)
    if detail is None:
        print("Finding not found.", file=sys.stderr)
        return 1
    header = "\n".join(f"{k}: {v}" for k, v in detail.fields.items())
    lines = [cap_lines(evidence_text(header), 20, 900) if detail.sightings else header]
    if len(detail.states) > 1:
        lines.insert(0, cap_lines(" → ".join(detail.states), max_chars=120))
    for link, proof in detail.sightings:
        lines.append(cap_lines(" ".join(evidence_text(_sighting(link, proof)).split()), max_chars=990))
    print(fence("\n".join(lines)))
    if detail.more:
        print(f"Continue with the same command and --page {page + 1}")
    return 0


def _verify(args: argparse.Namespace, database: Path) -> None:
    from dokimos.core.sanitize import fence
    from dokimos.store import findings

    with closing(db.connect(database)) as conn, db.write(conn):
        result = findings.verify_finding(conn, args.id, args.run, args.trigger, args.dependency)
    covered, missing = result.covered, result.missing
    print(
        fence(
            f"{args.id} {result.status}\nExercised: {', '.join(result.exercised) or 'none'}\n"
            f"Covered {len(covered)}/{len(covered) + len(missing)}: "
            f"{', '.join(covered) or 'none'}\nRemaining: {', '.join(missing) or 'none'}"
        )
    )


def run(args: argparse.Namespace, database: Path) -> int:
    from dokimos.core.models import Finding
    from dokimos.core.sanitize import fence
    from dokimos.store import findings, navigation

    if args.action in ("list", "show") and not 1 <= args.page <= 2**63 // PAGE_SIZE:
        raise SettingsError("Supply a positive result page number.")
    if args.action == "list":
        _list_page(database, args)
    elif args.action == "show":
        return _show(database, args.id, args.page)
    elif args.action == "verify":
        _verify(args, database)
    elif args.action == "add":
        finding = Finding(**{name: getattr(args, name) for name in Finding.__struct_fields__})
        if args.batch is None and (args.trigger or args.dependency):
            raise SettingsError("Supply the final --batch from the Run Report.")
        possible = ""
        with closing(db.connect(database)) as conn, db.write(conn):
            if args.batch is not None:
                saved = findings.record_failure(conn, finding, args.batch, args.trigger, args.dependency)
                finding_id, possible = saved.finding_id, saved.possible_match
            else:
                finding_id = findings.add_finding(conn, finding)
            row = findings.get_finding(conn, finding_id)
        print(finding_id)
        if possible:
            print(fence(f"Possible match {possible}. Kept separate."), file=sys.stderr)
        if row and row.page_id is None:
            print(navigation.AMBIGUOUS_PAGE, "Finding saved.", file=sys.stderr)
    return 0
