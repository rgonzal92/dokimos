import re
from typing import Literal

import msgspec

from dokimos.core import SettingsError

Intent = Literal["REPRODUCE", "VERIFY FIX", "CHECK BEHAVIOR"]


class Case(msgspec.Struct, forbid_unknown_fields=True, omit_defaults=True):
    id: str
    intent: Literal["REPRODUCE", "VERIFY FIX", "CHECK BEHAVIOR", "UNCONFIRMED"]
    criteria: list[str]
    pages: list[str]
    prerequisites: list[str]
    transition: bool = False


class Start(msgspec.Struct, tag="start", tag_field="kind", forbid_unknown_fields=True, omit_defaults=True):
    command: Literal["run", "test", "bug-hunt"]
    ticket: str
    criteria: list[str]
    pages: list[str]
    cases: list[Case]
    selected: list[str]
    gaps: list[str] = []
    questions: list[str] = []
    exclusions: list[str] = []
    actions: list[str] = []


class _AttemptEvent(msgspec.Struct, tag_field="kind", forbid_unknown_fields=True, omit_defaults=True):
    case: str
    attempt: int


class Decision(_AttemptEvent, tag="decision"):
    note: str
    confirmed_intent: Intent | None = None
    deployment_fix: str = ""
    expected: str = ""
    source: str = ""
    authorized: bool = False
    verified: bool = False
    rule: Literal["Current", "Stale Case", "Gap", "Suggestion", "Prerequisite"] = "Gap"
    revision: str = ""
    checkpoint: str = ""
    conditions: str = ""


class Confirmation(msgspec.Struct, forbid_unknown_fields=True, omit_defaults=True):
    revision: str
    checkpoint: str
    conditions: str
    expected: str
    build: str = ""


class Assessment(_AttemptEvent, tag="assessment"):
    batch: str
    actual: str
    conclusion: Literal["match", "contradiction", "uncertain"]
    decisive: bool
    explanation: str = ""
    confirmation: Confirmation | None = None
    finding: str = ""
    match_basis: str = ""
    relevance: Literal["in_scope", "unrelated", "unknown"] = "in_scope"
    incidentals: list[str] = []
    exclusion: str = ""
    cause: str = ""
    independent_evidence: str = ""
    require_same_record: bool = False

    def __post_init__(self) -> None:
        if any(not item.strip() or not item.isprintable() for item in self.incidentals):
            raise ValueError
        if self.finding and (not re.fullmatch("[0-9a-f]{16}", self.finding) or not self.match_basis.strip()):
            raise ValueError
        if self.cause and not self.independent_evidence.strip():
            raise ValueError
        if self.relevance == "unrelated" and not self.exclusion.strip():
            raise ValueError


class Batch(_AttemptEvent, tag="batch"):
    revision: str
    record: str
    batch: str = ""
    build: str = ""
    graphql_required: bool = False


class Began(msgspec.Struct, tag="began", tag_field="kind", forbid_unknown_fields=True, omit_defaults=True):
    binding: Batch
    at: int
    ops: list[str]


class Observation(
    msgspec.Struct, tag="observation", tag_field="kind", forbid_unknown_fields=True, omit_defaults=True
):
    began: Began
    duration_ms: int
    completed: int
    route: str | None
    counts: dict[str, int] | None
    screenshot: str | None
    error: str | None
    errors_observed: tuple[str, ...] = ()

    def activity(self) -> set[str]:
        counts = self.counts or {}
        kinds = {k for k, n in counts.items() if n} - {"graphql_checked", "graphql_during_load"}
        if "graphql_incomplete" in kinds:
            kinds = {k for k in kinds if k == "incomplete_requests" or not k.startswith("incomplete_")}
        checked = counts.get("graphql_checked", 0) - counts.get("graphql_during_load", 0)
        if self.began.binding.graphql_required and checked <= 0:
            kinds.add("graphql_incomplete")
        return kinds


class Fault(_AttemptEvent, tag="fault"):
    category: Literal["automation", "environment", "unknown", "safety", "independent"]
    cause: str
    basis: str


class Review(msgspec.Struct, tag="review", tag_field="kind", forbid_unknown_fields=True, omit_defaults=True):
    resolved: list[str] = []
    evidence: str = ""
    counts: dict[str, int] = {}
    reset_id: str = ""

    def validate_reset(self, events: list["Event"]) -> None:
        if not self.counts or any(not k.startswith("unassigned_") or n <= 0 for k, n in self.counts.items()):
            raise SettingsError("Copy only the unassigned counts from browser_reset.")
        if not re.fullmatch("[0-9a-f]{16}", self.reset_id):
            raise SettingsError("Use the reset_id from browser_reset. Never copy saved batch counts.")
        if any(isinstance(e, Review) and e.reset_id == self.reset_id for e in events):
            raise SettingsError("Reset already recorded. Review the report without repeating the reset.")


Input = Review | Start | Decision | Batch | Assessment | Fault
Event = Input | Began | Observation
