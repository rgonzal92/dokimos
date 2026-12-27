"""Values shared across storage, browser and command-line tools."""

import re
from typing import Annotated, Literal

import msgspec

from dokimos.core.operations import MapMode, Operation

SHORT_REF = re.compile(r"f\d+(?:e\d+)?|e\d+")
# A snapshot ID is "s" and the generation number, as captures write it.
_SNAPSHOT_ID = re.compile(r"s\d+")
REF_TOKEN = re.compile(rf"(?:{_SNAPSHOT_ID.pattern}:)?(?:{SHORT_REF.pattern})")


class Locator(msgspec.Struct, frozen=True):
    page_id: int
    intent: str
    frame_chain: str = ""
    test_id: str | None = None
    aria_role: str | None = None
    aria_name: str | None = None
    stable_selector: str | None = None


class MacroStep(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    op: Operation
    target: str | None = None
    value: str | None | msgspec.UnsetType = msgspec.UNSET
    scope: str | None | msgspec.UnsetType = msgspec.UNSET
    save_as: str | None | msgspec.UnsetType = msgspec.UNSET


def opt_str(value: str | None | msgspec.UnsetType) -> str | None:
    return None if value is msgspec.UNSET else value


def package_import(ref: str) -> bool:
    """Leave ordinary package exports outside application name resolution."""
    return "#" in ref and not ref.startswith((".", "@/", "~/", "#", "/"))


class AliasOrigin(msgspec.Struct, frozen=True):
    file: str
    module: str
    key: str
    handle: str


REDIRECTS = frozenset({"Navigate", "Redirect"})
WEB_STORAGE = ("localStorage", "sessionStorage")


class Effect(msgspec.Struct, omit_defaults=True):
    """One thing the code does. `hidden` is a digest of the conditions that `when` shows only as `?`."""

    line: int
    action: str
    subject: str
    value: str = ""
    when: str = ""
    binding: str = ""
    guards: tuple[str, ...] = ()
    storage: str = ""
    hidden: str = ""
    shared_input: bool = False

    @property
    def has_unknown(self) -> bool:
        return any("?" in part.replace("??", "") for part in (self.subject, self.value, self.when))

    @property
    def setting_key(self) -> str:
        if self.action not in {"reads", "writes"} or self.subject == "?":
            return ""
        return f"{self.storage}:{self.subject}" if self.storage else self.subject


class Input(msgspec.Struct, omit_defaults=True):
    field: str
    binding: str
    line: int
    target: str = ""
    prop: str = ""
    parent: str = ""
    state: str = ""
    producer: str = ""
    call_line: int = 0
    uncertain: bool = False


class FrameMessage(msgspec.Struct, omit_defaults=True):
    config: str
    line: int
    matcher: str = ""
    fields: tuple[str, ...] = ()
    checked: tuple[str, ...] = ()
    route: str = ""
    producers: dict[str, tuple[str, int]] = {}
    sender: str = ""
    factory: str = ""
    env: str = ""
    state: str = ""
    paths: tuple[str, ...] = ()
    guard: int = 0
    issue: str = ""


class ControlRules(msgspec.Struct, array_like=True, frozen=True):
    """One field's slice of rules, with length offsets, schema type and known form owner."""

    start: int
    end: int
    lengths: tuple[int, ...] = ()
    field_type: str = ""
    form_id: str = ""


class Symbol(msgspec.Struct, omit_defaults=True):
    kind: str
    name: str
    line: int
    refs: list[tuple[str, str]] = []
    rules: list[tuple[str, str, str]] = []
    control_rules: list[ControlRules] = []
    aliases: list[str] = []
    effects: list[Effect] = []
    inputs: list[Input] = []
    frame: FrameMessage | None = None
    route_matcher: bool = False
    frame_factory: bool = False
    parameters: tuple[str, ...] = ()
    ambiguous: bool = False
    exported: bool = False
    forwards: bool = False
    wrapped: dict[str, tuple[int, str]] = {}
    clients: list[tuple[int, str]] = []
    reason: str = ""
    category: str = ""
    owner: str | tuple[str, ...] = ""
    issues: list[str] = []
    controls: list[tuple[Locator, str]] = []
    frames: list[str] = []
    links: list[tuple[str, str]] = []
    headings: list[str] = []
    spreads: list[str] = []
    fragments: list[str] = []


HTTP_STATUSES = range(100, 600)


class Finding(msgspec.Struct, frozen=True):
    route: str
    title: str
    symptom: str
    severity: str = "medium"
    ticket_key: str | None = None
    endpoint: str | None = None
    http_status: int | None = None
    screenshot_path: str | None = None


class FieldState(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    type: Literal["number"]
    editable: bool
    required: bool
    focused: bool
    min_present: bool
    max_present: bool
    aria_invalid: Literal["true", "false", "absent", "other"]
    group_start: Literal["visible", "inactive", "unknown"]
    group_end: Literal["visible", "inactive", "unknown"]


class BoundCheck(msgspec.Struct, frozen=True):
    case: str
    attempt: int
    expected: str
    digest: str


class CheckResult(msgspec.Struct, frozen=True):
    case: str
    attempt: int
    batch: str
    completed: int
    screenshot: str | None
    counts: dict[str, int] | None
    error: str | None
    duration_ms: int
    errors_observed: tuple[str, ...]


class StepResult(msgspec.Struct, frozen=True):
    ok: bool
    steps_completed: int
    current_url: str
    matched_route: str | None = None
    healed_locators: tuple[str, ...] = ()
    errors_observed: tuple[str, ...] = ()
    screenshot_path: str | None = None
    auth_expired: bool = False
    error: str | None = None
    eval_results: tuple[str, ...] = ()
    evidence: dict[str, int] | None = None
    cache: tuple[tuple[int, str, str], ...] = ()
    field_state: FieldState | msgspec.UnsetType = msgspec.UNSET
    prior_activity: str | msgspec.UnsetType = msgspec.UNSET
    snapshot: str | msgspec.UnsetType = msgspec.UNSET
    check_failed: bool | msgspec.UnsetType = msgspec.UNSET
    query_keys: tuple[str, ...] | msgspec.UnsetType = msgspec.UNSET
    checks: tuple[CheckResult, ...] | msgspec.UnsetType = msgspec.UNSET
    unattempted: tuple[str, ...] | msgspec.UnsetType = msgspec.UNSET


class Act(msgspec.Struct, forbid_unknown_fields=True):
    steps: Annotated[list[MacroStep], msgspec.Meta(min_length=1, max_length=20)]
    run_id: str = "local"
    screenshot: bool = False
    snapshot: bool = False
    snapshot_id: str | None = None
    scope: str | None = None
    find: str | None = None
    burst: bool = False


def split_ref(token: str) -> tuple[str, str]:
    """Split a full ref, cursor or scope into its snapshot ID and the part after the first colon."""
    generation, _, rest = token.partition(":")
    return generation, rest


ABSENCE_REF_HINT = "Use a stable selector (role:, testid:, text:, or simple css:) in the verified scope."


def absence(step: MacroStep) -> bool:
    return step.op == "check" and bool(re.fullmatch(r"hidden|count=0+", opt_str(step.value) or ""))


def qualify_ref(token: str | None, snapshot_id: str | None, *, absent: bool = False) -> str | None:
    """Give a short ref its snapshot ID. Leave selectors, saved names and full refs as written."""
    if snapshot_id is not None and not _SNAPSHOT_ID.fullmatch(snapshot_id):
        raise ValueError("Copy snapshot_id from the first line of a snapshot, such as s12.")
    if token is None or not REF_TOKEN.fullmatch(token):
        return token
    if ":" not in token:
        if snapshot_id is None:
            raise ValueError("Add snapshot_id from the snapshot's first line to use short refs.")
        return f"{snapshot_id}:{token}"
    if snapshot_id not in (None, split_ref(token)[0]):
        hint = ABSENCE_REF_HINT if absent else "Use one snapshot per call."
        raise ValueError(f"Ref is from a different snapshot than snapshot_id. {hint}")
    return token


def qualify(cmd: Act) -> Act:
    """Give short refs in the steps the call's snapshot ID, which must then be the current snapshot."""
    steps = [
        msgspec.structs.replace(
            step,
            target=step.target
            if step.op in ("goto", "eval")
            else qualify_ref(step.target, cmd.snapshot_id, absent=absence(step)),
            scope=qualify_ref(scope, cmd.snapshot_id) if isinstance(scope := step.scope, str) else scope,
        )
        for step in cmd.steps
    ]
    scope = qualify_ref(cmd.scope, cmd.snapshot_id)
    return msgspec.structs.replace(cmd, steps=steps, scope=scope)


class Snapshot(msgspec.Struct, forbid_unknown_fields=True):
    scope: str | None = None
    max_lines: int = 120
    cursor: str | None = None
    find: str | None = None
    snapshot_id: str | None = None


class Reset(msgspec.Struct, forbid_unknown_fields=True):
    reload_auth: bool = True


class MapQuery(msgspec.Struct, forbid_unknown_fields=True):
    mode: MapMode
    target: str | None = None
    focus: str | None = None
    gaps: str | None = None
    setting: str | None = None
    criterion: str | None = None
    cite: str | None = None
    page: int | None = None
    top: int = 10
    source: int | None = None
    files: bool = False
    details: bool = False
    reason: str | None = None
    after: str | None = None
    timeout: float | None = None
    max_nodes: int | None = None


type Command = Act | Snapshot | Reset


class Outcome(msgspec.Struct, frozen=True):
    text: str = ""
    result: StepResult | None = None
    error: str = ""
