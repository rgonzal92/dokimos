"""Verify the ticket and mapped rule cited together for an inferred check."""

from contextlib import closing
from pathlib import Path

import msgspec

from dokimos.core.config import SourceLine, WorkspaceConfig, load_config
from dokimos.core.plan import BatchRequest, CoverageLedger, match_evidence, seed_ledger
from dokimos.core.report import CITED_FILE_CAP, ExpectationAuthority, JiraCriterion, JiraTicketCriteria
from dokimos.jira.client import Ticket, read_ticket
from dokimos.store import db
from dokimos.surface._report import authority
from dokimos.surface.context_packet import PacketRequest, obligations


def _fresh(database: Path, ticket: Ticket, cfg: WorkspaceConfig) -> CoverageLedger:
    with closing(db.connect(database)) as conn:
        found = obligations(
            conn, cfg, PacketRequest(ticket.key), require_sync=True, fetch_ticket=lambda *_: ticket
        )
    return seed_ledger(found, plan_id="", ticket=ticket.key, target=ticket.key, dokimos_build="")


def evidence(
    database: Path, ledger: CoverageLedger, request: BatchRequest
) -> tuple[dict[str, str], ExpectationAuthority]:
    lookup = authority(database)
    if (
        request.command != "test"
        or ledger.pasted
        or not ledger.ticket
        or not any(c.can_infer() for c in ledger.cases)
    ):
        return {}, lookup
    cfg = load_config()
    if cfg.jira.strict_confirmation:
        return {}, lookup
    ticket = read_ticket(ledger.ticket, cfg.jira)
    claims = tuple(JiraCriterion(*c) for c in ticket.claims)
    reads = 0

    def verified(code: SourceLine, component: str) -> bool:
        from dokimos.codemap.ts import owns_label

        nonlocal reads
        file, _, declaration = component.rpartition(":")
        if file != code.file or not declaration.isdecimal():
            return False
        checked = reads < CITED_FILE_CAP and code.current(
            cfg.repos, lambda source: owns_label(source, int(declaration), code.line)
        )
        reads += checked is not None
        return bool(checked)

    inferred = {}
    if lines := ticket.prose():
        inferred = match_evidence(ledger, _fresh(database, ticket, cfg), lines, verified)
    if reads > CITED_FILE_CAP:
        print(f"Gap: checked {CITED_FILE_CAP} source lines. Further source checks need confirmation.")
    snapshot = JiraTicketCriteria(ticket.site, claims, inferred)
    return {key: pair[1] for key, pair in inferred.items()}, msgspec.structs.replace(
        lookup, jira_criteria=lambda _: snapshot
    )
