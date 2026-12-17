"""The only remote operation is viewing one Jira work item or checking acli auth."""

import re
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

import msgspec

from dokimos.core.config import Jira
from dokimos.core.sanitize import mask

type Runner = Callable[[list[str], int], subprocess.CompletedProcess[str]]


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


def _parse(raw: str, jira: Jira, *, live: bool = False) -> Ticket:
    if not raw.strip():
        raise ValueError("Empty ticket copy")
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
        comments = fields.get("comment") or fields.get("comments") or []
        total = 0
        if isinstance(comments, dict):
            total = comments.get("total", 0)
            comments = comments.get("comments", [])
        if not isinstance(comments, list):
            comments = []
        recent = "\n".join(
            _flatten_adf(c.get("body", c) if isinstance(c, dict) else c) for c in comments[-3:]
        )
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


def read_ticket(key: str, jira: Jira, paste: str | None = None, *, run: Runner | None = None) -> Ticket:
    if paste is not None:
        return _parse(Path(paste.removeprefix("@")).read_text(encoding="utf-8"), jira)
    if re.fullmatch(r"[A-Z][A-Z0-9_]*-\d+", key):
        extra = "," + jira.acceptance_criteria_field if jira.acceptance_criteria_field else ""
        cmd = ["jira", "workitem", "view", key, "--json", "--fields", "summary,description,comment" + extra]
        raw, reason = _call(cmd, jira.ticket_timeout_seconds, run)
        if raw is not None:
            try:
                return _parse(raw, jira, live=True)
            except (ValueError, TypeError):
                reason = "invalid response"
    else:
        reason = "missing acli" if run is None and not shutil.which("acli") else "invalid key"
    return Ticket(f"[WARN] Jira read unavailable ({reason}). Use --paste @file.", "", "", "", True)
