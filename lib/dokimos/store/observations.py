"""Resolve only the original private batches explicitly linked to a Finding."""

import re
import sqlite3
from hashlib import sha256
from pathlib import Path

import msgspec

from dokimos.core import SettingsError, grading, report
from dokimos.core.files import read_regular
from dokimos.core.models import Finding
from dokimos.core.run_events import Assessment, Case, Decision, Event, Observation, Rollout, Start
from dokimos.core.sanitize import mask
from dokimos.store import db, findings, navigation


class Evidence(msgspec.Struct):
    start: Start
    case: Case
    decision: Decision
    proof: list[Observation]
    assessment: Assessment
    verdict: str
    deployment: Rollout | None

    def finished(self) -> int:
        last = self.proof[-1]
        return last.began.at + last.duration_ms

    def digest(self) -> str:
        folder = report.path(self.assessment.batch.split(".", 2)[2], False).parent
        remaining = 64 * 1024 * 1024
        images = []
        for item in self.proof:
            for filename in (item.screenshot, item.last_clean and item.last_clean[1]):
                if not filename:
                    continue
                path = Path(filename)
                if path.parent != folder or path.suffix != ".png":
                    raise ValueError
                data = read_regular(path, limit=remaining)
                if not data.startswith(b"\x89PNG\r\n\x1a\n"):
                    raise ValueError
                remaining -= len(data)
                images.append(sha256(data).hexdigest())
        return db.fingerprint(self, images)

    def identity(self) -> tuple[object, ...]:
        d = self.decision
        live = d.live
        return (
            d.expected,
            d.source,
            d.conditions,
            d.checkpoint,
            self.case.transition,
            self.case.protected,
            sorted(self.case.shared),
            sorted(self.case.prerequisites),
            d.general and (d.general.application, d.general.role, d.general.prerequisites),
            live
            and (
                live.account,
                live.agency,
                live.role,
                live.state,
                live.flags,
                live.settings,
                live.comparison,
            ),
        )


def load(batch: str, *, current: bool = True) -> Evidence:
    if not re.fullmatch(r"b\.[0-9a-f]{12}\..+", batch):
        raise ValueError
    with report.journal(batch.split(".", 2)[2], write=False, display_interruption=False) as (events, _):
        return assessed(events, batch, current=current)


def assessed(events: list[Event], batch: str, *, current: bool = True) -> Evidence:
    start = events[0]
    if not isinstance(start, Start) or not start.started_ms:
        raise ValueError
    (a,) = [e for e in events if isinstance(e, Assessment) and e.batch == batch]
    (case,) = [c for c in start.cases if c.id == a.case]
    history = events[: events.index(a) + 1]
    releases, attempts = grading.timeline(start, history, case)
    (attempt,) = [entry for entry in attempts if entry.assessment == a]
    release = releases[attempt.epoch - 1] if attempt.epoch else None
    decision, proof = attempt.decision, attempt.proof
    if not proof or proof[-1].began.binding.batch != batch:
        raise ValueError
    verdict = grading.grade(start, case, decision, proof, a, release)
    if current and verdict == "PASS":
        result = grading.outcome(start, case, events, {}, grading.current_revision(start, events), [])
        if result != "PASS" or any(
            isinstance(e, Decision) and e.case == case.id and e.rule not in ("Prerequisite", "Preparation")
            for e in events[len(history) :]
        ):
            verdict = "BLOCKED"
    return Evidence(start, case, decision, proof, a, verdict, release)


class Link(msgspec.Struct, omit_defaults=True):
    batch: str
    route: str
    trigger: str
    dependency: str
    digest: str
    verified: bool = False

    def evidence(self) -> Evidence:
        saved = load(self.batch, current=False)
        if saved.digest() != self.digest:
            raise SettingsError("Original Case Evidence changed. Keep this observation separate.")
        return saved

    def matches(self, original: "Link", evidence: Evidence) -> bool:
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


def transition(conn: sqlite3.Connection, row: sqlite3.Row, state: str, evidence: Evidence) -> None:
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


def _validate(finding: Finding, link: Link, evidence: Evidence) -> None:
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


def _associate(conn: sqlite3.Connection, key: str, link: Link, evidence: Evidence) -> None:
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
    evidence = load(batch)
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
