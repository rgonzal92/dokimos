"""Use only the current run's own Case Evidence for a complete correction."""

import sqlite3

import msgspec

from dokimos.core import SettingsError
from dokimos.core.endpoints import page_route
from dokimos.core.report import (
    DEFAULT_ENV,
    CaseEvidence,
    ReportEnv,
    Rollout,
    RunEvidence,
    case_rollout,
    load_run,
    verifies_fix,
)
from dokimos.store import db
from dokimos.store.findings._history import Link, history, save, transition
from dokimos.store.findings._records import SavedFinding, get_finding
from dokimos.store.findings._routes import route_prefix


class Verification(msgspec.Struct, frozen=True):
    status: str
    exercised: list[str]
    covered: list[str]
    missing: list[str]


def _fresh(item: CaseEvidence, latest: int, release: Rollout | None) -> bool:
    if release:
        return release.since >= latest
    if item.uses_config():
        return item.start.started_ms >= latest
    proof = item.decision.deployment
    return bool(proof and proof.observed_ms >= latest)


def _page(item: CaseEvidence) -> str:
    return page_route(item.proof[-1].route or "")


def _eligible(item: CaseEvidence, latest: int, release: Rollout | None, target: str) -> bool:
    d, case = item.decision, item.case
    intent = d.confirmed_intent if case.intent == "UNCONFIRMED" else case.intent
    first = item.proof[0].began
    return bool(
        item.verdict == "PASS"
        and intent == "VERIFY FIX"
        and first.at > latest
        and first.binding.environment == target
        and _page(item) in map(page_route, case.pages)
        and release == item.deployment
        and _fresh(item, latest, release)
    )


def _checks(run: RunEvidence, key: str, failures: dict[str, list[CaseEvidence]]) -> list[CaseEvidence]:
    checks = []
    for item in run.linked(key):
        claim, route = item.assessment, _page(item)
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
    release: Rollout | None, checks: list[CaseEvidence], failures: dict[str, list[CaseEvidence]], target: str
) -> dict[str, list[CaseEvidence]]:
    latest = max(e.finished() for group in failures.values() for e in group)
    covered: dict[str, list[CaseEvidence]] = {}
    blocked = set()
    deployment = None
    for item in checks:
        route = _page(item)
        if not _eligible(item, latest, case_rollout(item.start, item.case, release), target):
            blocked.add(route)
            continue
        d, b = item.decision, item.proof[0].began.binding
        single = (
            ("config", b.revision)
            if item.uses_config()
            else ((d.deployment.component, b.revision) if d.deployment else None)
        )
        version = (b.build, d.deployment_fix, single)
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


def _record(
    conn: sqlite3.Connection, row: SavedFinding, proofs: list[CaseEvidence], original: Link, env: ReportEnv
) -> str:
    for item in proofs:
        batch = item.assessment.batch
        if db.meta(conn, "finding:batch:" + batch):
            raise SettingsError("Batch already recorded. Check the latest Finding Status.")
        route = item.proof[-1].route or ""
        link = Link(batch, route, original.trigger, original.dependency, item.digest(env), True)
        save(conn, row.finding_id, link, item.proof[-1].began.at, link.digest)
    last = max(proofs, key=CaseEvidence.finished)
    transition(conn, row, "VERIFIED FIXED", last)
    return "VERIFIED FIXED"


def verify_finding(
    conn: sqlite3.Connection,
    key: str,
    run: str,
    trigger: str,
    dependency: str,
    *,
    env: ReportEnv = DEFAULT_ENV,
) -> Verification:
    """Save only a complete fix. The run can still be recording, so read it again before saving."""
    row = get_finding(conn, key)
    links = [link for link in history(conn, key, -1) if not link.verified] if row else []
    if (
        not row
        or not links
        or row.route != links[0].route
        or any((link.trigger, link.dependency) != (trigger, dependency) for link in links)
    ):
        raise SettingsError("Check the original Finding, Page, trigger and dependency.")
    failures: dict[str, list[CaseEvidence]] = {}
    for link in links:
        if link.route != row.route and db.meta(conn, route_prefix(conn, link.route) + key) != key:
            raise SettingsError("Affected Page no longer matches. Check the original Finding.")
        failures.setdefault(page_route(link.route), []).append(link.evidence(env))
    status = row.status
    evidence = load_run(run, env=env)
    checks = _checks(evidence, key, failures)
    covered = _coverage(evidence.deployment, checks, failures, env.target())
    missing = [route for route in failures if route not in covered]
    if not missing and status in ("OPEN", "REOPENED"):
        status = _record(conn, row, checks, links[0], env)
        if load_run(run, env=env) != evidence:
            raise SettingsError("Run Report changed during verification. Run finding verify again.")
    exercised = list(dict.fromkeys(map(_page, checks)))
    return Verification(status, exercised, list(covered), missing)
