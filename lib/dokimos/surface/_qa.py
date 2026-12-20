"""Check a new decision or observation against the reviewed scope, leaving history intact."""

import sqlite3
from pathlib import Path

from dokimos.core import SettingsError
from dokimos.core.config import load_config
from dokimos.core.report import same_attempt
from dokimos.core.run_events import Assessment, Batch, Case, Decision, Event, Input, Start
from dokimos.store import db


def current(database: Path, case: Case, decision: Decision) -> bool:
    from dokimos.store.codemap_store import read_declarations

    live = decision.general
    if not live or len(case.pages) != 1 or case.criteria != [decision.expected]:
        return False
    try:
        with db.snapshot(database) as conn:
            for entry, label in read_declarations(conn, load_config()):
                f = entry.fact
                if label == "expected" and f.general and entry.grant == decision.source:
                    return (
                        case.pages[0] in entry.supported
                        and f.target == decision.expected
                        and (f.role, f.build, f.general.application)
                        == (live.role, live.build, live.application)
                        and set(f.general.prerequisites) <= set(live.prerequisites)
                        and (case.intent != "UNCONFIRMED" or bool(decision.confirmed_intent))
                        and (f.target != "Persist" or case.transition)
                    )
    except (OSError, ValueError, sqlite3.Error):
        return False
    return False


def review(database: Path, events: list[Event], event: Input) -> None:
    if not events or not isinstance(events[0], Start) or not isinstance(event, (Decision, Batch, Assessment)):
        return
    if isinstance(event, (Batch, Assessment)):
        prior = (e for e in reversed(events) if isinstance(e, Decision) and same_attempt(e, event))
        active = next(prior, None)
    else:
        active = event
    if not active or not active.general:
        return
    case = next((c for c in events[0].cases if c.id == event.case), None)
    valid = active.rule == "Current" and case and current(database, case, active)
    gap = "General QA Requirement unavailable or outside scope. Verify approval and conditions."
    if isinstance(event, Batch):
        if not valid or event.revision != active.general.build:
            raise SettingsError(gap)
    elif isinstance(event, Decision) and not valid:
        event.rule = "Gap"
        event.note += " " + gap
    elif isinstance(event, Assessment) and (not valid or event.general != active.general):
        event.decisive = False
        event.actual += " " + gap
