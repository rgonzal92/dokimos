"""Validate browser action batches and save their masked screenshots."""

import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import monotonic_ns

import msgspec

from dokimos.core.build import running_build
from dokimos.core.models import Act, MacroStep, Outcome, opt_str
from dokimos.core.report import journal
from dokimos.core.run_events import Batch, Began, Observation
from dokimos.store import db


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
    if not cmd.snapshot and (cmd.scope is not None or cmd.find is not None):
        return "Use snapshot=true for find or scope. For actions use steps[i].scope."
    if cmd.burst and any(
        step.op == "eval" or (step.op == "press" and not (step.target or "").strip()) for step in cmd.steps
    ):
        return "Burst requires scoped actions. Omit scripts and unscoped keys."
    if any(step.op == "scroll" for step in cmd.steps):
        step = cmd.steps[0]
        if (
            len(cmd.steps) != 1
            or not step.scope
            or step != MacroStep("scroll", scope=step.scope)
            or cmd.scope is not None
            or cmd.find is not None
        ):
            return "Use scroll alone with only steps[i].scope set to a frame or scrollable subtree ref."
        return None
    if any(step.op == "field_state" for step in cmd.steps):
        step = cmd.steps[0]
        if (
            len(cmd.steps) != 1
            or not step.target
            or cmd.screenshot
            or cmd.snapshot
            or step != MacroStep("field_state", step.target)
        ):
            return "Use field_state alone with only a target ref and no screenshot or snapshot."
        return None
    return _validate_steps(cmd.steps)


def _validate_steps(steps: list[MacroStep]) -> str | None:
    for step in steps:
        blank, scope, val = not (step.target or "").strip(), opt_str(step.scope), opt_str(step.value)
        if step.op == "goto" and (blank or scope is not None or val is not None):
            return "Put goto URL in target. Omit scope and value."
        if step.op in ("back", "reload") and step != MacroStep(step.op):
            return "Use back or reload without target, value, scope or save_as."
        if blank:
            if step.op == "wait":
                return "Give wait a visible target like text:Details."
            if step.op == "press" and scope is not None:
                return "Scoped press needs a target and a key in value."
    return None


async def record_batch(
    cmd: Act, run: str, act: Callable[[Act], Awaitable[Outcome]], clock: Callable[[], int] = monotonic_ns
) -> Outcome:
    try:
        with journal(run) as (events, append):
            batch = events[-1]
            if not isinstance(batch, Batch) or batch.batch != cmd.run_id or batch.build != running_build():
                raise ValueError
            began = Began(batch, db.now_ms(), [step.op for step in cmd.steps])
            append(began)
            started = clock()
            outcome = await act(msgspec.structs.replace(cmd, run_id=run))
            result = outcome.result
            if result is None:
                raise ValueError
            error = None
            if not result.ok:
                error = (
                    "check_failed"
                    if result.check_failed is True
                    else "auth"
                    if result.auth_expired
                    else "execution"
                )
            append(
                Observation(
                    began,
                    (clock() - started) // 1_000_000,
                    result.steps_completed,
                    result.matched_route,
                    result.evidence,
                    result.screenshot_path,
                    error,
                )
            )
            return outcome
    except (ValueError, OSError) as exc:
        raise ValueError("Invalid batch or unavailable evidence. Stop. Never replay.") from exc
