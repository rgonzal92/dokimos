"""The only remote operation is viewing one Jira work item or checking acli auth."""

import re
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

import msgspec

from dokimos.core.config import Jira
from dokimos.core.files import read_regular
from dokimos.core.sanitize import mask

type Runner = Callable[[list[str], int], subprocess.CompletedProcess[str]]


class Ticket(NamedTuple):
    summary: str
    description: str
    criteria: str
    comments: str
    failed: bool = False
    links: str = ""
    partial: bool = False


def ticket_key(target: str, jira: Jira) -> str:
    if target.isdecimal():
        if not jira.project_key:
            raise ValueError("Set jira.project_key or supply the full key.")
        target = f"{jira.project_key}-{target}"
    return target.upper() if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*-\d+", target) else ""


def _flatten_adf(node: Any) -> str:
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return "".join(map(_flatten_adf, node))
    if not isinstance(node, dict):
        return ""
    kind = node.get("type")
    if kind == "text":
        return str(node.get("text", ""))
    if kind == "hardBreak":
        return "\n"
    body = _flatten_adf(node.get("content"))
    if kind == "listItem":
        return "- " + body
    if kind == "heading":
        return "## " + body + "\n"
    return body + "\n" if kind in {"paragraph", "codeBlock", "tableRow"} else body


def _links(links: object) -> str:
    titles = []
    for link in links if isinstance(links, list) else ():
        issue = link.get("outwardIssue") or link.get("inwardIssue") if isinstance(link, dict) else None
        if isinstance(issue, dict) and isinstance(key := issue.get("key"), str):
            fields = issue.get("fields", issue)
            title = _flatten_adf(fields.get("summary")) if isinstance(fields, dict) else ""
            titles.append(f"{key} {title}".strip())
    return mask("\n".join(titles))


class _Comments(NamedTuple):
    rows: list[tuple[str, str]]
    total: int

    def text(self) -> str:
        return mask("\n".join(body for _, body in self.rows)).strip()

    def partial(self) -> bool:
        return len(self.rows) < self.total

    def merge(self, reply: "_Comments") -> "_Comments":
        total = max(self.total, reply.total)
        if len(reply.rows) >= total:
            return reply
        ids = {ident for ident, _ in self.rows if ident}
        bodies = {body for _, body in self.rows}
        unnamed = {body for ident, body in self.rows if not ident}
        extra = [
            (ident, body)
            for ident, body in reply.rows
            if ident not in ids and body not in (unnamed if ident else bodies)
        ]
        return _Comments(self.rows + extra, total)


def _comments(data: object, full: bool) -> _Comments:
    total = data.get("total") if isinstance(data, dict) else None
    rows = data.get("comments") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        return _Comments([], 1)
    kept = rows if full else rows[-3:]
    items = [
        (str(c.get("id", "")), _flatten_adf(c.get("body", c)))
        if isinstance(c, dict)
        else ("", _flatten_adf(c))
        for c in kept
    ]
    expected = max(total, len(rows)) if isinstance(total, int) else len(rows)
    return _Comments(items, expected)


def _parse(raw: str, jira: Jira, *, live: bool = False, full: bool = False) -> tuple[Ticket, _Comments]:
    if not raw.strip():
        raise ValueError("Empty ticket copy")
    links = ""
    comments = _Comments([], 0)
    if live or raw.lstrip().startswith("{"):
        doc = msgspec.json.decode(raw, type=dict[str, Any])
        fields = doc.get("fields", doc)
        if not isinstance(fields, dict):
            raise ValueError("Missing ticket fields")
        summary = _flatten_adf(fields.get("summary"))
        description = _flatten_adf(fields.get("description"))
        criteria = _flatten_adf(fields.get(jira.acceptance_criteria_field))
        if not (summary + description + criteria).strip() and not fields.get("attachment"):
            raise ValueError("Invalid response")
        comments = _comments(fields.get("comment") or fields.get("comments") or [], full)
        if full:
            links = _links(fields.get("issuelinks"))
    else:
        summary, _, description = raw.strip().partition("\n")
        if re.match(r"(?i)^[ #*]*acceptance criteria\b", summary):
            summary, description = "", raw.strip()
        criteria = ""
    if not criteria.strip() and (
        heading := re.search(r"(?im)^[ \t#*]*acceptance criteria\b[ \t:*]*(?:\n|$|(?=\S))", description)
    ):
        tail = description[heading.end() :]
        criteria = re.split(r"(?m)^#{1,6}\s+", tail, maxsplit=1)[0]
        description = description[: heading.start()] + tail[len(criteria) :]
    ticket = Ticket(
        mask(summary).strip(),
        mask(description).strip(),
        mask(criteria).strip(),
        comments.text(),
        links=links,
        partial=comments.partial(),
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
    except subprocess.TimeoutExpired:
        return None, f"timed out after {timeout} seconds"
    except subprocess.CalledProcessError:
        return None, "command failed"
    except FileNotFoundError:
        return None, "missing acli"
    except OSError:
        return None, "cannot run acli"


def auth_status(live: bool, timeout: int, *, run: Runner | None = None) -> str:
    if not live:
        return (
            "OK  acli present, authentication unchecked"
            if run is not None or shutil.which("acli")
            else "WARN  Jira unavailable. Missing acli."
        )
    _, err = _call(["auth", "status"], timeout, run)
    if not err:
        return "OK  acli authentication"
    labels = {"missing acli": "Jira unavailable. Missing acli.", "cannot run acli": "Cannot run acli"}
    return "WARN  " + labels.get(err, f"Jira status {err}")


def read_ticket(
    key: str, jira: Jira, paste: str | None = None, *, run: Runner | None = None, full: bool = False
) -> Ticket:
    if paste is not None:
        data = read_regular(Path(paste.removeprefix("@")), private=False, limit=8 * 1024 * 1024)
        return _parse(data.decode(), jira, full=full)[0]
    if re.fullmatch(r"[A-Z][A-Z0-9_]*-\d+", key):
        extra = "," + jira.acceptance_criteria_field if jira.acceptance_criteria_field else ""
        if full:
            extra += ",issuelinks"
        cmd = ["jira", "workitem", "view", key, "--json", "--fields", "summary,description,comment" + extra]
        raw, reason = _call(cmd, jira.ticket_timeout_seconds, run)
        if raw is not None:
            try:
                ticket, comments = _parse(raw, jira, live=True, full=full)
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
            comments = _comments(msgspec.json.decode(raw), True)
        except ValueError:
            return ticket
        if comments.rows:
            comments = original.merge(comments)
            return ticket._replace(comments=comments.text(), partial=comments.partial())
    return ticket
