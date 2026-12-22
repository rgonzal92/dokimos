"""Resolve only the original private batches explicitly linked to a Finding."""

import sqlite3

import msgspec

from dokimos.core import SettingsError
from dokimos.core.models import Finding
from dokimos.core.report import BATCH_ID, DEFAULT_ENV, CaseEvidence, ReportEnv, load_run
from dokimos.core.sanitize import mask
from dokimos.store import db
from dokimos.store.findings._records import SavedFinding, add_finding, finding_fields, get_finding, prepare
from dokimos.store.findings._routes import link_page


class Link(msgspec.Struct, omit_defaults=True):
    batch: str
    route: str
    trigger: str
    dependency: str
    digest: str
    verified: bool = False

    def evidence(self, env: ReportEnv) -> CaseEvidence:
        saved = load_run(self.batch, env=env).assessed(self.batch, current=False)
        if saved.digest(env) != self.digest:
            raise SettingsError("Original Case Evidence changed. Keep this observation separate.")
        return saved

    def matches(self, original: "Link", evidence: CaseEvidence, env: ReportEnv) -> bool:
        if self.route != original.route and not self.dependency:
            return False
        prior = original.evidence(env)
        return (
            self.trigger == original.trigger
            and self.dependency == original.dependency
            and prior.verdict == "FAIL"
            and evidence.assessment.actual == prior.assessment.actual
            and evidence.identity() == prior.identity()
        )


class RecordedFailure(msgspec.Struct, frozen=True):
    finding_id: str
    possible_match: str = ""


class Proof(msgspec.Struct, frozen=True):
    """What one linked batch showed, read from its original journal."""

    case: str
    attempt: int
    revision: str
    record: str
    source: str
    ticket: str | None
    screenshot: str | None
    conditions: str
    checkpoint: str
    expected: str
    actual: str
    steps: str
    match_basis: str


class FindingDetail(msgspec.Struct, frozen=True):
    """A sighting has no Proof when its original evidence is lost or changed."""

    fields: dict[str, str | int]
    states: list[str]
    sightings: list[tuple[Link, Proof | None]]
    more: bool


def history(conn: sqlite3.Connection, key: str, limit: int, offset: int = 0) -> list[Link]:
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


def transition(conn: sqlite3.Connection, row: SavedFinding, state: str, evidence: CaseEvidence) -> None:
    key, before = row.finding_id, row.status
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


def _associate(
    conn: sqlite3.Connection, key: str, link: Link, evidence: CaseEvidence, env: ReportEnv
) -> None:
    row = get_finding(conn, key)
    original = history(conn, key, 1)
    if (
        not original
        or not row
        or row.route != original[0].route
        or not link.matches(original[0], evidence, env)
    ):
        raise SettingsError("Finding match unconfirmed. Keep this observation separate.")
    if link.route != row.route:
        link_page(conn, link.route, key)
    if row.status == "VERIFIED FIXED":
        transition(conn, row, "REOPENED", evidence)
    conn.execute(
        "UPDATE findings SET last_seen_ms=max(last_seen_ms,?) WHERE finding_id=?", (env.now_ms(), key)
    )


def record_failure(
    conn: sqlite3.Connection,
    finding: Finding,
    batch: str,
    trigger: str,
    dependency: str,
    *,
    env: ReportEnv = DEFAULT_ENV,
) -> RecordedFailure:
    if not BATCH_ID.fullmatch(batch):
        raise SettingsError("Invalid --batch. Copy the full batch ID, starting with b., from the Run Report.")
    evidence = load_run(batch, env=env).assessed(batch)
    last = evidence.proof[-1]
    route, fingerprint, normalized = prepare(conn, finding)
    if not route or route != last.route or route not in evidence.case.pages:
        raise SettingsError("Use the batch and Page of a confirmed failure.")
    link = Link(batch, route, trigger, dependency, evidence.digest(env))
    _validate(normalized, link, evidence)
    delivery = db.fingerprint(normalized, link)
    if saved := db.meta(conn, "finding:batch:" + batch):
        key, prior = saved.split(":")
        if prior != delivery:
            raise SettingsError("Recorded batch differs. Keep this observation separate.")
        return RecordedFailure(key)
    candidate = "finding:candidate:" + fingerprint
    possible = db.meta(conn, candidate)
    if row := conn.execute("SELECT finding_id FROM findings WHERE fingerprint=?", (fingerprint,)).fetchone():
        possible = row[0]
    key = evidence.assessment.finding
    if key:
        _associate(conn, key, link, evidence, env)
    else:
        finding = msgspec.structs.replace(normalized, screenshot_path=last.screenshot)
        key = add_finding(conn, finding, batch=batch, env=env)
    if not possible:
        db.put(conn, candidate, key)
    save(conn, key, link, last.began.at if evidence.assessment.finding else 0, delivery)
    return RecordedFailure(key, possible if possible != key else "")


def _proof(link: Link, env: ReportEnv) -> Proof | None:
    try:
        saved = link.evidence(env)
    except (OSError, ValueError):
        return None
    d, a, last = saved.decision, saved.assessment, saved.proof[-1]
    return Proof(
        case=a.case,
        attempt=a.attempt,
        revision=last.began.binding.revision,
        record=last.began.binding.record,
        source=d.source,
        ticket=saved.start.ticket,
        screenshot=last.screenshot,
        conditions=d.conditions,
        checkpoint=d.checkpoint,
        expected=d.expected,
        actual=a.actual,
        steps=d.note,
        match_basis=a.match_basis,
    )


def finding_detail(
    conn: sqlite3.Connection, key: str, limit: int, offset: int = 0, *, env: ReportEnv = DEFAULT_ENV
) -> FindingDetail | None:
    if not (fields := finding_fields(conn, key)):
        return None
    links = history(conn, key, limit + 1, offset)
    states = [state for _, state in statuses(conn, key)]
    seen = [(link, _proof(link, env)) for link in links[:limit]]
    return FindingDetail(fields, states, seen, len(links) > limit)
