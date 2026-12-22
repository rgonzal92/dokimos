"""Command for previewing a Test Plan and for recording, reading and finishing a run."""

import argparse
from functools import partial
from pathlib import Path

from dokimos.core import SettingsError
from dokimos.core.report import (
    ExpectationAuthority,
    Plan,
    decode_record,
    finish_run,
    preview_plan,
    read_report,
    record_event,
)
from dokimos.surface import _assertions, _qa


def run(args: argparse.Namespace, database: Path) -> int:
    if args.finish:
        print(finish_run(args.run).text)
    elif args.record is None:
        _show(args.run)
    elif isinstance(event := decode_record(args.record), Plan):
        print(preview_plan(args.run, event, verify=partial(_assertions.verify, database)))
    else:
        authority = ExpectationAuthority(partial(_qa.review, database))
        if batch := record_event(args.run, event, authority=authority).batch:
            print(batch)
    return 0


def _show(run_id: str) -> None:
    view = read_report(run_id)
    if view.interrupted:
        print("# Interrupted record · BLOCKED · Never replay. Valid prefix only.")
    print(view.text)
    if view.interrupted:
        raise SettingsError("Interrupted report entry. Keep the original journal and never replay.")
