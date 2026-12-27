"""Choose a ticket test's initial goal independently of its expected results and approvals."""

from typing import Literal

import msgspec

from dokimos.core import SettingsError
from dokimos.core.config import WorkspaceConfig
from dokimos.core.report import Intent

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


class TicketFacts(msgspec.Struct, frozen=True):
    """What a ticket says about its own progress."""

    key: str
    issuetype: str = ""
    status: str = ""
    resolution: str = ""

    def is_bug(self) -> bool:
        return self.issuetype.casefold() in {"bug", "defect"}

    def needs_fix_link(self) -> bool:
        """Whether only a linked fix can show that this bug is ready to verify."""
        settled = self.resolution or self.status.casefold() in _TEST
        return bool(self.key) and self.is_bug() and not settled


def case_intent(
    ticket: TicketFacts, goal: Intent | Literal["auto"], cfg: WorkspaceConfig, fix: str = ""
) -> tuple[Intent, str]:
    """The goal and its basis. `fix` describes the change linked to the ticket, if any."""
    if not ticket.key:
        raise SettingsError("Use --goal with a ticket key.")
    if goal != "auto":
        return goal, "User command"
    basis = f"Inferred from Jira {ticket.issuetype or 'unknown type'} ({ticket.status or 'unknown status'})"
    if not ticket.is_bug():
        return "CHECK BEHAVIOR", basis
    if ticket.resolution:
        basis += f", resolution {ticket.resolution}"
    elif ticket.needs_fix_link():
        if fix:
            basis += ", " + fix
        elif ticket.status.casefold() in _OPEN:
            return "REPRODUCE", basis
        else:
            return "CHECK BEHAVIOR", basis + ", unfamiliar status"
    if cfg.gitlab.components:
        return "VERIFY FIX", basis + ", GitLab configured"
    if cfg.app.revision:
        return "VERIFY FIX", basis + ", app.revision configured"
    return "CHECK BEHAVIOR", basis + ", no version source"
