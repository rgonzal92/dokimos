import re
from typing import Literal

import msgspec

from dokimos.core import SettingsError
from dokimos.core.accessibility import AccessibilityCheck, ScanResult
from dokimos.core.api import ApiCheck, ApiResult
from dokimos.core.endpoints import page_route
from dokimos.core.models import BoundCheck
from dokimos.core.report._env import HEX16, printable
from dokimos.core.report._jira import JiraTicketCriteria
from dokimos.core.report._live import SHARED_CONTROL as SHARED_CONTROL
from dokimos.core.report._live import Live as Live
from dokimos.core.report._live import Marker as Marker
from dokimos.core.report._live import Preparation as Preparation
from dokimos.core.report._live import SharedSetting as SharedSetting
from dokimos.core.report._navigation import Navigation
from dokimos.core.report._revisions import ID as ID
from dokimos.core.report._revisions import UNKNOWN_REVISIONS as UNKNOWN_REVISIONS
from dokimos.core.report._revisions import Deployment as Deployment
from dokimos.core.report._revisions import known_revision as known_revision
from dokimos.core.sanitize import private

Intent = Literal["REPRODUCE", "VERIFY FIX", "CHECK BEHAVIOR"]


class _Event(msgspec.Struct, tag_field="kind", forbid_unknown_fields=True, omit_defaults=True):
    pass


class Case(msgspec.Struct, frozen=True, forbid_unknown_fields=True, omit_defaults=True):
    id: str
    intent: Literal["REPRODUCE", "VERIFY FIX", "CHECK BEHAVIOR", "UNCONFIRMED"]
    criteria: list[str]
    pages: list[str]
    prerequisites: list[str]
    transition: bool = False
    protected: bool = False
    shared: tuple[str, ...] = ()
    dependencies: tuple[str, ...] = ()
    fix_components: tuple[str, ...] = ()
    intent_basis: str = ""
    plan_digest: str = ""
    blocked: bool = False
    api: ApiCheck | None = None
    accessibility: AccessibilityCheck | None = None

    def __post_init__(self) -> None:
        if self.plan_digest and not re.fullmatch("[0-9a-f]{32}", self.plan_digest):
            raise SettingsError("Copy cases[].plan_digest from plans start --emit-only.")
        if any(not ID.fullmatch(alias) or private(alias) for alias in self.shared):
            raise SettingsError("Use non-sensitive IDs for cases[].shared.")
        deps, fixes = set(self.dependencies), set(self.fix_components)
        if len(deps) != len(self.dependencies) or not all(map(ID.fullmatch, deps)):
            raise SettingsError("Use distinct valid IDs for cases[].dependencies.")
        if not fixes <= deps or len(fixes) != len(self.fix_components):
            raise SettingsError("Use distinct fix_components from the case dependencies.")


class RefreshJira(_Event, tag="refresh-jira"):
    jira: JiraTicketCriteria | None = None


class Start(_Event, tag="start"):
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
    started_ms: int = 0
    observations: dict[str, str] = {}
    requirements: dict[str, str] = {}

    scoped: bool = False
    advisories: dict[str, Literal["mapping", "automation", "lead"]] = {}
    versions: tuple[Deployment, ...] = ()
    unrecorded: dict[str, str] = {}
    configured_revision: str = ""
    outside_browser: list[str] = []
    jira: JiraTicketCriteria | None = None
    plan_link: str = ""

    def scope(self) -> dict[str, dict[str, list[str]]]:
        """Link claims and Pages to the selected checks, including unassigned ticket work."""
        criteria = {item: list[str]() for item in self.criteria if self.command != "run"}
        pages = {page_route(item): list[str]() for item in self.pages if self.command != "run"}
        selected = set(self.selected)
        for case in (c for c in self.cases if c.id in selected):
            for item in case.criteria:
                criteria.setdefault(item, []).append(case.id)
            for route in dict.fromkeys(map(page_route, case.pages)):
                pages.setdefault(route, []).append(case.id)
        return {"Criteria": criteria, "Pages": pages}


class _AttemptEvent(
    msgspec.Struct, frozen=True, tag_field="kind", forbid_unknown_fields=True, omit_defaults=True
):
    case: str
    attempt: int


class GeneralQA(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    application: str
    role: str
    build: str
    prerequisites: tuple[str, ...]


class Recheck(msgspec.Struct, frozen=True, forbid_unknown_fields=True, omit_defaults=True):
    source: Literal["visible", "user"]
    observed_ms: int
    conditions: str
    live: Live | None = None


class Rollout(_Event, tag="deployment"):
    reason: Literal["start", "resume", "change"]
    components: tuple[Deployment, ...]
    checked: dict[str, Recheck] = {}
    environment: str = ""
    build: str = ""
    since: int = 0
    at: int = 0
    unrecorded: dict[str, str] = {}

    def revisions(self, case: Case) -> tuple[str, ...]:
        revisions = []
        for name in case.dependencies:
            found = [p for p in self.components if p.component == name]
            if len(found) != 1 or not found[0].current(self.environment, self.build, self.at):
                return ()
            if found[0].observed_ms < self.since:
                return ()
            revisions.append(found[0].revision)
        return tuple(revisions)

    def linked(self, case: Case, fix: str) -> bool:
        linked = {p.component for p in self.components if p.correction == fix or fix in p.links}
        parts = case.fix_components or case.dependencies
        return bool(parts and known_revision(fix) and set(parts) <= linked)


class Intermittent(msgspec.Struct, frozen=True, forbid_unknown_fields=True, omit_defaults=True):
    frequency: str
    trigger: str
    impact: str
    independence: str
    threshold: int
    rationale: str
    generation: Marker
    revision: str
    target: str
    value: str
    visual: bool = True

    def __post_init__(self) -> None:
        details = (self.frequency, self.trigger, self.impact, self.independence, self.rationale)
        if not all(map(printable, details)) or not 2 <= self.threshold <= 100:
            raise SettingsError("Complete intermittent details and use a threshold of 2 to 100.")
        if not re.fullmatch(r"[1-9][0-9]{0,5}", self.generation[1]) or not self.target or not self.value:
            raise SettingsError("Use a 1–6 digit positive intermittent generation, target and value.")

    def number(self, offset: int) -> int:
        return int(self.generation[1]) + offset

    def bind(self, live: Live, revision: str, offset: int) -> Live:
        readings = (*live.flags, (self.revision, revision), (self.generation[0], str(self.number(offset))))
        return msgspec.structs.replace(live, flags=readings)


class Decision(_AttemptEvent, tag="decision", frozen=True):
    note: str
    confirmed_intent: Intent | None = None
    deployment_fix: str = ""
    expected: str = ""
    source: str = ""
    authorized: bool = False
    verified: bool = False
    rule: Literal[
        "Current", "Ticket + Code", "Stale Case", "Gap", "Suggestion", "Prerequisite", "Preparation"
    ] = "Gap"
    revision: str = ""
    checkpoint: str = ""
    conditions: str = ""
    general: GeneralQA | None = None
    deployment: Deployment | None = None
    live: Live | None = None
    intermittent: Intermittent | None = None
    offset: int = 0

    def check_preparation(self) -> None:
        change = self.live and self.live.prepare
        if (self.rule == "Preparation") != bool(change) or change and self.expected != change.after:
            raise SettingsError("Match decision.rule and expected to live.prepare and its after state.")

    def requires_deployment(self, start: Start, case: Case) -> bool:
        return start.started_ms > 0 and "VERIFY FIX" in (case.intent, self.confirmed_intent)

    def deployed(self, start: Start, batch: "Batch", at: int) -> bool:
        proof = self.deployment
        return bool(
            proof
            and start.started_ms <= proof.observed_ms
            and proof.matches(batch.environment, self.deployment_fix, batch.build, at)
            and proof.revision == batch.revision
            and (not self.revision or self.revision == proof.revision)
        )


class Confirmation(msgspec.Struct, forbid_unknown_fields=True, omit_defaults=True):
    revision: str
    checkpoint: str
    conditions: str
    expected: str
    build: str = ""


class Assessment(_AttemptEvent, tag="assessment", frozen=True):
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
    general: GeneralQA | None = None

    def supports(self, case: Case, decision: Decision, proof: list["Observation"]) -> bool:
        if not self.actual.strip() or not self.decisive or self.conclusion == "uncertain":
            return False
        if not decision.general:
            routes = set(map(page_route, case.pages))
            return len(routes) != 1 or page_route(proof[-1].route or "") in routes
        if self.general != decision.general or any(o.error or [o.route] != case.pages for o in proof):
            return False
        contradiction = self.conclusion == "contradiction"
        reads = proof[-2:] if contradiction else proof[-1:]
        if any(set(o.began.ops) - {"check", "wait"} for o in reads):
            return False
        ops = [o.began.ops for o in proof]
        if decision.expected == "Interact" and not any(
            {"click", "press", "fill", "select", "hover"}.intersection(batch) for batch in ops
        ):
            return False
        if decision.expected == "Persist":
            if ["click"] not in ops:
                return False
            saved = ops.index(["click"]) + 1
            if (
                saved + 2 >= len(ops)
                or not proof[saved].screenshot
                or set(ops[saved]) - {"check", "wait"}
                or ["goto"] not in ops[saved + 1 :]
            ):
                return False
        images = {o.screenshot for o in reads if o.screenshot}
        return not contradiction or (len(images) == 2 and bool(self.explanation.strip()))

    def __post_init__(self) -> None:
        if not all(map(printable, self.incidentals)):
            raise SettingsError("Use nonblank printable entries in assessment.incidentals.")
        if self.finding and not HEX16.fullmatch(self.finding):
            raise SettingsError("Use 16 lowercase hex digits for assessment.finding.")
        if self.finding and not self.match_basis.strip():
            raise SettingsError("Explain the finding match in assessment.match_basis.")
        if self.cause and not self.independent_evidence.strip():
            raise SettingsError("Provide assessment.independent_evidence for the stated cause.")
        if self.relevance == "unrelated" and not self.exclusion.strip():
            raise SettingsError("Explain unrelated activity in assessment.exclusion.")


class Visit(msgspec.Struct, frozen=True, forbid_unknown_fields=True, omit_defaults=True):
    live: Live
    number: int
    selector: str
    example: int
    frame: str = ""
    generation: int = 0


class Batch(_Event, tag="batch"):
    case: str
    attempt: int
    revision: str
    record: str
    batch: str = ""
    build: str = ""
    graphql_required: bool = False
    visit: Visit | None = None
    checks: tuple[BoundCheck, ...] = ()
    environment: str = ""
    snapshot_id: str = ""
    row: str = ""
    frame: str = ""
    grants: dict[str, str] = {}
    components: dict[str, str] = {}
    revision_source: Literal["observed", "history", "user", "declared", "unknown", "config"] | None = None
    revision_unconfigured: bool = False
    navigation: Navigation | None = None
    verify_api: bool = False
    scan: bool = False

    def valid_snapshot(self) -> bool:
        return re.fullmatch(r"s[0-9]{1,13}", self.snapshot_id) is not None

    def bound(self, live: Live) -> bool:
        return bool(
            self.valid_snapshot()
            and bool(live.identity) == bool(self.row)
            and bool(live.frame_origin) == bool(self.frame)
            and (not self.frame or re.fullmatch(self.snapshot_id + r":f\d+", self.frame))
            and (not self.row or re.fullmatch((self.frame or self.snapshot_id + ":") + r"e\d+", self.row))
        )


class Began(_Event, tag="began"):
    binding: Batch
    at: int
    ops: list[str]


class Observation(_Event, tag="observation"):
    began: Began
    duration_ms: int
    completed: int
    route: str | None
    counts: dict[str, int] | None
    screenshot: str | None
    error: str | None
    errors_observed: tuple[str, ...] = ()
    live_checked: bool = False
    setting_result: tuple[Marker, ...] = ()
    last_clean: tuple[str, str] | None = None
    generation: int = 0

    diagnostics: tuple[dict[str, str | int], ...] = ()
    dropped: int = 0
    raw_console: bool = False
    scan: ScanResult | None = None
    api: ApiResult | None = None

    def __post_init__(self) -> None:
        if self.api and not self.began.binding.verify_api:
            raise ValueError("Unexpected API evidence.")

    def has_counts(self) -> bool:
        required = {"console", "page", "http", "graphql_checked", "graphql_errors", "graphql_incomplete"}
        return required <= (self.counts or {}).keys()

    def activity(self) -> set[str]:
        counts = self.counts or {}
        kinds = {k for k, n in counts.items() if n} - {"graphql_checked", "graphql_during_load"}
        if self.began.ops[:1] == ["goto"]:
            kinds.discard("approved_notice")
        if "graphql_incomplete" in kinds:
            kinds = {k for k in kinds if k == "incomplete_requests" or not k.startswith("incomplete_")}
        checked = counts.get("graphql_checked", 0) - counts.get("graphql_during_load", 0)
        if self.began.binding.graphql_required and checked <= 0:
            kinds.add("graphql_incomplete")
        return kinds


class Fault(_AttemptEvent, tag="fault", frozen=True):
    category: Literal["automation", "environment", "unknown", "safety", "independent"]
    cause: str
    basis: str
    independent_evidence: str = ""


class Review(_Event, tag="review"):
    resolved: list[str] = []
    acknowledged: list[str] = []
    evidence: str = ""
    counts: dict[str, int] = {}
    reset_id: str = ""
    item: str = ""
    source: Literal["", "user", "rule", "observation", "correction"] = ""
    reference: str = ""
    after: int = 0


Input = RefreshJira | Review | Start | Decision | Batch | Assessment | Fault | Rollout
Event = Input | Began | Observation
