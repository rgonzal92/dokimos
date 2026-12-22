"""Use only the current run's own Case Evidence for a complete correction."""

import sqlite3

from dokimos.core import SettingsError
from dokimos.core.config import load_config
from dokimos.core.report import CaseEvidence, Rollout, RunEvidence, load_run, verifies_fix
from dokimos.store import db, findings, observations
from dokimos.store.observations import Link


def _eligible(item: CaseEvidence, latest: int, release: Rollout | None, target: str) -> bool:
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


def _checks(run: RunEvidence, key: str, failures: dict[str, list[CaseEvidence]]) -> list[CaseEvidence]:
    checks = []
    for item in run.linked(key):
        claim, route = item.assessment, item.proof[-1].route
        if not claim.finding:
            if not route or not any(
                old.assessment.actual == claim.actual and old.identity() == item.identity()
                for old in failures.get(route, [])
            ):
                continue
        if not route or route not in failures or item.run != run.run:
            raise SettingsError("Use only confirmed affected Pages from this run.")
        checks.append(item)
    return checks


def _coverage(
    release: Rollout | None, checks: list[CaseEvidence], failures: dict[str, list[CaseEvidence]]
) -> dict[str, list[CaseEvidence]]:
    latest = max(e.finished() for group in failures.values() for e in group)
    target = load_config().app.base_url
    covered: dict[str, list[CaseEvidence]] = {}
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
        and all(any(verifies_fix(old, item) for item in items) for old in failures[route])
    }


def _record(conn: sqlite3.Connection, row: sqlite3.Row, proofs: list[CaseEvidence], original: Link) -> str:
    for item in proofs:
        batch = item.assessment.batch
        if db.meta(conn, "finding:batch:" + batch):
            raise SettingsError("Batch already recorded. Check the latest Finding Status.")
        route = item.proof[-1].route or ""
        link = Link(batch, route, original.trigger, original.dependency, item.digest(), True)
        observations.save(conn, row["finding_id"], link, item.proof[-1].began.at, link.digest)
    last = max(proofs, key=CaseEvidence.finished)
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
    failures: dict[str, list[CaseEvidence]] = {}
    for link in links:
        if link.route != row["route"] and db.meta(conn, findings.route_prefix(conn, link.route) + key) != key:
            raise SettingsError("Affected Page no longer matches. Check the original Finding.")
        failures.setdefault(link.route, []).append(link.evidence())
    status = row["status"]
    evidence = load_run(run)
    checks = _checks(evidence, key, failures)
    covered = _coverage(evidence.deployment, checks, failures)
    missing = [route for route in failures if route not in covered]
    if not missing and status in ("OPEN", "REOPENED"):
        status = _record(conn, row, checks, links[0])
    exercised = list(dict.fromkeys(item.proof[-1].route or "" for item in checks))
    return status, exercised, list(covered), missing
