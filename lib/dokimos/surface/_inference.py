"""Verify the ticket and mapped rule cited together for an inferred check."""

import re
from contextlib import closing
from pathlib import Path

import msgspec

from dokimos.core.config import SourceLine, WorkspaceConfig, load_config
from dokimos.core.plan import BatchRequest, CoverageLedger, seed_ledger
from dokimos.core.report import CITED_FILE_CAP, ExpectationAuthority, JiraCriterion, JiraTicketCriteria
from dokimos.jira.client import Ticket, read_ticket
from dokimos.store import db
from dokimos.surface._report import authority
from dokimos.surface.context_packet import PacketRequest, obligations


def _matches(expected: str, mapped: str) -> bool:
    text = expected.lower().rstrip(".")
    if text == mapped.lower():
        return True
    limit = re.fullmatch(r"(\w+) (max|min) (\d+)", mapped.lower())
    if not limit:
        return False
    field, kind, number = limit.groups()
    phrase = "at most" if kind == "max" else "at least"
    return bool(re.fullmatch(rf"(?:choose|select|allow|show) {phrase} {number} {field}", text))


def _related(expected: str, code: str) -> bool:
    claim = re.fullmatch(r"(?:display|show) (?:the )?([\w -]+)\.?", expected, re.I)
    if not claim or re.search(
        r"\b(no|not|never|hide|hidden|disabled|without|least|most|minimum|maximum)\b", expected, re.I
    ):
        return False
    label = re.fullmatch(
        r"(?:return )?(?:<main>)?<(h[1-6]|p|span|div|label)>([\w -]+)</\1>(?:</main>)?", code
    )
    return bool(label and label[2].casefold() == claim[1].casefold())


def _verified(code: SourceLine, component: str, cfg: WorkspaceConfig, reads: int) -> bool | None:
    from dokimos.codemap.ts import owns_label

    file, _, declaration = component.rpartition(":")
    if file != code.file or not declaration.isdecimal():
        return None
    return reads < CITED_FILE_CAP and code.current(
        cfg.repos, lambda source: owns_label(source, int(declaration), code.line)
    )


def _verify(
    ledger: CoverageLedger, fresh: CoverageLedger, lines: dict[str, str], cfg: WorkspaceConfig
) -> dict[str, tuple[str, str]]:
    current = {row.id: row for row in fresh.obligations}
    found = {}
    reads = 0
    for case in ledger.cases:
        if not case.infer or case.protected or case.status != "UNCONFIRMED" or case.expected not in lines:
            continue
        rows = [r for r in ledger.obligations if r.id in case.obligation_ids]
        if [r.text for r in rows if r.origin == "jira"] != [case.expected]:
            continue
        if case.code:
            if len(rows) != 1 or not _related(case.expected, case.code.text):
                continue
            site = next((p.component for p in fresh.pages if case.pages == (p.route,)), "")
            verified = _verified(case.code, site, cfg, reads)
            reads += verified is not None
            if not verified:
                continue
            citation = f"{case.code.file}:{case.code.line} · {case.code.text}"
        else:
            row = next((r for r in rows if r.origin == "map"), None)
            now = current.get(row.id) if row else None
            if not (
                row
                and len(rows) == 2
                and now
                and now.kind in ("rule", "condition", "display", "prerequisite")
                and now.source
                and now.digest
                and now.digest == row.digest
                and now.text == row.text
                and case.pages == (now.page,)
                and _matches(case.expected, now.text)
            ):
                continue
            citation = f"{now.source} · {now.text} ({now.digest})"
        found[case.id] = (case.expected, f"Ticket + Code · {lines[case.expected]} · {citation}")
    if reads > CITED_FILE_CAP:
        print(f"Gap: checked {CITED_FILE_CAP} source lines. Further source checks need confirmation.")
    return found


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
    cases = [c for c in ledger.cases if c.infer and c.status == "UNCONFIRMED"]
    if request.command != "test" or ledger.pasted or not ledger.ticket or not cases:
        return {}, lookup
    cfg = load_config()
    if cfg.jira.strict_confirmation:
        return {}, lookup
    ticket = read_ticket(ledger.ticket, cfg.jira)
    claims = tuple(JiraCriterion(*c) for c in ticket.claims)
    inferred = {}
    if lines := ticket.prose():
        inferred = _verify(ledger, _fresh(database, ticket, cfg), lines, cfg)
    snapshot = JiraTicketCriteria(ticket.site, claims, inferred)
    return {key: pair[1] for key, pair in inferred.items()}, msgspec.structs.replace(
        lookup, jira_criteria=lambda _: snapshot
    )
