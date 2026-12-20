"""Commands for recording and reading local Findings."""

from __future__ import annotations

import argparse
import sys
from contextlib import closing
from pathlib import Path

from dokimos.core import SettingsError
from dokimos.store import db

PAGE_SIZE = 20


def _page_number(text: str) -> int:
    try:
        return int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("expected a positive result page number") from None


def configure(actions: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    add = actions.add_parser("add", help="Record a finding or update its last sighting")
    for field in ("route", "title", "symptom"):
        add.add_argument("--" + field, required=True)
    add.add_argument("--severity", default="medium")
    add.add_argument("--ticket", dest="ticket_key")
    add.add_argument("--endpoint")
    add.add_argument("--http-status", type=int)
    add.add_argument("--screenshot", dest="screenshot_path")
    listing = actions.add_parser("list")
    filters = listing.add_mutually_exclusive_group()
    filters.add_argument("--search")
    filters.add_argument("--route", help="List open Findings for this path or Page pattern")
    listing.add_argument("--page", type=_page_number, help="Result page, starting at 1")
    actions.add_parser("show").add_argument("id")


def _list_page(database: Path, args: argparse.Namespace) -> None:
    from dokimos.core.sanitize import cap_lines, evidence_text, fence, mask
    from dokimos.store import findings, navigation

    page = 1 if args.page is None else args.page
    if not 1 <= page <= 2**63 // PAGE_SIZE:
        raise SettingsError("Supply a positive result page number.")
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
        line = evidence_text(
            f"{row['finding_id']} {row['status']} {row['severity']} {row['route']} {row['title']}"
        )
        lines.append(cap_lines(" ".join(line.split()), max_chars=6000 // PAGE_SIZE - 1))
    print(fence("\n".join(lines)) if lines else "No findings.")
    if len(rows) > PAGE_SIZE:
        print(f"Continue with the same command and --page {page + 1}")


def run(args: argparse.Namespace, database: Path) -> int:
    from dokimos.core.models import Finding
    from dokimos.core.sanitize import fence
    from dokimos.store import findings, navigation

    if args.action == "list":
        _list_page(database, args)
    elif args.action == "show":
        with db.snapshot(database) as conn:
            db.validate_map(conn)
            row = findings.get_finding(conn, args.id)
        if row is None:
            print("Finding not found.", file=sys.stderr)
            return 1
        print(fence("\n".join(f"{k}: {row[k]}" for k in row.keys() if row[k] is not None)))
    elif args.action == "add":
        finding = Finding(**{name: getattr(args, name) for name in Finding.__struct_fields__})
        with closing(db.connect(database)) as conn, db.write(conn):
            finding_id = findings.add_finding(conn, finding)
            row = findings.get_finding(conn, finding_id)
        print(finding_id)
        if row and row["page_id"] is None:
            print(navigation.AMBIGUOUS_PAGE, "Finding saved.", file=sys.stderr)
    return 0
