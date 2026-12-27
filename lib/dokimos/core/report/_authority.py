"""Decide whether an expectation still has its approved source (ADR-0015)."""

import re
from collections.abc import Callable, Sequence

import msgspec
from msgspec.structs import replace

from dokimos.core import SettingsError
from dokimos.core.report._env import ReportEnv
from dokimos.core.report._events import (
    Assessment,
    Batch,
    Case,
    Decision,
    GeneralQA,
    Input,
    RefreshJira,
    Review,
    Start,
    Visit,
)
from dokimos.core.report._jira import JiraTicketCriteria
from dokimos.core.report._resolutions import activity_batch
from dokimos.core.report._state import RunState, attempt_of


class ApprovedGeneralQA(msgspec.Struct, frozen=True):
    """A reviewed General QA Requirement. `source` is its approval digest."""

    source: str
    target: str
    pages: tuple[str, ...]
    conditions: GeneralQA

    def covers(self, case: Case, decision: Decision, live: GeneralQA) -> bool:
        reviewed = self.conditions
        return (
            self.source == decision.source
            and case.criteria == [decision.expected] == [self.target]
            and len(case.pages) == 1
            and case.pages[0] in self.pages
            and (reviewed.role, reviewed.build, reviewed.application)
            == (live.role, live.build, live.application)
            and set(reviewed.prerequisites) <= set(live.prerequisites)
            and (case.intent != "UNCONFIRMED" or bool(decision.confirmed_intent))
            and (self.target != "Persist" or case.transition)
        )


class ExpectationAuthority(msgspec.Struct, frozen=True):
    """Read-only lookups of live approvals. A missing or failing lookup approves nothing."""

    general_qa: Callable[[], Sequence[ApprovedGeneralQA]] | None = None
    jira_criteria: Callable[[str], JiraTicketCriteria] | None = None
    verify_visit: Callable[[Visit, str], int] | None = None

    def check(self, state: RunState, event: Input, env: ReportEnv) -> Input:
        """Return the record to save, downgraded when its source is not approved now."""
        if isinstance(event, RefreshJira):
            return replace(event, jira=self.snapshot(state.start))
        if not state.events:
            return event
        if isinstance(event, Review):
            if event.source == "rule":
                self._check_review(state, event)
            return event
        if isinstance(event, Batch) and event.visit:
            event = replace(event, visit=self._mapped(event.visit, env))
        if not isinstance(event, (Decision, Batch, Assessment)):
            return event
        active = event if isinstance(event, Decision) else state.decisions.get(attempt_of(event))
        gap = self._record_gap(state, active, event)
        return _withhold(event, gap) if gap else event

    def check_pair(self, state: RunState, decision: Decision, batch: Batch, env: ReportEnv) -> Batch:
        """Check a decision and its first batch against one source, or refuse them both."""
        if batch.visit:
            batch = replace(batch, visit=self._mapped(batch.visit, env))
        if gap := self._record_gap(state, decision, batch):
            raise SettingsError(gap)
        return batch

    def _mapped(self, visit: Visit, env: ReportEnv) -> Visit:
        try:
            if self.verify_visit:
                return replace(visit, generation=self.verify_visit(visit, env.target()))
        except SettingsError:
            raise
        except (OSError, ValueError):
            pass
        raise SettingsError("Cannot verify batch.visit against the Source Map. Stop here.")

    def _record_gap(
        self, state: RunState, active: Decision | None, event: Decision | Batch | Assessment
    ) -> str:
        case = state.cases.get(event.case)
        if not active or not case or event.case not in state.start.selected or not _needs_source(active):
            return ""
        return self._source_gap(state, case, active, event)

    def _source_gap(
        self, state: RunState, case: Case, rule: Decision, event: Decision | Batch | Assessment | Review
    ) -> str:
        if rule.rule == "Ticket + Code" or rule.source.startswith("Ticket + Code"):
            if (
                rule.rule == "Ticket + Code"
                and not rule.general
                and not rule.live
                and not case.protected
                and state.jira
                and case.criteria == [rule.expected]
                and state.jira.inferred.get(case.id) == (rule.expected, rule.source)
            ):
                return ""
            return "Ticket + Code requires matching ticket and map evidence from plans start."
        if _cites_jira(rule):
            return self._jira_gap(state, case, rule)
        if (
            rule.rule == "Current"
            and not (isinstance(event, Batch) and rule.general and event.revision != rule.general.build)
            and not (isinstance(event, Assessment) and event.general != rule.general)
            and self._general_approved(case, rule)
        ):
            return ""
        return "General QA Requirement unavailable or outside scope. Verify approval and conditions."

    def _general_approved(self, case: Case, rule: Decision) -> bool:
        if not self.general_qa or not (live := rule.general):
            return False
        try:
            return any(reviewed.covers(case, rule, live) for reviewed in self.general_qa())
        except (OSError, ValueError):
            return False

    def snapshot(self, start: Start, read: JiraTicketCriteria | None = None) -> JiraTicketCriteria:
        """The criteria of this start, from an earlier `read` of its ticket or a new one."""
        ticket = read or self._read(start.ticket) or JiraTicketCriteria()
        criteria = set(start.criteria)
        claims = tuple(c for c in ticket.claims if c.expected in criteria and c.status != "Lead")
        return replace(ticket, claims=claims)

    def _read(self, key: str) -> JiraTicketCriteria | None:
        try:
            return self.jira_criteria(key) if self.jira_criteria else None
        except (OSError, ValueError):
            return None

    def _jira_gap(self, state: RunState, case: Case, rule: Decision) -> str:
        if (
            rule.general
            or case.criteria != [rule.expected]
            or (case.intent == "UNCONFIRMED" and not rule.confirmed_intent)
            or not rule.source.startswith("jira https://")
            or rule.source.split()[2:3] != [state.start.ticket]
            or rule.rule != "Current"
        ):
            return "Jira criterion outside this case or ticket."
        ticket = state.jira or self._read(state.start.ticket)
        return _claim_gap(ticket, rule) if ticket else "Jira settings unavailable."

    def _check_review(self, state: RunState, event: Review) -> None:
        target = None if event.item else activity_batch(state, event)
        key = target.case if target else state.start.requirements.get(event.item)
        case, rule = state.cases.get(key or ""), state.latest.get(key or "")
        if not rule or not case or rule.rule != "Current" or not rule.verified:
            raise SettingsError(
                "Use review.source rule only for a bound requirement with a verified current rule."
            )
        if target and (
            rule.attempt != target.attempt
            or event.resolved[0].partition(" in ")[0] not in rule.expected.lower()
        ):
            raise SettingsError("Use a current rule explicitly covering this activity and attempt.")
        if event.evidence != rule.expected:
            raise SettingsError("Copy review.evidence from the approved decision.expected.")
        if event.reference != rule.source:
            raise SettingsError("Copy review.reference from the approved decision.source.")
        if not _needs_source(rule) or self._source_gap(state, case, rule, event):
            raise SettingsError("Current approved source required for this item.")


def _cites_jira(rule: Decision) -> bool:
    return bool(re.search(r"(?i)\bjira\b", rule.source))


def _needs_source(rule: Decision) -> bool:
    return (
        bool(rule.general)
        or _cites_jira(rule)
        or rule.rule == "Ticket + Code"
        or rule.source.startswith("Ticket + Code")
    )


def _claim_gap(ticket: JiraTicketCriteria, rule: Decision) -> str:
    if not ticket.site or not rule.source.startswith(f"jira {ticket.site} "):
        return "Cannot verify the Jira site and issue."
    for claim in ticket.claims:
        if claim.expected != rule.expected:
            continue
        if claim.status == "Conflict":
            return "Conflicting Jira criteria. Clarify this rule."
        if claim.status == "Approved" and claim.source == rule.source:
            return ""
        if claim.status == "Lead" and claim.source == rule.source.rpartition(" ")[0]:
            return "Jira source no longer approved or unclear."
    return "Jira criterion or its sources changed. Review the original case."


def _withhold(event: Decision | Batch | Assessment, gap: str) -> Input:
    if isinstance(event, Batch):
        raise SettingsError(gap)
    if isinstance(event, Decision):
        rule = event.rule if event.rule == "Stale Case" else "Gap"
        return replace(event, rule=rule, note=f"{event.note} {gap}")
    return replace(event, decisive=False, actual=f"{event.actual} {gap}")


UNAVAILABLE_AUTHORITY = ExpectationAuthority()
