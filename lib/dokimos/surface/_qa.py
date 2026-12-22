"""Look up live approvals and mapped Pages for Expectation Authority. Policy stays in core reporting."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from dokimos.core.report import (
    DEFAULT_ENV,
    ApprovedGeneralQA,
    ExpectationAuthority,
    GeneralQA,
    JiraCriterion,
    JiraTicketCriteria,
    Visit,
)
from dokimos.store import db


@contextmanager
def _source_map(database: Path) -> Iterator[sqlite3.Connection]:
    try:
        with db.snapshot(database) as conn:
            yield conn
    except sqlite3.Error as exc:
        raise OSError("Source Map unavailable.") from exc


def authority(database: Path) -> ExpectationAuthority:
    def general_qa() -> list[ApprovedGeneralQA]:
        from dokimos.store.codemap_store import read_declarations

        with _source_map(database) as conn:
            return [
                ApprovedGeneralQA(
                    entry.grant,
                    fact.target,
                    entry.supported,
                    GeneralQA(scope.application, fact.role, fact.build, tuple(scope.prerequisites)),
                )
                for entry, label in read_declarations(conn, DEFAULT_ENV.settings())
                if label == "expected" and (scope := (fact := entry.fact).general)
            ]

    def jira_criteria(key: str) -> JiraTicketCriteria:
        from dokimos.jira.client import read_ticket

        ticket = read_ticket(key, DEFAULT_ENV.settings().jira)
        return JiraTicketCriteria(ticket.site, tuple(JiraCriterion(*claim) for claim in ticket.claims))

    def verify_visit(visit: Visit, base: str) -> int:
        from dokimos.store.navigation import verify_route

        with _source_map(database) as conn:
            return verify_route(conn, visit, base)

    return ExpectationAuthority(general_qa, jira_criteria, verify_visit)
