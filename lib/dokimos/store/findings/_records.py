"""Save and read deduplicated Findings for one local application."""

import re
import secrets
import sqlite3
from collections.abc import Mapping

import msgspec
from blake3 import blake3

from dokimos.core import SettingsError
from dokimos.core.endpoints import normalize_route
from dokimos.core.models import HTTP_STATUSES, Finding
from dokimos.core.report import DEFAULT_ENV, ReportEnv
from dokimos.core.sanitize import mask
from dokimos.store.db import fingerprint as digest
from dokimos.store.findings._routes import finding_route, is_mapped, legacy_routes, route_prefix
from dokimos.store.navigation import ensure_page


class SavedFinding(msgspec.Struct, frozen=True):
    finding_id: str
    page_id: int | None
    severity: str
    status: str
    title: str
    route: str


def _endpoint(value: str) -> str:
    parts = value.split()
    if len(parts) == 1:
        return normalize_route(parts[0])
    return " ".join((parts[0].upper(), normalize_route(parts[1]), *parts[2:]))


def _fingerprint(conn: sqlite3.Connection, route: str | None, values: Mapping[str, object]) -> str:
    if not route:
        return secrets.token_hex(32)
    terms = re.findall(r"\w+", str(values["title"]).casefold())
    key = (route, values["endpoint"], values["http_status"], terms)
    if is_mapped(conn, route):
        return blake3(msgspec.json.encode(("mapped", *key))).hexdigest() + ":mapped"
    return blake3(msgspec.json.encode(key)).hexdigest()


def prepare(conn: sqlite3.Connection, finding: Finding) -> tuple[str | None, str, Finding]:
    values = {
        k: mask(v).strip() if isinstance(v, str) else v for k, v in msgspec.structs.asdict(finding).items()
    }
    if not all(values[k] for k in ("route", "title", "symptom", "severity")):
        raise ValueError("A route, title, symptom and severity are required")
    if finding.http_status is not None and finding.http_status not in HTTP_STATUSES:
        raise ValueError("Expected an HTTP status between 100 and 599")
    route = finding_route(conn, values["route"])
    if values["endpoint"]:
        values["endpoint"] = _endpoint(values["endpoint"])
    return route, _fingerprint(conn, route, values), msgspec.structs.replace(finding, **values)


def insert_finding(
    conn: sqlite3.Connection,
    route: str | None,
    fingerprint: str,
    normalized: Finding,
    *,
    batch: str = "",
    env: ReportEnv = DEFAULT_ENV,
) -> str:
    if batch:
        fingerprint = digest(fingerprint, batch) + ":" + fingerprint
    row = conn.execute(
        """INSERT INTO findings(finding_id, fingerprint, page_id, ticket_key, severity, title, symptom,
                                endpoint, http_status, screenshot_path, first_seen_ms, last_seen_ms)
           VALUES (:finding_id, :fingerprint, :page_id, :ticket_key, :severity, :title, :symptom,
                   :endpoint, :http_status, :screenshot_path, :ts, :ts)
           ON CONFLICT(fingerprint) DO UPDATE SET
             last_seen_ms = max(findings.last_seen_ms, excluded.last_seen_ms),
             severity = excluded.severity,
             screenshot_path = coalesce(excluded.screenshot_path, findings.screenshot_path)
           WHERE :legacy AND findings.symptom = excluded.symptom
             AND findings.ticket_key IS excluded.ticket_key
           RETURNING finding_id""",
        {
            **msgspec.structs.asdict(normalized),
            "legacy": not batch,
            "page_id": ensure_page(conn, route) if route else None,
            "fingerprint": fingerprint,
            "finding_id": fingerprint[:16],
            "ts": env.now_ms(),
        },
    ).fetchone()
    if row is None:
        raise SettingsError("Finding conflict. Keep this observation separate in the Run Report.")
    return str(row[0])


def add_finding(conn: sqlite3.Connection, finding: Finding, *, env: ReportEnv = DEFAULT_ENV) -> str:
    route, fingerprint, normalized = prepare(conn, finding)
    return insert_finding(conn, route, fingerprint, normalized, env=env)


_FINDINGS = """SELECT f.*, coalesce(p.route_pattern, 'Page unknown') AS route
               FROM findings f LEFT JOIN pages p ON f.page_id=p.page_id AND
               (f.fingerprint GLOB '*:mapped' OR NOT EXISTS (
                   SELECT 1 FROM meta WHERE key='finding:legacy:' ||
                      substr(p.route_pattern,1,instr(p.route_pattern||'#','#')-1)
                   UNION ALL SELECT 1 FROM json_each(?) WHERE value=
                      substr(p.route_pattern,1,instr(p.route_pattern||'#','#')-1)))"""


def _rows(conn: sqlite3.Connection, tail: str, *values: object) -> list[dict[str, str | int | None]]:
    return [dict(row) for row in conn.execute(_FINDINGS + tail, (legacy_routes(conn), *values))]


def _select(conn: sqlite3.Connection, tail: str, *values: object) -> list[SavedFinding]:
    return [msgspec.convert(row, SavedFinding) for row in _rows(conn, tail, *values)]


def list_findings(conn: sqlite3.Connection, limit: int = -1, offset: int = 0) -> list[SavedFinding]:
    return _select(conn, " ORDER BY last_seen_ms DESC, f.id DESC LIMIT ? OFFSET ?", limit, offset)


def get_finding(conn: sqlite3.Connection, finding_id: str) -> SavedFinding | None:
    return next(iter(_select(conn, " WHERE finding_id = ?", finding_id)), None)


def finding_fields(conn: sqlite3.Connection, finding_id: str) -> dict[str, str | int]:
    """Return every saved value to display. An unknown ID has none."""
    rows = _rows(conn, " WHERE finding_id = ?", finding_id)
    return {name: value for row in rows for name, value in row.items() if value is not None}


def search_findings(
    conn: sqlite3.Connection, query: str, limit: int = -1, offset: int = 0
) -> list[SavedFinding]:
    terms = " ".join(f'"{word}"' for word in re.findall(r"\w+", query))
    if not terms:
        return []
    tail = """ JOIN findings_fts ON findings_fts.rowid = f.id WHERE findings_fts MATCH ?
        ORDER BY rank, f.id DESC LIMIT ? OFFSET ?"""
    return _select(conn, tail, terms, limit, offset)


_ON_PAGE = (
    " WHERE (p.route_pattern=? OR f.finding_id IN (SELECT value FROM meta WHERE key GLOB ?)) AND status "
)


def open_findings_for_page(
    conn: sqlite3.Connection, route: str, limit: int, offset: int = 0
) -> list[SavedFinding]:
    tail = _ON_PAGE + "IN ('OPEN','REOPENED') ORDER BY last_seen_ms DESC, f.id DESC LIMIT ? OFFSET ?"
    return _select(conn, tail, route, route_prefix(conn, route) + "*", limit, offset)


def page_findings(conn: sqlite3.Connection, route: str) -> tuple[list[SavedFinding], list[SavedFinding]]:
    """Every active Finding on a Page, then every one verified as fixed, each newest first."""
    tail = _ON_PAGE + "='VERIFIED FIXED' ORDER BY last_seen_ms DESC, f.id DESC"
    fixed = _select(conn, tail, route, route_prefix(conn, route) + "*")
    return open_findings_for_page(conn, route, -1), fixed
