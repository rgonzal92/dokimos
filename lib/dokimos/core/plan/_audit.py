"""Summarize saved ledgers without exposing their criteria, names or run IDs."""

import msgspec

from dokimos.core.plan._model import DISPOSITIONS, CoverageLedger, Disposition


class PlanAudit(msgspec.Struct, frozen=True):
    saved: int = 0
    finalized: int = 0
    linked_runs: int = 0
    multi_run: int = 0
    dispositions: dict[Disposition, int] = {}
    unreadable: int = 0
    partial: bool = False
    recovery_needed: bool = False


def summarize_ledgers(
    ledgers: list[CoverageLedger], *, unreadable: int = 0, partial: bool = False
) -> PlanAudit:
    dispositions = dict.fromkeys(DISPOSITIONS, 0)
    for ledger in ledgers:
        for kind, total in ledger.counts().items():
            dispositions[kind] += total
    links = [len(set(ledger.run_ids)) for ledger in ledgers]
    return PlanAudit(
        len(ledgers),
        sum(ledger.final for ledger in ledgers),
        sum(links),
        sum(total > 1 for total in links),
        dispositions,
        unreadable,
        partial,
    )
