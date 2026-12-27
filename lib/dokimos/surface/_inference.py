"""Read the ticket and mapped rule cited together for an inferred check."""

from contextlib import closing
from pathlib import Path

from dokimos.core.config import SourceLine, WorkspaceConfig, load_config
from dokimos.core.obligations import ObligationInventory
from dokimos.core.plan import BatchRequest, CoverageLedger, Inference, match_evidence
from dokimos.core.report import JiraCriterion, JiraTicketCriteria
from dokimos.jira.client import Ticket, read_ticket
from dokimos.store import db
from dokimos.surface.context_packet import PacketRequest, obligations


def _fresh(database: Path, ticket: Ticket, cfg: WorkspaceConfig) -> ObligationInventory:
    with closing(db.connect(database)) as conn:
        return obligations(
            conn, cfg, PacketRequest(ticket.key), require_sync=True, fetch_ticket=lambda *_: ticket
        )


def evidence(
    database: Path, ledger: CoverageLedger, request: BatchRequest
) -> tuple[Inference, JiraTicketCriteria | None]:
    """The Ticket + Code matches, and the one ticket read behind them when any case may use it."""
    if (
        request.command != "test"
        or ledger.pasted
        or not ledger.ticket
        or not any(c.can_infer() for c in ledger.cases)
    ):
        return Inference(), None
    cfg = load_config()
    if cfg.jira.strict_confirmation:
        return Inference(), None
    ticket = read_ticket(ledger.ticket, cfg.jira)

    def current(code: SourceLine, declaration: int) -> bool | None:
        from dokimos.codemap.ts import owns_label

        return code.current(cfg.repos, lambda source: owns_label(source, declaration, code.line))

    inferred = Inference()
    if lines := ticket.prose():
        inferred = match_evidence(ledger, _fresh(database, ticket, cfg), lines, current)
    claims = tuple(JiraCriterion(*claim) for claim in ticket.claims)
    return inferred, JiraTicketCriteria(ticket.site, claims, inferred.matches)
