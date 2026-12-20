"""Use only the current run's own Case Evidence for a complete correction."""

import sqlite3

import msgspec

from dokimos.core import SettingsError, report
from dokimos.core.config import load_config
from dokimos.core.run_events import Assessment, Event, Intermittent, Rollout
from dokimos.store import db, findings, observations
from dokimos.store.observations import Evidence, Link


def _sufficient(old: Intermittent | None, new: Intermittent | None) -> bool:
    if not old:
        return True
    return bool(
        new
        and new.threshold >= old.threshold
        and new
        == msgspec.structs.replace(
            old,
            generation=(old.generation[0], new.generation[1]),
            threshold=new.threshold,
            rationale=new.rationale,
        )
    )


def _corrected(old: Evidence, new: Evidence) -> bool:
    before, now = old.proof[-1].began.binding, new.proof[0].began.binding
    if (
        old.verdict != "FAIL"
        or old.identity() != new.identity()
        or old.decision.live != new.decision.live
        or not _sufficient(old.decision.intermittent, new.decision.intermittent)
        or before.record != now.record
        or before.environment != now.environment
        or old.case.dependencies != new.case.dependencies
        or not set(old.case.fix_components) <= set(new.case.fix_components or new.case.dependencies)
    ):
        return False
    if new.deployment:
        parts = new.case.fix_components or new.case.dependencies
        return any(before.components.get(k) != now.components[k] for k in parts)
    old_part, part = old.decision.deployment, new.decision.deployment
    return bool(
        part and (not old_part or part.component == old_part.component) and before.revision != now.revision
    )


def _eligible(item: Evidence, latest: int, release: Rollout | None, target: str) -> bool:
    d, case = item.decision, item.case
    intent = d.confirmed_intent if case.intent == "UNCONFIRMED" else case.intent
    first = item.proof[0].began
    return bool(
        item.verdict == "PASS"
        and intent == "VERIFY FIX"
        and first.at > latest
        and first.binding.environment == target
        and item.proof[-1].route in case.pages
        and release == item.deployment
        and (release.since >= latest if release else d.deployment and d.deployment.observed_ms >= latest)
    )


def _checks(events: list[Event], key: str, run: str, failures: dict[str, list[Evidence]]) -> list[Evidence]:
    latest = {
        e.case: e
        for e in events
        if isinstance(e, Assessment)
        and (e.finding == key or not e.finding and e.conclusion == "contradiction")
    }
    checks = []
    for event in latest.values():
        item = observations.assessed(events, event.batch)
        route = item.proof[-1].route
        if not event.finding:
            if not route or not any(
                old.assessment.actual == event.actual and old.identity() == item.identity()
                for old in failures.get(route, [])
            ):
                continue
        if not route or route not in failures or event.batch.split(".", 2)[-1] != run:
            raise SettingsError("Use only confirmed affected Pages from this run.")
        checks.append(item)
    return checks


def _coverage(
    events: list[Event], checks: list[Evidence], failures: dict[str, list[Evidence]]
) -> dict[str, list[Evidence]]:
    latest = max(e.finished() for group in failures.values() for e in group)
    release = next((e for e in reversed(events) if isinstance(e, Rollout)), None)
    target = load_config().app.base_url
    covered: dict[str, list[Evidence]] = {}
    blocked = set()
    deployment = None
    for item in checks:
        route = item.proof[-1].route or ""
        if not _eligible(item, latest, release, target):
            blocked.add(route)
            continue
        d, b = item.decision, item.proof[0].began.binding
        version = (b.build, d.deployment_fix, d.deployment and (d.deployment.component, b.revision))
        if deployment and deployment != version:
            return {}
        deployment = version
        covered.setdefault(route, []).append(item)
    return {
        route: items
        for route, items in covered.items()
        if route not in blocked
        and all(any(_corrected(old, item) for item in items) for old in failures[route])
    }


def _record(conn: sqlite3.Connection, row: sqlite3.Row, proofs: list[Evidence], original: Link) -> str:
    for item in proofs:
        batch = item.assessment.batch
        if db.meta(conn, "finding:batch:" + batch):
            raise SettingsError("Batch already recorded. Check the latest Finding Status.")
        route = item.proof[-1].route or ""
        link = Link(batch, route, original.trigger, original.dependency, item.digest(), True)
        observations.save(conn, row["finding_id"], link, item.proof[-1].began.at, link.digest)
    last = max(proofs, key=Evidence.finished)
    observations.transition(conn, row, "VERIFIED FIXED", last)
    return "VERIFIED FIXED"


def verify(
    conn: sqlite3.Connection, key: str, run: str, trigger: str, dependency: str
) -> tuple[str, list[str], list[str], list[str]]:
    row = findings.get_finding(conn, key)
    links = [link for link in observations.history(conn, key, -1) if not link.verified]
    if (
        not row
        or not links
        or row["route"] != links[0].route
        or any((link.trigger, link.dependency) != (trigger, dependency) for link in links)
    ):
        raise SettingsError("Check the original Finding, Page, trigger and dependency.")
    failures: dict[str, list[Evidence]] = {}
    for link in links:
        if link.route != row["route"] and db.meta(conn, findings.route_prefix(conn, link.route) + key) != key:
            raise SettingsError("Affected Page no longer matches. Check the original Finding.")
        failures.setdefault(link.route, []).append(link.evidence())
    status = row["status"]
    with report.journal(run, write=False, display_interruption=False) as (events, _):
        checks = _checks(events, key, run, failures)
        covered = _coverage(events, checks, failures)
        missing = [route for route in failures if route not in covered]
        if not missing and status in ("OPEN", "REOPENED"):
            status = _record(conn, row, checks, links[0])
    exercised = list(dict.fromkeys(item.proof[-1].route or "" for item in checks))
    return status, exercised, list(covered), missing
