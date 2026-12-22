import re
from typing import Literal

import msgspec

from dokimos.core import SettingsError
from dokimos.core.models import BoundCheck
from dokimos.core.sanitize import private

ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
UNKNOWN_REVISIONS = {"unknown", "pending", "unverified"}
Intent = Literal["REPRODUCE", "VERIFY FIX", "CHECK BEHAVIOR"]


class Case(msgspec.Struct, forbid_unknown_fields=True, omit_defaults=True):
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

    def __post_init__(self) -> None:
        if any(not ID.fullmatch(alias) or private(alias) for alias in self.shared):
            raise SettingsError("Use non-sensitive IDs for cases[].shared.")
        deps, fixes = set(self.dependencies), set(self.fix_components)
        if len(deps) != len(self.dependencies) or not all(map(ID.fullmatch, deps)):
            raise SettingsError("Use distinct valid IDs for cases[].dependencies.")
        if not fixes <= deps or len(fixes) != len(self.fix_components):
            raise SettingsError("Use distinct fix_components from the case dependencies.")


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
    started_ms: int = 0
    observations: dict[str, str] = {}
    requirements: dict[str, str] = {}

    scoped: bool = False
    advisories: dict[str, Literal["mapping", "automation", "lead"]] = {}

    def scope(self) -> dict[str, dict[str, list[str]]]:
        """Link claims and Pages to the selected checks, including unassigned ticket work."""
        criteria = {item: list[str]() for item in self.criteria if self.command != "run"}
        pages = {item: list[str]() for item in self.pages if self.command != "run"}
        selected = set(self.selected)
        for case in self.cases:
            if case.id in selected:
                for item in case.criteria:
                    criteria.setdefault(item, []).append(case.id)
                for item in case.pages:
                    pages.setdefault(item, []).append(case.id)
        return {"Criteria": criteria, "Pages": pages}


class _AttemptEvent(msgspec.Struct, tag_field="kind", forbid_unknown_fields=True, omit_defaults=True):
    case: str
    attempt: int


class GeneralQA(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    application: str
    role: str
    build: str
    prerequisites: tuple[str, ...]


def _known(value: str) -> bool:
    return bool(ID.fullmatch(value) and value.lower() not in UNKNOWN_REVISIONS)


class Deployment(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    source: Literal["visible", "history", "user"]
    observed_ms: int
    environment: str
    component: str
    revision: str
    correction: str

    def current(self, target: str, build: str, at: int) -> bool:
        return bool(
            0 < self.observed_ms <= at
            and self.environment
            and self.environment == target
            and _known(self.component)
            and _known(self.revision)
            and self.revision != build
        )

    def matches(self, target: str, correction: str, build: str, at: int) -> bool:
        return bool(self.current(target, build, at) and _known(correction) and self.correction == correction)


Marker = tuple[str, str]
SHARED_CONTROL = r"\b(?:On|Off)\s+v[0-9]+\b"
_RESTRICTED = re.compile(
    r"permis|secur|access|auth(?:entication|orization|\b)|admin|privilege|mfa|2fa|sso|role|"
    r"prod(?:uction)?\b|polic(?:y|ies)|grant|login|protect|firewall|encryption",
    re.I,
)


class SharedSetting(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    protection: str
    version: Marker
    receipt: Marker
    operation: str

    def __post_init__(self) -> None:
        if self.protection != "staging-display-cas" or not re.fullmatch(
            r"v(?:0|[1-9][0-9]{0,4})", self.version[1]
        ):
            raise SettingsError("Use protection staging-display-cas and version like v1 in prepare.shared.")
        if not ID.fullmatch(self.operation) or self.operation == self.receipt[1] or private(self.operation):
            raise SettingsError("Use a non-sensitive shared.operation ID distinct from the receipt.")

    def result(self) -> tuple[Marker, Marker]:
        return (self.version[0], f"v{int(self.version[1][1:]) + 1}"), (self.receipt[0], self.operation)


class Preparation(msgspec.Struct, frozen=True, forbid_unknown_fields=True, omit_defaults=True):
    record: str
    designation: Literal["user", "rule"]
    button: str
    effects: tuple[Literal["save", "create", "edit", "send", "command", "delete"], ...]
    after: str
    cleanup: Literal["restore", "manual", "none"]
    restore: str = ""
    shared: SharedSetting | None = None

    def __post_init__(self) -> None:
        if not self.effects or len(self.effects) != len(set(self.effects)):
            raise SettingsError("List the approved prepare.effects once each. At least one is required.")
        if not ID.fullmatch(self.record) or private(self.record):
            raise SettingsError("Use a non-sensitive record ID in prepare.record.")
        for name in (self.button, self.after):
            if not re.fullmatch(r"[\w ./-]{1,80}", name) or private(name) or name != " ".join(name.split()):
                raise SettingsError("Use short, safe prepare.button and prepare.after labels.")


class Live(msgspec.Struct, frozen=True, forbid_unknown_fields=True, omit_defaults=True):
    route: str
    account: Marker
    agency: Marker
    role: Marker
    ready: Marker
    identity: Marker | None = None
    state: Marker | None = None
    frame_origin: str = ""
    flags: tuple[Marker, ...] = ()
    settings: tuple[Marker, ...] = ()
    comparison: tuple[Marker, Marker, Marker] | None = None
    prepare: Preparation | None = None
    release: Marker | None = None

    def component(self) -> tuple[Marker, ...]:
        return (self.ready, *self.flags, *self.settings, *(self.comparison or ()))

    def row(self, *, result: bool = False) -> tuple[Marker, ...]:
        if not self.identity or not self.state:
            return ()
        change = self.prepare
        state = (self.state[0], change.after) if result and change else self.state
        if not change or not (shared := change.shared):
            return self.identity, state
        if result:
            return self.identity, state, *shared.result()
        return self.identity, state, shared.version, shared.receipt, ("button", change.button)

    def _check_change(self, change: Preparation) -> None:
        if not self.identity or not self.state or self.state[1] == change.after:
            raise SettingsError("Check live.identity and live.state. Stop if already prepared.")
        labels = (*self.ready, *self.identity, *self.state, change.record, change.button, change.after)
        if any(_RESTRICTED.search(x) for x in (*labels, self.route, self.frame_origin, self.agency[1])):
            raise SettingsError("Restricted live.prepare target. Stop without acting.")
        shared = change.shared
        if not shared:
            if re.search(r"shared|global|feature.?flag|" + SHARED_CONTROL, " ".join(labels), re.I):
                raise SettingsError("Stop. Shared controls require approved live.prepare.shared.")
            return
        if (
            not re.search(r"\bstaging\b", self.ready[1], re.I)
            or int(shared.version[1][1:]) > (99998 if change.restore else 99997)
            or change.designation != "user"
            or change.button != f"{self.identity[1]} {change.after} {shared.version[1]} {shared.operation}"
            or {self.state[1], change.after} != {"On", "Off"}
            or change.cleanup != ("none" if change.restore else "restore")
            or set(change.effects) - {"save", "edit"}
        ):
            raise SettingsError("Stop. Verify live.prepare.shared staging, version, change and cleanup.")

    def __post_init__(self) -> None:
        if self.prepare:
            self._check_change(self.prepare)
        if bool(self.identity) != bool(self.state):
            raise SettingsError("Supply live.identity and live.state together.")
        if private(self.route) or not re.fullmatch(r"/[\w./:-]*", self.route):
            raise SettingsError("Use a non-sensitive path beginning with / for live.route.")
        if self.frame_origin and not re.fullmatch(r"https?://[\w.-]+(?::\d+)?", self.frame_origin):
            raise SettingsError("Use only the HTTP or HTTPS origin and optional port in live.frame_origin.")
        if self.comparison and self.comparison[0][1] == self.comparison[1][1]:
            raise SettingsError("Use two distinct observed values in live.comparison.")
        pairs = [self.account, self.agency, self.role, *self.component(), *self.row()]
        if self.release:
            pairs.append(self.release)
        if len(pairs) > 20 or len({p[0] for p in pairs}) != len(pairs):
            raise SettingsError("Use at most 20 live markers with distinct names.")
        for pair in pairs:
            if (
                not re.fullmatch(r"[#.]?[a-zA-Z_][\w-]{0,79}", pair[0])
                or not re.fullmatch(r"[\w .:/-]{1,80}", pair[1])
                or pair[1] != " ".join(pair[1].split())
                or any(map(private, pair))
            ):
                raise SettingsError("Use safe, distinct live marker names and short non-sensitive values.")


class Recheck(msgspec.Struct, forbid_unknown_fields=True, omit_defaults=True):
    source: Literal["visible", "user"]
    observed_ms: int
    conditions: str
    live: Live | None = None


class Rollout(
    msgspec.Struct, tag="deployment", tag_field="kind", forbid_unknown_fields=True, omit_defaults=True
):
    reason: Literal["start", "resume", "change"]
    components: tuple[Deployment, ...]
    checked: dict[str, Recheck] = {}
    environment: str = ""
    build: str = ""
    since: int = 0
    at: int = 0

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
        linked = {p.component for p in self.components if p.correction == fix}
        parts = case.fix_components or case.dependencies
        return bool(parts and _known(fix) and set(parts) <= linked)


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
        if not all(s.strip() and s.isprintable() for s in details) or not 2 <= self.threshold <= 100:
            raise SettingsError("Complete intermittent details and use a threshold of 2 to 100.")
        if not re.fullmatch(r"[1-9][0-9]{0,5}", self.generation[1]) or not self.target or not self.value:
            raise SettingsError("Use a 1–6 digit positive intermittent generation, target and value.")

    def number(self, offset: int) -> int:
        return int(self.generation[1]) + offset

    def bind(self, live: Live, revision: str, offset: int) -> Live:
        readings = (*live.flags, (self.revision, revision), (self.generation[0], str(self.number(offset))))
        return msgspec.structs.replace(live, flags=readings)


class Decision(_AttemptEvent, tag="decision"):
    note: str
    confirmed_intent: Intent | None = None
    deployment_fix: str = ""
    expected: str = ""
    source: str = ""
    authorized: bool = False
    verified: bool = False
    rule: Literal["Current", "Stale Case", "Gap", "Suggestion", "Prerequisite", "Preparation"] = "Gap"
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
    general: GeneralQA | None = None

    def supports(self, case: Case, decision: Decision, proof: list["Observation"]) -> bool:
        if not self.actual.strip() or not self.decisive or self.conclusion == "uncertain":
            return False
        if not decision.general:
            return True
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
        if any(not item.strip() or not item.isprintable() for item in self.incidentals):
            raise SettingsError("Use nonblank printable entries in assessment.incidentals.")
        if self.finding and not re.fullmatch("[0-9a-f]{16}", self.finding):
            raise SettingsError("Use 16 lowercase hex digits for assessment.finding.")
        if self.finding and not self.match_basis.strip():
            raise SettingsError("Explain the finding match in assessment.match_basis.")
        if self.cause and not self.independent_evidence.strip():
            raise SettingsError("Provide assessment.independent_evidence for the stated cause.")
        if self.relevance == "unrelated" and not self.exclusion.strip():
            raise SettingsError("Explain unrelated activity in assessment.exclusion.")


class Visit(msgspec.Struct, forbid_unknown_fields=True, omit_defaults=True):
    live: Live
    number: int
    selector: str
    example: int
    frame: str = ""
    generation: int = 0


class Batch(_AttemptEvent, tag="batch"):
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
    revision_source: Literal["observed", "history", "user", "declared", "unknown"] | None = None

    def bound(self, live: Live) -> bool:
        return bool(
            re.fullmatch(r"s[0-9]{1,13}", self.snapshot_id)
            and bool(live.identity) == bool(self.row)
            and bool(live.frame_origin) == bool(self.frame)
            and (not self.frame or re.fullmatch(self.snapshot_id + r":f\d+", self.frame))
            and (not self.row or re.fullmatch((self.frame or self.snapshot_id + ":") + r"e\d+", self.row))
        )


class Began(msgspec.Struct, tag="began", tag_field="kind", forbid_unknown_fields=True, omit_defaults=True):
    binding: Batch
    at: int
    ops: list[str]

    def check_save(self, events: list["Event"]) -> None:
        if self.ops != ["click"] or any(
            isinstance(e, Began) and e.binding.case == self.binding.case and "click" in e.ops for e in events
        ):
            raise ValueError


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
    live_checked: bool = False
    setting_result: tuple[Marker, ...] = ()
    last_clean: tuple[str, str] | None = None
    generation: int = 0

    diagnostics: tuple[dict[str, str | int], ...] = ()
    dropped: int = 0

    def has_counts(self) -> bool:
        required = {"console", "page", "http", "graphql_checked", "graphql_errors", "graphql_incomplete"}
        return required <= (self.counts or {}).keys()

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
    independent_evidence: str = ""


class Review(msgspec.Struct, tag="review", tag_field="kind", forbid_unknown_fields=True, omit_defaults=True):
    resolved: list[str] = []
    acknowledged: list[str] = []
    evidence: str = ""
    counts: dict[str, int] = {}
    reset_id: str = ""
    item: str = ""
    source: Literal["", "user", "rule", "observation", "correction"] = ""
    reference: str = ""
    after: int = 0


Input = Review | Start | Decision | Batch | Assessment | Fault | Rollout
Event = Input | Began | Observation
