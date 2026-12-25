"""Choose a ticket test's initial goal independently of its expected results and approvals."""

from typing import Literal

from dokimos.core import SettingsError
from dokimos.core.config import WorkspaceConfig
from dokimos.core.report import Intent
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
