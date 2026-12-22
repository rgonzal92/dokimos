"""Command for previewing a Test Plan and for recording, reading and finishing a run."""

import argparse
import os
import sqlite3
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from functools import partial
from pathlib import Path

from dokimos.core import SettingsError
from dokimos.core.files import safe_file
from dokimos.core.report import (
    DEFAULT_ENV,
    ApprovedGeneralQA,
    ExpectationAuthority,
    GeneralQA,
    JiraCriterion,
    JiraTicketCriteria,
    Plan,
    Visit,
    decode_record,
    finish_run,
    preview_plan,
    read_report,
    record_event,
)
from dokimos.core.sanitize import mask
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
        from dokimos.store.navigation import verify_route

        with _source_map(database) as conn:
            return verify_route(conn, visit, base)

    return ExpectationAuthority(general_qa, jira_criteria, verify_visit)


def run(args: argparse.Namespace, database: Path) -> int:
    if args.finish:
        print(finish_run(args.run).text)
    elif args.record is None:
        _show(args.run)
    elif isinstance(event := decode_record(args.record), Plan):
        from dokimos.codemap import pwtest

        print(preview_plan(args.run, event, verify=partial(pwtest.verify, database)))
    else:
        if batch := record_event(args.run, event, authority=_authority(database)).batch:
            print(batch)
    return 0


def _show(run_id: str) -> None:
    view = read_report(run_id)
    if view.interrupted:
        print("# Interrupted record · BLOCKED · Never replay. Valid prefix only.")
    print(view.text)
    if view.interrupted:
        raise SettingsError("Interrupted report entry. Keep the original journal and never replay.")


def _open_dir(parent_fd: int | None, name: str, *, create: bool = False) -> int:
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(name, flags, dir_fd=parent_fd)
    except FileNotFoundError:
        if not create:
            raise SettingsError(f"Missing {name} directory.") from None
        os.mkdir(name, 0o700, dir_fd=parent_fd)
        fd = os.open(name, flags, dir_fd=parent_fd)
    except OSError as exc:
        raise SettingsError(f"Unsafe or unavailable {name} directory.") from exc
    info = os.fstat(fd)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        os.close(fd)
        raise SettingsError(f"Unsafe ownership, type or permissions on {name}.")
    return fd


def _check_plan(plans_fd: int, raw: str) -> str:
    parts = Path(raw).parts
    if len(parts) != 3 or parts[:2] != (".dokimos", "plans") or parts[2] in ("", ".", ".."):
        raise SettingsError("Use a direct regular file path under .dokimos/plans/.")
    name = parts[2]
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY
    try:
        fd = os.open(name, flags, dir_fd=plans_fd)
    except OSError as exc:
        raise SettingsError("Plan path is missing, linked or unreadable.") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not safe_file(info, private=False):
            raise SettingsError("Expected an owner-only regular file under .dokimos/plans/.")
    finally:
        os.close(fd)
    return f"OK .dokimos/plans/{mask(name).replace(chr(10), ' ')}"


def plans(args: argparse.Namespace) -> int:
    if args.init and args.path:
        raise SettingsError("Use --init without a plan path.")
    dot_fd = _open_dir(None, ".dokimos")
    try:
        plans_fd = _open_dir(dot_fd, "plans", create=args.init)
    finally:
        os.close(dot_fd)
    try:
        if args.path:
            print(_check_plan(plans_fd, args.path))
            return 0
        entries: list[tuple[int, str]] = []
        for name in os.listdir(plans_fd):
            if not name.endswith(".md"):
                continue
            try:
                info = os.stat(name, dir_fd=plans_fd, follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode) and safe_file(info, private=False):
                entries.append((info.st_mtime_ns, name))
        entries.sort(reverse=True)
        if not entries:
            print("No saved plans in .dokimos/plans")
        else:
            for _, name in entries[:5]:
                print(f".dokimos/plans/{mask(name).replace(chr(10), ' ')}")
    finally:
        os.close(plans_fd)
    return 0
