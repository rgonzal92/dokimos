"""Validate browser action batches and save their masked screenshots."""

import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import monotonic_ns

import msgspec

from dokimos.core.build import running_build
from dokimos.core.models import Act, MacroStep, Outcome, StepResult, opt_str
from dokimos.core.report import BATCH_PREFIX, READ_ONLY, journal
from dokimos.core.run_events import Batch, Began, Observation
from dokimos.store import db

_SAFE_CSS = re.compile(
    r"""(?:[.\w#* ,+~-]|>(?!>)|\[(?:data-[\w-]+|id|name|class|type|role|aria-label)(?:=[\w."'-]+)?\])+"""
)


def unsafe_check_css(target: str) -> bool:
    return target.startswith("css:") and not _SAFE_CSS.fullmatch(target[4:])


def named_role(target: str) -> tuple[str, str] | None:
    prefix, _, value = target.partition(":")
    role, _, name = value.partition(":")
    return (role, name) if prefix == "role" and role.isalpha() and name.strip() else None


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
        target_only = first.target and cmd.steps == [MacroStep("field_state", first.target)]
        if not target_only or cmd.screenshot or cmd.snapshot:
            return "Use field_state alone with only a target ref and no screenshot or snapshot."
        return None
    return _validate_steps(cmd.steps)


def _validate_steps(steps: list[MacroStep]) -> str | None:
    for step in steps:
        target = step.target or ""
        blank, scope, val = not target.strip(), opt_str(step.scope), opt_str(step.value)
        if step.op == "goto" and (blank or scope is not None or val is not None):
            return "Put goto URL in target. Omit scope and value."
        if step.op in ("back", "reload") and step != MacroStep(step.op):
            return "Use back or reload without target, value, scope or save_as."
        if step.op == "check" and target.startswith("role:") and not named_role(target):
            return "Use a role with its accessible name, e.g. role:button:Details, or a fresh Snapshot Ref."
        if step.op == "check" and unsafe_check_css(target):
            return "Use a fresh Snapshot Ref or a simple CSS selector for a UI check."
        if blank and step.op == "wait":
            return "Give wait a visible target like text:Details."
        if blank and step.op == "press" and scope is not None:
            return "Scoped press needs a target and a key in value."
    return None


async def record_batch(
    cmd: Act,
    act: Callable[[Act, Batch | None], Awaitable[tuple[StepResult, str | None]]],
    clock: Callable[[], int] = monotonic_ns,
) -> Outcome:
    if not cmd.run_id.startswith(BATCH_PREFIX):
        result, _ = await act(cmd, None)
        return Outcome(result=result)
    run = cmd.run_id.split(".", 2)[-1]
    try:
        with journal(run) as (events, append):
            batch = events[-1]
            if not isinstance(batch, Batch) or batch.batch != cmd.run_id or batch.build != running_build():
                raise ValueError
            began = Began(batch, db.now_ms(), [step.op for step in cmd.steps])
            append(began)
            started = clock()
            single = batch if began.ops == ["check"] else None
            result, recovery = await act(msgspec.structs.replace(cmd, run_id=run), single)
            error = None if result.ok else "execution"
            if result.auth_expired:
                error = "auth"
            elif result.check_failed is True:
                error = "check_failed"
            elif recovery and set(began.ops) <= READ_ONLY:
                error = recovery
            append(
                Observation(
                    began,
                    (clock() - started) // 1_000_000,
                    result.steps_completed,
                    result.matched_route,
                    result.evidence,
                    result.screenshot_path,
                    error,
                    result.errors_observed,
                )
            )
            return Outcome(result=result)
    except (ValueError, OSError) as exc:
        raise ValueError("Invalid batch or unavailable evidence. Stop. Never replay.") from exc
