"""Validate the shape of browser actions before any step runs."""

import re
from typing import TYPE_CHECKING, get_args, get_type_hints
from urllib.parse import parse_qsl, urlsplit

import msgspec
from playwright.async_api import Page
from playwright.async_api import TimeoutError as BrowserTimeout

from dokimos.core.config import WorkspaceConfig
from dokimos.core.models import REF_TOKEN, Act, MacroStep, StepResult, opt_str
from dokimos.core.report import AttemptFailure, AttemptOutcome
from dokimos.core.sanitize import mask, private

if TYPE_CHECKING:
    from dokimos.browser.snapshot import Snapshot

_ROLES = get_args(get_type_hints(Page.get_by_role)["role"])
_SAFE_CSS = re.compile(
    r"""(?:[.\w#* ,+~-]|>(?!>)|\[(?:data-[\w-]+|id|name|class|type|role|aria-label)(?:=[\w."'-]+)?\])+"""
)


def query_keys(url: str, cfg: WorkspaceConfig) -> tuple[str, ...] | msgspec.UnsetType:
    if not cfg.app.allowed(url):
        return msgspec.UNSET
    query = urlsplit(url).query
    if len(query) > 8192:
        return msgspec.UNSET
    keys = {
        key
        for key, _ in parse_qsl(query, keep_blank_values=True)
        if re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,49}", key) and not private(key) and mask(key) == key
    }
    return tuple(sorted(keys)) or msgspec.UNSET


def parse_selector(target: str, checking: bool) -> tuple[str, str]:
    prefix, _, value = target.partition(":")
    if prefix == "role" and not named_role(target):
        raise ValueError("Use a role with its accessible name, e.g. role:button:Details.")
    if prefix not in ("text", "testid", "role", "css") or not value.strip():
        raise ValueError("Invalid selector. Use text:Details, testid:search or css:#search.")
    if prefix == "css" and (
        value.rstrip().endswith(("[", "(", ",", ">"))
        or (checking and not _SAFE_CSS.fullmatch(value))
        or (not re.search(r"""['"\\:]""", value) and re.search(r"(?:^|,)\s*,|[.#](?![\w-])|\[[^][]*$", value))
    ):
        raise ValueError("Invalid selector. Use a fresh Snapshot Ref or simple CSS.")
    if checking and prefix in ("role", "text") and mask(target) != target:
        raise ValueError("Use a non-sensitive selector for a UI check.")
    return prefix, value


def named_role(target: str) -> tuple[str, str] | None:
    prefix, _, value = target.partition(":")
    role, _, name = value.partition(":")
    return (role, name) if prefix == "role" and role in _ROLES and name.strip() else None


def safe_identity(value: str) -> bool:
    return len(value) <= 300 and mask(value) == value


def check_value(step: MacroStep) -> str:
    value = opt_str(step.value) or ""
    if opt_str(step.save_as) is not None:
        raise ValueError("Omit save_as for a UI check.")
    if value.startswith("text="):
        expected = value[5:].strip()
        if not expected or not safe_identity(expected):
            raise ValueError("Use short, non-sensitive text for a UI check.")
    elif not re.fullmatch(
        r"visible|hidden|enabled|disabled|checked|unchecked|pressed|expanded|editable|readonly|"
        r"valid|invalid|retained|count=[0-9]{1,9}",
        value,
    ):
        raise ValueError("Use a supported UI check such as pressed, visible, count=0 or text=Details.")
    return value


def validate_find(find: str | None) -> None:
    if find is not None and not 1 <= len(find.strip()) <= 80:
        raise ValueError("Use 1 to 80 nonblank characters for find.")


def validate_act(cmd: Act) -> str | None:
    if not 1 <= len(cmd.steps) <= 20 or not re.fullmatch(r"[a-zA-Z0-9][\w.-]{0,79}", cmd.run_id):
        raise ValueError("Use 1 to 20 steps and a simple run ID.")
    filtered = cmd.scope is not None or cmd.find is not None
    if not cmd.snapshot and filtered:
        return "Use snapshot=true for find or scope. For actions use steps[i].scope."
    if cmd.burst and any(
        step.op == "eval" or (step.op == "press" and not (step.target or "").strip()) for step in cmd.steps
    ):
        return "Burst requires scoped actions. Omit scripts and unscoped keys."
    first = cmd.steps[0]
    if any(step.op == "scroll" for step in cmd.steps):
        if filtered or not first.scope or cmd.steps != [MacroStep("scroll", scope=first.scope)]:
            return "Use scroll alone with only steps[i].scope set to a frame or scrollable subtree ref."
        return None
    if any(step.op == "field_state" for step in cmd.steps):
        target_only = cmd.steps == [MacroStep("field_state", first.target)]
        if not target_only or cmd.screenshot or cmd.snapshot or not REF_TOKEN.fullmatch(first.target or ""):
            return "Use field_state alone with only a target ref and no screenshot or snapshot."
        return None
    for index, step in enumerate(cmd.steps, 1):
        try:
            _validate_step(step)
        except ValueError as exc:
            return f"Step {index} ({step.op}): {exc}"
    return None


def _validate_step(step: MacroStep) -> None:
    op, target, value = step.op, step.target or "", opt_str(step.value)
    scope, name = opt_str(step.scope), opt_str(step.save_as)
    reserved = name and (":" in name or REF_TOKEN.fullmatch(name))
    if name is not None and (reserved or not name.strip() or not safe_identity(name)):
        raise ValueError("Use a short, non-sensitive intent name without a colon or Snapshot Ref syntax.")
    if op == "goto":
        fields = dict(value=value, scope=scope, save_as=name)
        extra = " and ".join(field for field, given in fields.items() if given is not None)
        if extra or not target.strip():
            raise ValueError((f"Omit {extra}. " if extra else "") + "Put the goto URL in target only.")
    elif op in ("back", "reload"):
        if step != MacroStep(op):
            raise ValueError("Use back or reload without target, value, scope or save_as.")
    elif op == "eval":
        if not (value or target).strip() or name or (value is not None and step.target is not None):
            raise ValueError("Use one script in value or target and omit save_as.")
    elif op == "press" and not target:
        if not value or scope is not None or name:
            raise ValueError("Give press a key in value. With scope or save_as, include a target.")
    else:
        _validate_target(step, target, value)


def _validate_target(step: MacroStep, target: str, value: str | None) -> None:
    if step.op == "wait" and (not target.strip() or value is not None):
        raise ValueError("wait needs a target like text:Details and omits value (no timed delay).")
    if not target.strip():
        raise ValueError("Give a target like text:Details.")
    if (step.op in ("fill", "select") and value is None) or (step.op == "press" and not value):
        raise ValueError("Provide a value or key.")
    if step.op in ("click", "hover") and value is not None:
        raise ValueError("Omit value for click and hover.")
    if step.op == "check":
        check_value(step)
    if (":" in target or opt_str(step.scope) is not None) and not REF_TOKEN.fullmatch(target):
        parse_selector(target, step.op == "check")


def rejection(
    reason: str,
    failure: AttemptFailure | None,
    *,
    expired: bool = False,
    counts: dict[str, int] | None = None,
) -> AttemptOutcome:
    """Refuse a call before any of its steps start."""
    result = StepResult(False, 0, "", auth_expired=expired, error=reason, evidence=counts)
    return AttemptOutcome(result, failure)


def timeout_hint(view: "Snapshot", step: MacroStep, root: str | None = None) -> str:
    if step.op in ("goto", "eval"):
        return f"{step.op} timed out. Check readiness."
    root = root or view.describe_root(opt_str(step.scope), step.target)
    return f"Locator timed out in {root}. Check frame, readiness, visibility and active filters."


def step_error(view: "Snapshot", exc: Exception, step: MacroStep) -> tuple[str, type[Exception] | None]:
    if isinstance(exc, ValueError):
        return str(exc), type(exc)
    if isinstance(exc, (BrowserTimeout, TimeoutError)):
        return timeout_hint(view, step), None
    invalid = "selector" in str(exc).lower()
    return "Invalid selector." if invalid else "Browser step failed. Take a new snapshot.", None
