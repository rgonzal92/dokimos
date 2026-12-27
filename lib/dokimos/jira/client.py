"""The only remote operation is viewing one Jira work item or checking acli auth."""

import re
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

import msgspec

from dokimos.core.config import JIRA_FIELD, JIRA_SITE, Jira
from dokimos.core.files import read_regular
from dokimos.core.sanitize import evidence_text, fence, mask

from . import _lines
from ._criteria import (
    Criterion,
    extract,
    flatten,
    has_grant,
    jira_allowlist,
    origin,
)

type Runner = Callable[[list[str], int], subprocess.CompletedProcess[str]]
TICKET_KEY = re.compile(r"[A-Z][A-Z0-9_]*-[0-9]+")
_COMMENT_PREVIEW = 3


class Ticket(NamedTuple):
    summary: str
    description: str
    criteria: str
    comments: str
    failed: bool = False
    links: str = ""
    partial: bool = False
    site: str = ""
    key: str = ""
    claims: tuple[Criterion, ...] = ()
    related: tuple[str, ...] = ()
    cited_comments: str = ""
    grant_note: str = ""
    issuetype: str = ""
    status: str = ""
    resolution: str = ""
    inline_comments: str | None = None

    def prose(self) -> dict[str, str]:
        """Clear individual ticket lines outside formal criteria, with their location."""
        if self.failed or self.partial or not self.site or self.criteria:
            return {}
        comments = self.comments if self.inline_comments is None else self.inline_comments
        return _lines.prose(self.site, self.key, self.description, comments)

    def cited_criteria(self) -> str:
        if not self.claims:
            return self.criteria
        return "\n".join(f"{c.status} [{c.source}] {c.expected}" for c in self.claims)


def ticket_key(target: str, jira: Jira) -> str:
    if target.isdecimal():
        if not jira.project_key:
            raise ValueError("Set jira.project_key or supply the full key.")
        target = f"{jira.project_key}-{target}"
    upper = target.upper()
    return upper if TICKET_KEY.fullmatch(upper) else ""


def _links(links: object) -> dict[str, str]:
    titles = {}
    for link in links if isinstance(links, list) else ():
        issue = link.get("outwardIssue") or link.get("inwardIssue") if isinstance(link, dict) else None
        if isinstance(issue, dict) and isinstance(key := issue.get("key"), str):
            fields = issue.get("fields", issue)
            title = flatten(fields.get("summary")) if isinstance(fields, dict) else ""
            if TICKET_KEY.fullmatch(key):
                titles[key] = mask(f"{key} {title}".strip())
    return titles


class _Comments(NamedTuple):
    rows: list[tuple[str, str]]
    total: int
    changed: bool = False

    def text(self) -> str:
        return mask("\n".join(body for _, body in self.rows)).strip()

    def cited(self) -> str:
        conflict = _lines.conflicts(line for _, body in self.rows for line in body.splitlines())
        rows = [
            f"Comment {ident if ident.isdecimal() else f'#{i}'} · Lead\n{body}"
            for i, (ident, body) in enumerate(self.rows, 1)
        ]
        prefix = "Gap. Possible conflicting comments.\n" if conflict else ""
        if self.changed:
            prefix += "Gap. Jira returned different versions of the same comment.\n"
        return prefix + mask("\n".join(rows))

    def partial(self) -> bool:
        return self.changed or len(self.rows) < self.total

    def merge(self, reply: "_Comments") -> "_Comments":
        total = max(self.total, reply.total)
        ids = {ident: body for ident, body in self.rows if ident}
        listed = {ident: body for ident, body in reply.rows if ident}
        changed = self.changed or reply.changed or any(ids[key] != listed[key] for key in ids.keys() & listed)
        if len(reply.rows) >= total and not changed and (not listed or ids.keys() <= listed.keys()):
            return reply
        bodies = {body for _, body in self.rows}
        unnamed = {body for ident, body in self.rows if not ident}
        extra = [
            (ident, body)
            for ident, body in reply.rows
            if ident not in ids and body not in (unnamed if ident else bodies)
        ]
        return _Comments(self.rows + extra, total, changed)


def _comments(data: object) -> _Comments:
    total = data.get("total") if isinstance(data, dict) else None
    rows = data.get("comments") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        return _Comments([], 1)
    items = []
    seen: dict[str, str] = {}
    changed = False
    for row in rows:
        ident = str(row["id"]) if isinstance(row, dict) and row.get("id") is not None else ""
        body = flatten(row.get("body", row) if isinstance(row, dict) else row)
        if ident and ident in seen:
            changed |= seen[ident] != body
            continue
        seen[ident] = body
        items.append((ident, body))
    expected = total if isinstance(total, int) and not isinstance(total, bool) else len(items)
    return _Comments(items, expected, changed)


def _name(value: object) -> str:
    if isinstance(value, dict):
        value = value.get("name")
    if not isinstance(value, str) or len(value) > 80 or not value.isprintable():
        return ""
    return evidence_text(value.strip())


def _pasted(text: str) -> dict[str, str]:
    summary, _, description = text.partition("\n")
    if _lines.starts_section(summary):
        return dict(description=text)
    return dict(summary=summary, description=description)


def _parse(raw: str, jira: Jira, *, key: str = "", full: bool = False) -> tuple[Ticket, _Comments]:
    if not raw.strip():
        raise ValueError("Empty ticket copy")
    links = {}
    comments = _Comments([], 0)
    site = ""
    if key or raw.lstrip().startswith("{"):
        doc = msgspec.json.decode(raw, type=dict[str, Any])
        site = origin(doc, key)
        fields = doc.get("fields", doc)
        if not isinstance(fields, dict):
            raise ValueError("Missing ticket fields")
        comments = _comments(fields.get("comment") or fields.get("comments") or [])
        links = _links(fields.get("issuelinks")) if full else {}
    else:
        fields = _pasted(raw.strip())
    summary = flatten(fields.get("summary"))
    description, criteria, rules, grant_note = extract(fields, jira, site, key)
    if not (summary + flatten(fields.get("description")) + criteria).strip() and not fields.get("attachment"):
        raise ValueError("Invalid response")
    preview = not full and len(comments.rows) > _COMMENT_PREVIEW
    ticket = Ticket(
        mask(summary).strip(),
        mask(description).strip(),
        criteria,
        comments._replace(rows=comments.rows[-_COMMENT_PREVIEW:]).text() if preview else comments.text(),
        links="\n".join(links.values()),
        related=tuple(links),
        cited_comments=comments.cited() if full else "",
        partial=comments.partial(),
        inline_comments=comments.text() if preview else None,
        site=site,
        key=key if site else "",
        claims=rules,
        grant_note=grant_note,
        issuetype=_name(fields.get("issuetype")),
        status=_name(fields.get("status")),
        resolution=_name(fields.get("resolution")),
    )
    return ticket, comments


def _call(args: list[str], timeout: int, run: Runner | None) -> tuple[str | None, str]:
    try:
        if run is None:
            exe = shutil.which("acli")
            if not exe:
                return None, "missing acli"
            res = subprocess.run(  # noqa: S603 - validated arguments and fixed read-only actions
                [exe, *args], capture_output=True, stdin=subprocess.DEVNULL, timeout=timeout, encoding="utf-8"
            )
        else:
            res = run(args, timeout)
        return (None, "command failed") if res.returncode else (res.stdout, "")
    except UnicodeError:
        return None, "invalid response"
    except subprocess.TimeoutExpired:
        return None, f"timed out after {timeout} seconds"
    except subprocess.CalledProcessError:
        return None, "command failed"
    except FileNotFoundError:
        return None, "missing acli"
    except OSError:
        return None, "cannot run acli"


def _auth_site(raw: str) -> str:
    if len(raw) > 6000:
        return ""
    sites = re.findall(r"(?im)^[ \t]*Site:[ \t]*([^\r\n]*)", raw)
    if len(sites) != 1 or not sites[0].isascii():
        return ""
    value = sites[0].strip().lower().removeprefix("https://").removesuffix("/")
    if len(value) <= 253 and JIRA_SITE.fullmatch(f"https://{value}"):
        return f"https://{value}"
    return ""


def _grant_status(site: str, jira: Jira) -> str:
    project = jira.project_key.upper()
    if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,79}", project):
        return "Set jira.project_key to check personal Jira grants."
    grants = jira_allowlist()
    if grants.problem:
        return f"{grants.problem} for project {project}."
    field = jira.acceptance_criteria_field
    labels: tuple[str, ...] = ("section", "attachments")
    if len(field) <= 80 and JIRA_FIELD.fullmatch(field):
        labels = (field, *labels)
    statuses = [
        f"{label} {'matched' if has_grant(grants.hashes, site, project, label) else 'unmatched'}"
        for label in labels
    ]
    return f"jira.allow for {project}. {', '.join(statuses)}."


def auth_status(live: bool, timeout: int, *, run: Runner | None = None, jira: Jira | None = None) -> str:
    if not live:
        return (
            "OK  acli present, authentication unchecked"
            if run is not None or shutil.which("acli")
            else "WARN  Jira unavailable. Missing acli."
        )
    raw, err = _call(["auth", "status"], timeout, run)
    if not err:
        result = "OK  acli authentication"
        if site := _auth_site(raw or ""):
            details = f"Authenticated Jira site {site}."
            if jira is not None:
                if jira.trusted_criteria:
                    status = "matched" if site == jira.trusted_criteria_site else "site mismatch"
                    details += f"\nWorkspace criteria for {jira.project_key} {status}."
                details += "\n" + _grant_status(site, jira)
            result += "\n" + fence(details)
        return result
    labels = {"missing acli": "Jira unavailable. Missing acli.", "cannot run acli": "Cannot run acli"}
    return "WARN  " + labels.get(err, f"Jira status {err}")


def criteria_configured(key: str, jira: Jira) -> bool:
    return bool(
        jira.trusted_criteria and jira.project_key == key.partition("-")[0] or jira_allowlist().hashes
    )


def read_ticket(
    key: str,
    jira: Jira,
    paste: str | None = None,
    *,
    run: Runner | None = None,
    full: bool = False,
    site: str | None = None,
) -> Ticket:
    if paste is not None:
        data = read_regular(Path(paste.removeprefix("@")), private=False, limit=8 * 1024 * 1024)
        return _parse(data.decode(), jira, full=full)[0]
    if TICKET_KEY.fullmatch(key):
        extra = "," + jira.acceptance_criteria_field if jira.acceptance_criteria_field else ""
        if full:
            extra += ",issuelinks"
        fields = "summary,description,comment,issuetype,status,resolution" + extra
        cmd = ["jira", "workitem", "view", key, "--json", "--fields", fields]
        raw, reason = _call(cmd, jira.ticket_timeout_seconds, run)
        if raw is not None:
            try:
                ticket, comments = _parse(raw, jira, key=key, full=full)
                if site is not None and (not ticket.site or site and ticket.site != site):
                    return ticket
                if full and ticket.partial:
                    return _complete_comments(key, jira, run, ticket, comments)
                return ticket
            except (ValueError, TypeError):
                reason = "invalid response"
    else:
        reason = "missing acli" if run is None and not shutil.which("acli") else "invalid key"
    return Ticket(f"[WARN] Jira read unavailable ({reason}). Use --paste @file.", "", "", "", True)


def _complete_comments(
    key: str, jira: Jira, run: Runner | None, ticket: Ticket, original: _Comments
) -> Ticket:
    cmd = ["jira", "workitem", "comment", "list", "--key", key, "--json", "--paginate"]
    raw, _ = _call(cmd, jira.ticket_timeout_seconds, run)
    if raw:
        try:
            comments = _comments(msgspec.json.decode(raw))
        except ValueError:
            return ticket
        if comments.rows:
            comments = original.merge(comments)
            return ticket._replace(
                comments=comments.text(), partial=comments.partial(), cited_comments=comments.cited()
            )
    return ticket
