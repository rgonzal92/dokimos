"""Keep unanswered attachment questions visible when only Jira metadata is available."""

import hashlib
import re

import msgspec

from dokimos.core.config import Jira
from dokimos.core.files import read_allowlist
from dokimos.core.sanitize import fence

from ._criteria import origin
from .client import Runner, _call, ticket_key

_MANUAL = "still, excerpt or timestamped description"
_MEDIA = {
    "image/png": ((".png",), "still"),
    "image/jpeg": ((".jpg", ".jpeg"), "still"),
    "text/plain": ((".txt",), "excerpt"),
    "video/mp4": ((".mp4",), "timestamped description"),
}


def attachment_gap(
    jira: Jira,
    target: str,
    site: str | None,
    ident: str | None,
    question: str | None,
    *,
    run: Runner | None = None,
) -> str:
    project = jira.project_key.upper()
    key = ticket_key(target, jira) if project else ""
    follow_up = _MANUAL
    reason = "Attachment access disabled for this site or project."
    if (
        not question
        or not re.fullmatch(r"[\w ?:!(),'-]{1,240}", question)
        or not any(map(str.isalpha, question))
    ):
        return "Gap. Name one short question without links. No Jira access. Continue independent checks."
    if not ident or not re.fullmatch("[1-9][0-9]{0,18}", ident):
        reason = "Supply a numeric attachment ID."
    elif not site or not re.fullmatch(r"https://[a-z0-9.-]+", site):
        reason = "Supply the approved HTTPS Jira site."
    elif 0 < len(key) <= 100 and key.partition("-")[0] == project and _enabled(site, project):
        reason, follow_up = _lookup(jira, key, site, ident, run)
    return (
        f"Gap. {reason} The Guard limits this check to metadata only. Continue independent checks. "
        f"At the end ask for the smallest relevant {follow_up}.\n{fence(question)}"
    )


def _enabled(site: str, project: str) -> bool:
    try:
        grants = read_allowlist("jira.allow")
    except (ValueError, OSError):
        return False
    grant = f"jira {site} {project} attachments"
    return hashlib.sha256(grant.encode()).hexdigest() in grants


def _lookup(jira: Jira, key: str, site: str, ident: str, run: Runner | None) -> tuple[str, str]:
    def read(*args: str) -> object:
        raw, _ = _call(["jira", "workitem", *args], min(jira.ticket_timeout_seconds, 30), run)
        if not raw or len(raw.encode()) > 15_000:
            raise ValueError("Attachment metadata unavailable or too large")
        return msgspec.json.decode(raw)

    def member(rows: object) -> dict[str, object]:
        if not isinstance(rows, list):
            raise ValueError("Missing attachment list")
        (row,) = (r for r in rows if isinstance(r, dict) and str(r.get("id")) == ident)
        if row.get("issueKey", key) != key:
            raise ValueError("Attachment issue mismatch")
        return row

    unverified = "Unverified issue or attachment.", _MANUAL
    try:
        issue = read("view", key, "--json", "--fields", "attachment")
        if not isinstance(issue, dict) or origin(issue, key) != site:
            return unverified
        attached = member(issue["fields"].get("attachment"))
        row = member(read("attachment", "list", "--key", key, "--json"))
    except (ValueError, RecursionError):
        return unverified
    if row.get("self") not in (
        f"{site}/rest/api/2/attachment/{ident}",
        f"{site}/rest/api/3/attachment/{ident}",
    ):
        return unverified
    for field in ("self", "mimeType", "filename", "size", "durationSeconds"):
        if field in attached and attached[field] != row.get(field):
            return unverified
    reason, request = _request(row)
    return f"{key} attachment {ident}. {reason}", request


def _request(row: dict[str, object]) -> tuple[str, str]:
    mime, name = row.get("mimeType"), row.get("filename")
    if (
        not isinstance(mime, str)
        or mime not in _MEDIA
        or not isinstance(name, str)
        or not name.lower().endswith(_MEDIA[mime][0])
    ):
        return "Unsupported or inconsistent file type.", _MANUAL
    size, duration = row.get("size"), row.get("durationSeconds")
    if type(size) is not int or not 0 < size <= 30_000:
        return "Unknown or excessive size.", _MANUAL
    if mime == "video/mp4" and (
        not isinstance(duration, (int, float)) or isinstance(duration, bool) or not 0 < duration <= 60
    ):
        return "Unknown or excessive duration.", _MANUAL
    return "No approved content reader.", _MEDIA[mime][1]
