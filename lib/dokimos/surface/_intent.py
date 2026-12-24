"""Choose a ticket test's initial goal independently of its expected results and approvals."""

import re
from pathlib import Path
from typing import Literal

from dokimos.codemap.sync import GitRunner
from dokimos.core import SettingsError
from dokimos.core.config import Repo, WorkspaceConfig
from dokimos.core.report import Intent
from dokimos.core.sanitize import shown
from dokimos.jira.client import Ticket

_OPEN = {"open", "reopened", "new", "to do", "backlog", "in progress", "in development"}
_TEST = {
    "qa",
    "in qa",
    "ready for qa",
    "testing",
    "test",
    "in test",
    "in testing",
    "ready for testing",
    "staging",
    "in staging",
    "review",
    "in review",
    "code review",
    "resolved",
    "done",
}


def ticket_history(repo: Repo, key: str, git_fn: GitRunner) -> tuple[set[str], str, str]:
    """Read ticket paths and an explicit fix subject together. A path alone identifies no fix."""
    grep = f"--grep=(^|[^[:alnum:]]){key}([^[:alnum:]]|$)"
    log = git_fn(
        Path(repo.root).expanduser(),
        "log",
        "--extended-regexp",
        grep,
        "--format=%x00%x00%H %s",
        "--name-only",
        "-z",
        "--relative",
    )
    if log is None:
        return set(), "ticket history unavailable", ""
    paths, fix = set[str](), ""
    ticket = rf"\[?{key}\b\]?"
    verb = r"fix(?:es|ed)?\b"
    direct = re.compile(rf"{ticket}[: -]+{verb}|{verb}(?:\([^)]*\))?!?[: -]+{ticket}", re.I)
    for group in log.removeprefix("\0\0").split("\0\0\0"):
        header, _, files = group.partition("\0")
        commit, _, subject = header.partition(" ")
        if re.fullmatch("[a-f0-9]{40}|[a-f0-9]{64}", commit):
            if not fix and direct.match(subject):
                fix = f"linked Git fix {shown(repo.id)} {commit[:12]}"
            group = files.removeprefix("\n")
        paths.update(f"{repo.id}:{p}" for p in group.split("\0") if p)
    return paths, "", fix


def _deployment(cfg: WorkspaceConfig, key: str) -> str:
    if cfg.gitlab.components:
        from dokimos.gitlab.client import fetch_versions

        for version in fetch_versions(cfg).components:
            if key in version.links:
                return f"linked GitLab deployment {version.component} {version.revision}"
    return ""


def ticket_goal(
    ticket: Ticket, key: str, cfg: WorkspaceConfig, goal: Intent | Literal["auto"], fix: str
) -> tuple[Intent, str]:
    if not key:
        raise SettingsError("Use --goal with a ticket key.")
    if goal != "auto":
        return goal, "User command"
    basis = f"Inferred from Jira {ticket.issuetype or 'unknown type'} ({ticket.status or 'unknown status'})"
    if ticket.issuetype.casefold() not in {"bug", "defect"}:
        return "CHECK BEHAVIOR", basis
    status = ticket.status.casefold()
    if ticket.resolution:
        basis += f", resolution {ticket.resolution}"
    elif status not in _TEST:
        if linked := fix or _deployment(cfg, key):
            basis += ", " + linked
        elif status in _OPEN:
            return "REPRODUCE", basis
        else:
            return "CHECK BEHAVIOR", basis + ", unfamiliar status"
    if cfg.gitlab.components:
        return "VERIFY FIX", basis + ", GitLab configured"
    if cfg.app.revision:
        return "VERIFY FIX", basis + ", app.revision configured"
    return "CHECK BEHAVIOR", basis + ", no version source"
