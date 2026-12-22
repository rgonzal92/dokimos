"""Resolve only the original private batches explicitly linked to a Finding."""

import re
import sqlite3

import msgspec

from dokimos.core import SettingsError
from dokimos.core.models import Finding
from dokimos.core.report import CaseEvidence, load_run
from dokimos.core.sanitize import mask
from dokimos.store import db, findings, navigation


class Link(msgspec.Struct, omit_defaults=True):
    batch: str
    route: str
    trigger: str
    dependency: str
    digest: str
    verified: bool = False

    def evidence(self) -> CaseEvidence:
        saved = load_run(self.batch).assessed(self.batch, current=False)
        if saved.digest() != self.digest:
            raise SettingsError("Original Case Evidence changed. Keep this observation separate.")
        return saved

    def matches(self, original: "Link", evidence: CaseEvidence) -> bool:
        if self.route != original.route and not self.dependency:
            return False
        prior = original.evidence()
        return (
            self.trigger == original.trigger
            and self.dependency == original.dependency
            and prior.verdict == "FAIL"
            and evidence.assessment.actual == prior.assessment.actual
            and evidence.identity() == prior.identity()
        )


def history(conn: sqlite3.Connection, key: str, limit: int, offset: int = 0) -> list[Link]:
    if not re.fullmatch("[0-9a-f]{16}", key):
        raise ValueError
    rows = conn.execute(
        "SELECT value FROM meta WHERE key GLOB ? ORDER BY key LIMIT ? OFFSET ?",
        (f"finding:history:{key}:*", limit, offset),
    )
    return [msgspec.json.decode(row[0], type=Link) for row in rows]


def statuses(conn: sqlite3.Connection, key: str) -> list[tuple[int, str]]:
    rows = conn.execute(
        "SELECT key,value FROM meta WHERE key GLOB ? ORDER BY key", (f"finding:status:{key}:*",)
    )
    return [(0, "OPEN"), *((int(k.split(":")[3]), state) for k, state in rows)]


def transition(conn: sqlite3.Connection, row: sqlite3.Row, state: str, evidence: CaseEvidence) -> None:
    key, before = row["finding_id"], row["status"]
    last, recorded = statuses(conn, key)[-1]
    at = evidence.finished()
    if recorded != before or evidence.proof[0].began.at <= last:
        raise SettingsError("Check the latest Finding Status. Use fresh Case Evidence.")
    db.put(conn, f"finding:status:{key}:{at:020d}:{evidence.assessment.batch}", state)
    if not conn.execute(
        "UPDATE findings SET status=? WHERE finding_id=? AND status=?", (state, key, before)
    ).rowcount:
        raise SettingsError("Finding Status changed. Check the recorded evidence.")


def save(conn: sqlite3.Connection, key: str, link: Link, order: int, delivery: str) -> None:
    db.put(conn, "finding:batch:" + link.batch, f"{key}:{delivery}")
    db.put(conn, f"finding:history:{key}:{order:020d}:{link.batch}", msgspec.json.encode(link).decode())


def _validate(finding: Finding, link: Link, evidence: CaseEvidence) -> None:
    d = evidence.decision
    required = [d.conditions, d.checkpoint, link.trigger]
    if link.dependency:
        required.append(link.dependency)
    if (
        evidence.verdict != "FAIL"
        or any(
            s.strip().casefold() in {"", "unknown", "pending", "unverified", "ambiguous"} for s in required
        )
        or evidence.assessment.actual != finding.symptom
        or finding.ticket_key not in (None, evidence.start.ticket)
        or finding.screenshot_path not in (None, evidence.proof[-1].screenshot)
        or any(
            len(v) > 180 or v != mask(v).strip() or not v.isprintable()
            for v in (link.trigger, link.dependency)
            if v
        )
    ):
        raise SettingsError("Use the confirmed failure, trigger, conditions and original Case Evidence.")


def _associate(conn: sqlite3.Connection, key: str, link: Link, evidence: CaseEvidence) -> None:
    row = findings.get_finding(conn, key)
    original = history(conn, key, 1)
    if (
        not original
        or not row
        or row["route"] != original[0].route
        or not link.matches(original[0], evidence)
    ):
        raise SettingsError("Finding match unconfirmed. Keep this observation separate.")
    if link.route != row["route"]:
        navigation.ensure_page(conn, link.route)
        db.put(conn, "finding:page:" + link.route, link.route.partition("#")[0])
        db.put(conn, findings.route_prefix(conn, link.route) + key, key)
    if row["status"] == "VERIFIED FIXED":
        transition(conn, row, "REOPENED", evidence)
    conn.execute(
        "UPDATE findings SET last_seen_ms=max(last_seen_ms,?) WHERE finding_id=?", (db.now_ms(), key)
    )


def record(
    conn: sqlite3.Connection, finding: Finding, batch: str, trigger: str, dependency: str
) -> tuple[str, str]:
    evidence = load_run(batch).assessed(batch)
    last = evidence.proof[-1]
    route, fingerprint, normalized = findings.prepare(conn, finding)
    if not route or route != last.route or route not in evidence.case.pages:
        raise SettingsError("Use the batch and Page of a confirmed failure.")
    link = Link(batch, route, trigger, dependency, evidence.digest())
    _validate(normalized, link, evidence)
    delivery = db.fingerprint(normalized, link)
    if saved := db.meta(conn, "finding:batch:" + batch):
        key, prior = saved.split(":")
        if prior != delivery:
            raise SettingsError("Recorded batch differs. Keep this observation separate.")
        return key, ""
    candidate = "finding:candidate:" + fingerprint
    possible = db.meta(conn, candidate)
    if row := conn.execute("SELECT finding_id FROM findings WHERE fingerprint=?", (fingerprint,)).fetchone():
        possible = row[0]
    key = evidence.assessment.finding
    if key:
        _associate(conn, key, link, evidence)
    else:
        finding = msgspec.structs.replace(normalized, screenshot_path=last.screenshot)
        key = findings.add_finding(conn, finding, batch=batch)
    if not possible:
        db.put(conn, candidate, key)
    save(conn, key, link, last.began.at if evidence.assessment.finding else 0, delivery)
    return key, possible if possible != key else ""
