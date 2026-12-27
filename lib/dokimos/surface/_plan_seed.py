"""Seed a Test Plan from what the Source Map holds about its target."""

from __future__ import annotations

import re
import secrets
from contextlib import closing, nullcontext
from typing import TYPE_CHECKING

from dokimos.core import SettingsError
from dokimos.core.build import running_build
from dokimos.store import db

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Iterable, Iterator
    from pathlib import Path

    from dokimos.core.config import WorkspaceConfig
    from dokimos.core.obligations import ObligationInventory
    from dokimos.core.plan import CoverageLedger
    from dokimos.core.report import Intent
    from dokimos.jira.client import Ticket
    from dokimos.surface.context_packet import Briefing

_LINES = 400


def show(lines: Iterable[str]) -> None:
    from dokimos.core.sanitize import fence

    print(fence("\n".join(lines), _LINES, 200 * _LINES, whole_lines=True))


def inventory(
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
    from dokimos.store.plan_files import plan_folder, plan_name

    if not given or evidence_text(given) != given or not given.isprintable():
        raise SettingsError("Supply one short target without private values.")
    name = plan_name(name) if name is not None else _fresh_name(given)
    with plan_folder(create=True, write=True) as folder:
        folder.check_free(name)
    return name


def _case_intent(
    args: argparse.Namespace, cfg: WorkspaceConfig, found: Briefing, key: str
) -> tuple[Intent, str]:
    from dokimos.core.plan import TicketFacts, case_intent

    ticket = TicketFacts(key, found.ticket.issuetype, found.ticket.status, found.ticket.resolution)
    fix = found.fix
    if args.goal == "auto" and not fix and ticket.needs_fix_link():
        fix = _linked_deployment(cfg, key)
    return case_intent(ticket, args.goal, cfg, fix)


def _linked_deployment(cfg: WorkspaceConfig, key: str) -> str:
    if cfg.gitlab.components:
        from dokimos.gitlab.client import fetch_versions

        for version in fetch_versions(cfg).components:
            if key in version.links:
                return f"linked GitLab deployment {version.component} {version.revision}"
    return ""


def _create(
    args: argparse.Namespace,
    cfg: WorkspaceConfig,
    name: str,
    found: ObligationInventory | Briefing,
    clock: Callable[[], int],
    build: Callable[[], str],
) -> None:
    """Save the new plan and print the IDs it holds."""
    from dokimos import __version__
    from dokimos.core.plan import PlanOrigin, seed_ledger
    from dokimos.jira.client import ticket_key
    from dokimos.store.plan_files import plan_folder
    from dokimos.surface.context_packet import Briefing

    target, base = (args.target or "").strip(), (args.diff or "").strip()
    key = "" if base else ticket_key(target, cfg.jira)
    chosen = args.goal if isinstance(found, Briefing) else None
    origin = PlanOrigin(
        name,
        key,
        target or f"changes since {base}",
        f"{__version__} build={build()}",
        clock(),
        base,
        args.paste is not None,
        _case_intent(args, cfg, found, key) if isinstance(found, Briefing) and chosen else None,
        chosen not in (None, "auto"),
    )
    if origin.default_goal:
        show(["Case Intent: " + " · ".join(origin.default_goal)])
    ledger = seed_ledger(found.obligations if isinstance(found, Briefing) else found, origin)
    with plan_folder(write=True) as folder:
        folder.save(ledger, create=True)
    print(f"Seeded .dokimos/plans/{name}.plan.json with {name}.md beside it.")
    show([ledger.tally(), *(f"Gap: {gap.text}" for gap in ledger.gaps), *ledger.notes, *_rows(ledger)])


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


def seed_plan(
    args: argparse.Namespace, database: Path, clock: Callable[[], int], build: Callable[[], str]
) -> None:
    from dokimos.core.config import load_config

    target, base = (args.target or "").strip(), (args.diff or "").strip()
    name = _free_name(target or base, args.name)
    cfg = load_config()
    found, _ = inventory(args, cfg, database, target, base)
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
