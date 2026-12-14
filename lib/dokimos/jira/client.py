"""The only remote operation is viewing one Jira work item."""

import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, NamedTuple

import msgspec

from dokimos.core.config import Jira
from dokimos.core.sanitize import mask


class Ticket(NamedTuple):
    summary: str
    description: str
    criteria: str
    comments: str
    failed: bool = False


def ticket_key(target: str, jira: Jira) -> str:
    if target.isdecimal():
        if not jira.project_key:
            raise ValueError("Set jira.project_key or supply the full key.")
        target = f"{jira.project_key}-{target}"
    return target.upper() if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*-\d+", target) else ""


def flatten_adf(node: Any) -> str:
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return "".join(map(flatten_adf, node))
    if not isinstance(node, dict):
        return ""
    kind = node.get("type")
    if kind == "text":
        return str(node.get("text", ""))
    if kind == "hardBreak":
        return "\n"
    body = flatten_adf(node.get("content"))
    if kind == "listItem":
        return "- " + body
    if kind == "heading":
        return "## " + body + "\n"
    return body + "\n" if kind in {"paragraph", "codeBlock", "tableRow"} else body


def _parse(raw: str, jira: Jira, *, live: bool = False) -> Ticket:
    if not raw.strip():
        raise ValueError("Empty ticket copy")
    if live or raw.lstrip().startswith("{"):
        doc = msgspec.json.decode(raw, type=dict[str, Any])
        fields = doc.get("fields", doc)
        if not isinstance(fields, dict):
            raise ValueError("Missing ticket fields")
        summary = flatten_adf(fields.get("summary"))
        description = flatten_adf(fields.get("description"))
        criteria = flatten_adf(fields.get(jira.acceptance_criteria_field))
        if not (summary + description + criteria).strip() and not fields.get("attachment"):
            raise ValueError("Invalid response")
        comments = fields.get("comment") or fields.get("comments") or []
        total = 0
        if isinstance(comments, dict):
            total = comments.get("total", 0)
            comments = comments.get("comments", [])
        if not isinstance(comments, list):
            comments = []
        recent = "\n".join(flatten_adf(c.get("body", c) if isinstance(c, dict) else c) for c in comments[-3:])
        if isinstance(total, int) and total > len(comments) or len(comments) > 3:
            recent = "[Comments omitted]\n" + recent
    else:
        summary, _, description = raw.strip().partition("\n")
        if re.match(r"(?i)^[ #*]*acceptance criteria\b", summary):
            summary, description = "", raw.strip()
        criteria = recent = ""
    if not criteria.strip() and (
        heading := re.search(r"(?im)^[ \t#*]*acceptance criteria\b[ \t:*]*(?:\n|$|(?=\S))", description)
    ):
        tail = description[heading.end() :]
        criteria = re.split(r"(?m)^#{1,6}\s+", tail, maxsplit=1)[0]
        description = description[: heading.start()] + tail[len(criteria) :]
    return Ticket(
        mask(summary).strip(), mask(description).strip(), mask(criteria).strip(), mask(recent).strip()
    )


def read_ticket(key: str, jira: Jira, paste: str | None = None) -> Ticket:
    if paste is not None:
        raw = Path(paste.removeprefix("@")).read_text(encoding="utf-8")
        return _parse(raw, jira)
    exe = shutil.which("acli")
    reason = "missing acli" if not exe else "invalid key"
    if exe and re.fullmatch(r"[A-Z][A-Z0-9_]*-\d+", key):
        fields = "summary,description,comment"
        if jira.acceptance_criteria_field:
            fields += "," + jira.acceptance_criteria_field
        try:
            result = subprocess.run(  # noqa: S603 - validated ticket key and fixed read-only action
                [exe, "jira", "workitem", "view", key, "--json", "--fields", fields],
                capture_output=True,
                stdin=subprocess.DEVNULL,
                timeout=jira.ticket_timeout_seconds,
                check=True,
                encoding="utf-8",
            )
            return _parse(result.stdout, jira, live=True)
        except subprocess.TimeoutExpired:
            reason = f"timed out after {jira.ticket_timeout_seconds} seconds"
        except subprocess.CalledProcessError:
            reason = "command failed"
        except OSError:
            reason = "cannot run acli"
        except (ValueError, TypeError):
            reason = "invalid response"
    return Ticket(f"[WARN] Jira read unavailable ({reason}). Use --paste @file.", "", "", "", True)
