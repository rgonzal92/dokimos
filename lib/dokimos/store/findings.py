"""Deduplicated findings for one local application."""

import re
import sqlite3
from urllib.parse import urlsplit

import msgspec
from blake3 import blake3

from dokimos.core.models import Finding
from dokimos.core.sanitize import mask
from dokimos.store.db import now_ms
from dokimos.store.navigation import ensure_page

_ID = re.compile(r"\d+|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)


def normalize_route(value: str) -> str:
    url = urlsplit(value)
    parts = [":id" if _ID.fullmatch(p) else p for p in url.path.split("/") if p]
    return "/" + "/".join(parts) + (f"#{url.fragment}" if url.fragment else "")


def _endpoint(value: str) -> str:
    parts = value.split()
    if len(parts) == 1:
        return normalize_route(parts[0])
    return " ".join((parts[0].upper(), normalize_route(parts[1]), *parts[2:]))


def add_finding(conn: sqlite3.Connection, finding: Finding) -> str:
    values = {
        k: mask(v).strip() if isinstance(v, str) else v for k, v in msgspec.structs.asdict(finding).items()
    }
    if not all(values[k] for k in ("route", "title", "symptom", "severity")):
        raise ValueError("A route, title, symptom and severity are required")
    if finding.http_status is not None and not 100 <= finding.http_status <= 599:
        raise ValueError("Expected an HTTP status between 100 and 599")
    route = normalize_route(values["route"])
    if values["endpoint"]:
        values["endpoint"] = _endpoint(values["endpoint"])
    terms = re.findall(r"\w+", values["title"].casefold())
    fingerprint = blake3(
        msgspec.json.encode((route, values["endpoint"], finding.http_status, terms))
    ).hexdigest()
    row = conn.execute(
        """INSERT INTO findings(finding_id, fingerprint, page_id, ticket_key, severity, title, symptom,
                                endpoint, http_status, screenshot_path, first_seen_ms, last_seen_ms)
           VALUES (:finding_id, :fingerprint, :page_id, :ticket_key, :severity, :title, :symptom,
                   :endpoint, :http_status, :screenshot_path, :ts, :ts)
           ON CONFLICT(fingerprint) DO UPDATE SET
             last_seen_ms = max(findings.last_seen_ms, excluded.last_seen_ms),
             symptom = excluded.symptom, severity = excluded.severity,
             ticket_key = coalesce(excluded.ticket_key, findings.ticket_key),
             screenshot_path = coalesce(excluded.screenshot_path, findings.screenshot_path)
           RETURNING finding_id""",
        {
            **values,
            "page_id": ensure_page(conn, route),
            "fingerprint": fingerprint,
            "finding_id": fingerprint[:16],
            "ts": now_ms(),
        },
    ).fetchone()
    return str(row[0])


_FINDINGS = """SELECT f.*, p.route_pattern AS route FROM findings f LEFT JOIN pages p USING(page_id)"""


def list_findings(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(_FINDINGS + " ORDER BY last_seen_ms DESC, f.id DESC").fetchall()


def get_finding(conn: sqlite3.Connection, finding_id: str) -> sqlite3.Row | None:
    row: sqlite3.Row | None = conn.execute(_FINDINGS + " WHERE finding_id = ?", (finding_id,)).fetchone()
    return row


def search_findings(conn: sqlite3.Connection, query: str) -> list[sqlite3.Row]:
    terms = re.findall(r"\w+", query)
    if not terms:
        return []
    return conn.execute(
        _FINDINGS
        + " JOIN findings_fts ON findings_fts.rowid = f.id WHERE findings_fts MATCH ? ORDER BY rank",
        (" ".join(f'"{word}"' for word in terms),),
    ).fetchall()


def open_findings_for_page(conn: sqlite3.Connection, page_id: int, limit: int = 5) -> list[tuple[str, str]]:
    sql = """SELECT finding_id,title FROM findings WHERE page_id=? AND status='OPEN'
             ORDER BY last_seen_ms DESC LIMIT ?"""
    return [(ident, title) for ident, title in conn.execute(sql, (page_id, limit))]
