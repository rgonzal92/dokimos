import re
from typing import Literal

import msgspec

Intent = Literal["REPRODUCE", "VERIFY FIX", "CHECK BEHAVIOR"]


class Case(msgspec.Struct, forbid_unknown_fields=True, omit_defaults=True):
    id: str
    intent: Literal["REPRODUCE", "VERIFY FIX", "CHECK BEHAVIOR", "UNCONFIRMED"]
    criteria: list[str]
    pages: list[str]
    prerequisites: list[str]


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


class Decision(
    msgspec.Struct, tag="decision", tag_field="kind", forbid_unknown_fields=True, omit_defaults=True
):
    case: str
    attempt: int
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


class Assessment(
    msgspec.Struct, tag="assessment", tag_field="kind", forbid_unknown_fields=True, omit_defaults=True
):
    case: str
    attempt: int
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

    def __post_init__(self) -> None:
        if any(not item.strip() or not item.isprintable() for item in self.incidentals):
            raise ValueError
        if self.finding and (not re.fullmatch("[0-9a-f]{16}", self.finding) or not self.match_basis.strip()):
            raise ValueError
        if self.cause and not self.independent_evidence.strip():
            raise ValueError
        if self.relevance == "unrelated" and not self.exclusion.strip():
            raise ValueError


class Batch(msgspec.Struct, tag="batch", tag_field="kind", forbid_unknown_fields=True, omit_defaults=True):
    case: str
    attempt: int
    revision: str
    record: str
    batch: str = ""
    build: str = ""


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


class Fault(msgspec.Struct, tag="fault", tag_field="kind", forbid_unknown_fields=True, omit_defaults=True):
    case: str
    attempt: int
    category: Literal["automation", "environment", "unknown", "safety", "independent"]
    cause: str
    basis: str


class Review(msgspec.Struct, tag="review", tag_field="kind", forbid_unknown_fields=True, omit_defaults=True):
    resolved: list[str] = []
    evidence: str = ""
    counts: dict[str, int] = {}


Input = Review | Start | Decision | Batch | Assessment | Fault
Event = Input | Began | Observation
