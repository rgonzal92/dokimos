"""Deduplicated findings for one local application."""

import re
import secrets
import sqlite3

import msgspec
from blake3 import blake3

from dokimos.core import SettingsError
from dokimos.core.endpoints import normalize_route
from dokimos.core.models import Finding
from dokimos.core.sanitize import mask
from dokimos.store.db import fingerprint as digest
from dokimos.store.db import meta, now_ms
from dokimos.store.navigation import ensure_page, legacy_routes, mapped_route


def _endpoint(value: str) -> str:
    parts = value.split()
    if len(parts) == 1:
        return normalize_route(parts[0])
    return " ".join((parts[0].upper(), normalize_route(parts[1]), *parts[2:]))


def _mapped(conn: sqlite3.Connection, route: str) -> bool:
    base = route.partition("#")[0]
    return ":id" in base and bool(
        meta(conn, "finding:legacy:" + base)
        or base in msgspec.json.decode(legacy_routes(conn), type=set[str])
    )


def _fingerprint(conn: sqlite3.Connection, route: str | None, values: dict[str, object]) -> str:
    if not route:
        return secrets.token_hex(32)
    terms = re.findall(r"\w+", str(values["title"]).casefold())
    key = (route, values["endpoint"], values["http_status"], terms)
    if _mapped(conn, route):
        return blake3(msgspec.json.encode(("mapped", *key))).hexdigest() + ":mapped"
    return blake3(msgspec.json.encode(key)).hexdigest()


def finding_route(conn: sqlite3.Connection, value: str) -> str | None:
    path, _, fragment = value.partition("#")
    route = mapped_route(conn, path)
    return route + "#" + fragment if route and fragment else route


def prepare(conn: sqlite3.Connection, finding: Finding) -> tuple[str | None, str, Finding]:
    values = {
        k: mask(v).strip() if isinstance(v, str) else v for k, v in msgspec.structs.asdict(finding).items()
    }
    if not all(values[k] for k in ("route", "title", "symptom", "severity")):
        raise ValueError("A route, title, symptom and severity are required")
    if finding.http_status is not None and not 100 <= finding.http_status <= 599:
        raise ValueError("Expected an HTTP status between 100 and 599")
    route = finding_route(conn, values["route"])
    if values["endpoint"]:
        values["endpoint"] = _endpoint(values["endpoint"])
    return route, _fingerprint(conn, route, values), msgspec.structs.replace(finding, **values)


def add_finding(conn: sqlite3.Connection, finding: Finding, *, batch: str = "") -> str:
    route, fingerprint, normalized = prepare(conn, finding)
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
            "ts": now_ms(),
        },
    ).fetchone()
    if row is None:
        raise SettingsError("Finding conflict. Keep this observation separate in the Run Report.")
    return str(row[0])


_FINDINGS = """SELECT f.*, coalesce(p.route_pattern, 'Page unknown') AS route
               FROM findings f LEFT JOIN pages p ON f.page_id=p.page_id AND
               (f.fingerprint GLOB '*:mapped' OR NOT EXISTS (
                   SELECT 1 FROM meta WHERE key='finding:legacy:' ||
                      substr(p.route_pattern,1,instr(p.route_pattern||'#','#')-1)
                   UNION ALL SELECT 1 FROM json_each(?) WHERE value=
                      substr(p.route_pattern,1,instr(p.route_pattern||'#','#')-1)))"""


def list_findings(conn: sqlite3.Connection, limit: int = -1, offset: int = 0) -> list[sqlite3.Row]:
    return conn.execute(
        _FINDINGS + " ORDER BY last_seen_ms DESC, f.id DESC LIMIT ? OFFSET ?",
        (legacy_routes(conn), limit, offset),
    ).fetchall()


def get_finding(conn: sqlite3.Connection, finding_id: str) -> sqlite3.Row | None:
    row: sqlite3.Row | None = conn.execute(
        _FINDINGS + " WHERE finding_id = ?", (legacy_routes(conn), finding_id)
    ).fetchone()
    return row


def search_findings(
    conn: sqlite3.Connection, query: str, limit: int = -1, offset: int = 0
) -> list[sqlite3.Row]:
    terms = re.findall(r"\w+", query)
    if not terms:
        return []
    return conn.execute(
        _FINDINGS + " JOIN findings_fts ON findings_fts.rowid = f.id WHERE findings_fts MATCH ?"
        " ORDER BY rank, f.id DESC LIMIT ? OFFSET ?",
        (legacy_routes(conn), " ".join(f'"{word}"' for word in terms), limit, offset),
    ).fetchall()


def route_prefix(conn: sqlite3.Connection, route: str) -> str:
    return "finding:route:" + digest(route, _mapped(conn, route)) + ":"


def open_findings_for_page(
    conn: sqlite3.Connection, route: str, limit: int, offset: int = 0
) -> list[sqlite3.Row]:
    filters = """
        WHERE (p.route_pattern=? OR f.finding_id IN (SELECT value FROM meta WHERE key GLOB ?))
          AND status IN ('OPEN', 'REOPENED')
        ORDER BY last_seen_ms DESC, f.id DESC LIMIT ? OFFSET ?"""
    prefix = route_prefix(conn, route)
    return conn.execute(
        _FINDINGS + filters, (legacy_routes(conn), route, prefix + "*", limit, offset)
    ).fetchall()
