"""Command for previewing planned cases and for recording, reading and finishing a run."""

import argparse
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from functools import partial
from pathlib import Path

from dokimos.core import SettingsError
from dokimos.core.report import (
    DEFAULT_ENV,
    ApprovedGeneralQA,
    DeploymentHistory,
    ExpectationAuthority,
    GeneralQA,
    JiraCriterion,
    JiraTicketCriteria,
    Plan,
    RecordResult,
    Visit,
    decode_group,
    decode_record,
    finish_run,
    preview_plan,
    read_report,
    record_event,
    record_group,
)
from dokimos.core.sanitize import fence
from dokimos.store import db


@contextmanager
def _source_map(database: Path) -> Iterator[sqlite3.Connection]:
    try:
        with db.snapshot(database) as conn:
            yield conn
    except sqlite3.Error as exc:
        raise OSError("Source Map unavailable.") from exc


def _authority(database: Path) -> ExpectationAuthority:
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
        from dokimos.store.codemap_store import verify_route

        with _source_map(database) as conn:
            return verify_route(conn, visit, base)

    return ExpectationAuthority(general_qa, jira_criteria, verify_visit)


def gitlab_history() -> DeploymentHistory:
    """The versions of the configured components. Unreadable settings stop the browser work later."""
    try:
        cfg = DEFAULT_ENV.settings()
    except (OSError, ValueError):
        return DeploymentHistory()
    if not cfg.gitlab.components:
        return DeploymentHistory()
    from dokimos.gitlab.client import fetch_versions

    return fetch_versions(cfg)


def run(args: argparse.Namespace, database: Path) -> int:
    if args.finish:
        print(finish_run(args.run).text)
    elif args.record is None:
        _show(args.run)
    elif args.record.lstrip().startswith("["):
        events = decode_group(args.record)
        _print_result(record_group(args.run, events, authority=_authority(database)))
    elif isinstance(event := decode_record(args.record), Plan):
        from dokimos.codemap import pwtest

        print(preview_plan(args.run, event, verify=partial(pwtest.verify, database)))
    else:
        _print_result(record_event(args.run, event, authority=_authority(database), history=gitlab_history))
    return 0


def _print_result(result: RecordResult) -> None:
    if result.batch:
        print(result.batch)
    if result.notice:
        print(fence(result.notice))


def _show(run_id: str) -> None:
    view = read_report(run_id)
    if view.interrupted:
        print("# Interrupted record · BLOCKED · Never replay. Valid prefix only.")
    print(view.text)
    if view.interrupted:
        raise SettingsError("Interrupted report entry. Keep the original journal and never replay.")
