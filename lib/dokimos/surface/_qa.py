"""Check a new decision or observation against the reviewed scope, leaving history intact."""

import re
import sqlite3
from pathlib import Path

from dokimos.core import SettingsError
from dokimos.core.config import load_config
from dokimos.core.report import (
    Assessment,
    Batch,
    Case,
    Decision,
    Event,
    Input,
    Review,
    Start,
    activity_batch,
    same_attempt,
)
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


def _jira_gap(start: Start, case: Case, decision: Decision) -> str:
    from dokimos.jira.client import read_ticket

    key = start.ticket
    if (
        decision.general
        or case.criteria != [decision.expected]
        or (case.intent == "UNCONFIRMED" and not decision.confirmed_intent)
        or not decision.source.startswith("jira https://")
        or decision.source.split()[2:3] != [key]
        or decision.rule != "Current"
    ):
        return "Jira criterion outside this case or ticket."
    try:
        ticket = read_ticket(key, load_config().jira)
    except (OSError, ValueError):
        return "Jira settings unavailable."
    if not ticket.site or not decision.source.startswith(f"jira {ticket.site} "):
        return "Cannot verify the Jira site and issue."
    for claim in ticket.claims:
        if claim.expected != decision.expected:
            continue
        if claim.status == "Conflict":
            return "Conflicting Jira criteria. Clarify this rule."
        if claim.status == "Approved" and claim.source == decision.source:
            return ""
        if claim.status == "Lead" and claim.source == decision.source.rpartition(" ")[0]:
            return "Jira source no longer approved or unclear."
    return "Jira criterion or its sources changed. Review the original case."


def _rule(database: Path, start: Start, events: list[Event], event: Review) -> None:
    target = None if event.item else activity_batch(events, event)
    key = target.case if target else start.requirements.get(event.item)
    case = next((c for c in start.cases if c.id == key), None)
    rule = next((e for e in reversed(events) if isinstance(e, Decision) and e.case == key), None)
    if not rule or not case or rule.rule != "Current" or not rule.verified:
        raise SettingsError(
            "Use review.source rule only for a bound requirement with a verified current rule."
        )
    if target and (
        rule.attempt != target.attempt or event.resolved[0].partition(" in ")[0] not in rule.expected.lower()
    ):
        raise SettingsError("Use a current rule explicitly covering this activity and attempt.")
    if event.evidence != rule.expected:
        raise SettingsError("Copy review.evidence from the approved decision.expected.")
    if event.reference != rule.source:
        raise SettingsError("Copy review.reference from the approved decision.source.")
    if rule.general and current(database, case, rule):
        return
    if rule.source.startswith("jira https://") and not _jira_gap(start, case, rule):
        return
    raise SettingsError("Current approved source required for this item.")


def review(database: Path, events: list[Event], event: Input) -> None:
    if not events or not isinstance(events[0], Start):
        return
    if isinstance(event, Batch) and event.visit:
        from dokimos.store.navigation import verify_route

        if event.visit.generation:
            raise SettingsError("Omit batch.visit.generation. Dokimos verifies the current map.")
        with db.snapshot(database) as conn:
            event.visit.generation = verify_route(conn, event.visit, load_config().app.base_url)
    if isinstance(event, Review) and event.source == "rule":
        _rule(database, events[0], events, event)
    if isinstance(event, (Decision, Batch, Assessment)):
        _check(database, events[0], events, event)


def _check(database: Path, start: Start, events: list[Event], event: Decision | Batch | Assessment) -> None:
    if isinstance(event, (Batch, Assessment)):
        prior = (e for e in reversed(events) if isinstance(e, Decision) and same_attempt(e, event))
        active = next(prior, None)
    else:
        active = event
    case = next((c for c in start.cases if c.id == event.case), None)
    if not active or not case or event.case not in start.selected:
        return
    if re.search(r"(?i)\bjira\b", active.source):
        gap = _jira_gap(start, case, active)
    elif active.general and (
        active.rule != "Current"
        or not current(database, case, active)
        or (isinstance(event, Batch) and event.revision != active.general.build)
        or (isinstance(event, Assessment) and event.general != active.general)
    ):
        gap = "General QA Requirement unavailable or outside scope. Verify approval and conditions."
    else:
        return
    if not gap:
        return
    if isinstance(event, Batch):
        raise SettingsError(gap)
    if isinstance(event, Decision):
        if event.rule != "Stale Case":
            event.rule = "Gap"
        event.note += " " + gap
    else:
        event.decisive = False
        event.actual += " " + gap
