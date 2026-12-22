"""Validate browser action batches and save their original screenshots."""

import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import monotonic_ns
from typing import get_args, get_type_hints
from urllib.parse import parse_qsl, urlsplit

import msgspec
from playwright.async_api import Page

from dokimos.browser._checkpoint import Checkpoint
from dokimos.browser._refs import REF_TOKEN, qualify
from dokimos.core.build import running_build
from dokimos.core.config import WorkspaceConfig
from dokimos.core.models import Act, CheckResult, MacroStep, Outcome, StepResult, opt_str
from dokimos.core.report import (
    BATCH_PREFIX,
    DEFAULT_ENV,
    READ_ONLY,
    Batch,
    Began,
    Decision,
    Event,
    Fault,
    Live,
    Observation,
    fingerprint,
    journal,
    run_lock,
)
from dokimos.core.sanitize import mask, private
from dokimos.store import db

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


def save_png(run_id: str, prefix: str, png: bytes) -> str:
    runs = Path(".dokimos/runs")
    folder = runs / run_id
    for directory in (runs, folder):
        directory.mkdir(mode=0o700, exist_ok=True)
        if directory.is_symlink():
            raise ValueError("Unsafe screenshot folder.")
    with NamedTemporaryFile(
        dir=folder, prefix=f"{prefix}-{db.now_ms()}-", suffix=".png", delete=False
    ) as stream:
        stream.write(png)
        return str(folder / Path(stream.name).name)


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
        if not target.strip() or (scope, name, value) != (None, None, None):
            raise ValueError("Put the goto URL in target only.")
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
    if not target.strip():
        raise ValueError("Give a target like text:Details.")
    if (step.op in ("fill", "select") and value is None) or (step.op == "press" and not value):
        raise ValueError("Provide a value or key.")
    if step.op in ("click", "hover", "wait") and value is not None:
        raise ValueError("Omit value for click, hover and wait.")
    if step.op == "check":
        check_value(step)
    if (":" in target or opt_str(step.scope) is not None) and not REF_TOKEN.fullmatch(target):
        parse_selector(target, step.op == "check")


def _batch_error(began: Began, decision: Decision, result: StepResult, recovery: str | None) -> str | None:
    stopped_read = not result.steps_completed and set(began.ops) <= READ_ONLY
    if result.auth_expired:
        if stopped_read:
            return "auth_navigation" if began.ops == ["goto"] else "auth_read"
        return "auth"
    if recovery == "stale_preflight":
        return "preflight"
    if result.check_failed is True:
        return "check_failed"
    if recovery and (set(began.ops) <= READ_ONLY or recovery in ("safety", "prerequisite")):
        return recovery
    general = decision.general
    if general and not (result.current_url + "/").startswith(general.application.rstrip("/") + "/"):
        return "application mismatch"
    if result.ok:
        return None
    return "read_interrupted" if stopped_read else "execution"


def _request(cmd: Act, batch: Batch, d: Decision) -> tuple[Act, Live | None]:
    if v := batch.visit:
        live = msgspec.structs.replace(v.live, flags=(*v.live.flags, (v.selector, str(v.number))))
        expected = [
            MacroStep("goto", live.route.replace(":id", str(v.number))),
            MacroStep("wait", "css:" + live.ready[0]),
            MacroStep("check", "css:" + v.selector, f"text={v.number}"),
        ]
        if cmd != Act(expected, cmd.run_id, screenshot=True) or validate_act(cmd):
            raise ValueError
        return cmd, live
    plan = d.intermittent
    if not plan:
        return cmd, d.live
    if not d.live or validate_act(cmd) or len(cmd.steps) != 1 or cmd.snapshot or cmd.burst:
        raise ValueError
    step = qualify(cmd).steps[0]
    if (
        step.op != "check"
        or step.target != plan.target
        or check_value(step) != plan.value
        or opt_str(step.scope) != (batch.row or batch.frame or None)
        or cmd.snapshot_id not in (None, batch.snapshot_id)
    ):
        raise ValueError
    parse_selector(plan.target, True)
    capture = cmd.screenshot or plan.visual or d.offset in (0, plan.threshold - 1)
    return msgspec.structs.replace(cmd, screenshot=capture), plan.bind(d.live, batch.revision, d.offset)


type Action = Callable[[Act, Batch | None, Live | None], Awaitable[tuple[StepResult, str | None]]]


def _observation(
    began: Began,
    d: Decision,
    result: StepResult,
    recovery: str | None,
    elapsed: int,
) -> Observation:
    error = _batch_error(began, d, result, recovery)
    live = d.live
    checked = bool(live and error in (None, "check_failed"))
    obs = Observation(
        began,
        elapsed // 1_000_000,
        result.steps_completed,
        result.matched_route,
        result.evidence,
        result.screenshot_path,
        error,
        result.errors_observed,
        checked,
        live.row(result=True) if live and live.prepare and live.prepare.shared and not error else (),
        generation=d.intermittent.number(d.offset) if checked and d.intermittent else 0,
    )
    if (
        error == "check_failed"
        and not live
        and 0 <= obs.completed < len(began.ops) - 1
        and began.ops[obs.completed] == "check"
        and set(began.ops) <= {"check", "wait"}
        and obs.screenshot
        and obs.has_counts()
        and not obs.errors_observed
        and not obs.activity()
    ):
        obs.error = "partial_check_failed"
    return obs


_UNSAFE = ("safety", "auth", "auth_navigation", "auth_read")


async def _run(
    cmd: Act,
    act: Action,
    clock: Callable[[], int],
    checkpoint: Checkpoint,
    events: list[Event],
    append: Callable[[Event], None],
) -> Outcome:
    batch = events[-1]
    if not isinstance(batch, Batch) or batch.batch != cmd.run_id or batch.build != running_build():
        raise ValueError
    run = cmd.run_id.split(".", 2)[-1]
    d = next(e for e in reversed(events) if isinstance(e, Decision))
    if d.offset or batch.grants and cmd.burst:
        raise ValueError
    checkpoint.sampling = bool(d.intermittent)
    deadline = clock() + 30_000_000_000
    previous, png = "", b""
    while True:
        request, live = _request(msgspec.structs.replace(cmd, run_id=run), batch, d)
        began = Began(batch, db.now_ms(), [step.op for step in cmd.steps])
        append(began)
        started = clock()
        result, recovery = await act(request, batch, live)
        ended = clock()
        obs = _observation(began, d, result, recovery, ended - started)
        if batch.visit and not obs.error and (obs.activity() or obs.errors_observed or not obs.has_counts()):
            obs.error = "execution"
            result = msgspec.structs.replace(result, ok=False, error="Check arrival activity. Stop.")
        stopped = bool(obs.error or obs.activity() or obs.errors_observed)
        done = stopped or not d.intermittent or d.offset + 1 >= d.intermittent.threshold or ended >= deadline
        if previous and stopped:
            obs.last_clean = (previous, save_png(run, "step", png))
        if done and checkpoint.pending and obs.error not in _UNSAFE:
            obs.screenshot = save_png(run, "step", checkpoint.pending)
            result = msgspec.structs.replace(result, screenshot_path=obs.screenshot)
        obs.diagnostics, obs.dropped = checkpoint.diagnostics
        append(obs)
        if live and obs.error in _UNSAFE:
            append(Fault(batch.case, batch.attempt, "safety", obs.error, "Session or identity unverified"))
        if done:
            return Outcome(result=result)
        previous, png = (batch.batch, checkpoint.pending) if checkpoint.pending else ("", b"")
        checkpoint.pending = None
        d = msgspec.structs.replace(d, attempt=d.attempt + 1, offset=d.offset + 1)
        batch = msgspec.structs.replace(batch, batch=DEFAULT_ENV.batch_id(run), attempt=d.attempt)
        append(d)
        append(batch)


async def record_batch(
    cmd: Act,
    act: Action,
    clock: Callable[[], int] = monotonic_ns,
    checkpoint: Checkpoint | None = None,
) -> Outcome:
    if not cmd.run_id.startswith(BATCH_PREFIX):
        if any(s.op not in READ_ONLY for s in cmd.steps):
            with run_lock() as folder:
                if folder.exists() and any(p.name.startswith(".active-") for p in folder.iterdir()):
                    raise ValueError(
                        "Active run. Request a fresh batch and copy its ID into run_id before acting."
                    )
                result, _ = await act(cmd, None, None)
        else:
            result, _ = await act(cmd, None, None)
        return Outcome(result=result)
    run = cmd.run_id.split(".", 2)[-1]
    try:
        with journal(run) as (events, append):
            if not (Path(".dokimos/runs") / (".active-" + run)).is_file():
                raise ValueError
            batch = events[-1]
            execute = _group if isinstance(batch, Batch) and batch.checks else _run
            return await execute(cmd, act, clock, checkpoint or Checkpoint(), events, append)
    except (ValueError, OSError) as exc:
        raise ValueError("Invalid batch or unavailable evidence. Stop. Never replay.") from exc
    finally:
        if checkpoint:
            checkpoint.sampling = False
            checkpoint.pending = None


def _validate_checks(cmd: Act, batch: Batch) -> None:
    if (
        batch.batch != cmd.run_id
        or batch.case != batch.checks[0].case
        or cmd != Act(cmd.steps, batch.batch, True, snapshot_id=batch.snapshot_id)
        or len(cmd.steps) != len(batch.checks)
        or validate_act(cmd)
    ):
        raise ValueError
    for step, binding in zip(qualify(cmd).steps, batch.checks, strict=True):
        if step.op != "check" or fingerprint(step) != binding.digest:
            raise ValueError
        parse_selector(step.target or "", True)


def _case_result(batch: Batch, events: list[Event]) -> CheckResult:
    obs = events[-2] if isinstance(events[-1], Fault) else events[-1]
    if not isinstance(obs, Observation) or obs.began.binding != batch:
        raise ValueError
    error = obs.error
    if error in (None, "check_failed"):
        if (
            not obs.live_checked
            or not obs.has_counts()
            or not obs.screenshot
            or not DEFAULT_ENV.image_bytes(obs.screenshot)
        ):
            error = "missing evidence"
        elif obs.errors_observed or obs.activity():
            error = "passive activity"
    return CheckResult(
        batch.case,
        batch.attempt,
        batch.batch,
        obs.completed,
        obs.screenshot,
        obs.counts,
        error,
        obs.duration_ms,
        obs.errors_observed,
    )


async def _group(
    cmd: Act,
    act: Action,
    clock: Callable[[], int],
    checkpoint: Checkpoint,
    events: list[Event],
    append: Callable[[Event], None],
) -> Outcome:
    batch = events[-1]
    if not isinstance(batch, Batch) or len(events) < 2 or not isinstance(d := events[-2], Decision):
        raise ValueError
    _validate_checks(cmd, batch)
    run = cmd.run_id.split(".", 2)[-1]
    deadline = clock() + 30_000_000_000
    results = []
    error = None
    for index, (step, b) in enumerate(zip(cmd.steps, batch.checks, strict=True)):
        if index:
            if clock() >= deadline:
                error = "Check deadline reached."
                break
            d = msgspec.structs.replace(
                d, case=b.case, attempt=b.attempt, expected=b.expected, checkpoint=b.expected
            )
            batch = msgspec.structs.replace(
                batch, case=b.case, attempt=b.attempt, batch=DEFAULT_ENV.batch_id(run)
            )
            append(d)
            append(batch)
        single = msgspec.structs.replace(cmd, steps=[step], run_id=batch.batch)
        outcome = await _run(single, act, clock, checkpoint, events, append)
        if not (last := outcome.result):
            raise ValueError
        item = _case_result(batch, events)
        results.append(item)
        if item.error:
            error = error or last.error or item.error
            if item.error != "check_failed":
                break
    return _summary(results, batch, last, error)


def _summary(results: list[CheckResult], batch: Batch, last: StepResult | None, error: str | None) -> Outcome:
    if not last:
        raise ValueError
    remaining = tuple(b.case for b in batch.checks[len(results) :])
    return Outcome(
        result=StepResult(
            not error,
            sum(r.completed for r in results),
            last.current_url,
            matched_route=last.matched_route,
            auth_expired=last.auth_expired,
            error=error,
            checks=tuple(results),
            unattempted=remaining,
        )
    )
