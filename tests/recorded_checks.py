"""Record finished browser checks through `execute_batch`, without a browser."""

import asyncio
from base64 import b64decode
from itertools import count

import msgspec

from dokimos.core.accessibility import ScanResult
from dokimos.core.api import ApiResult
from dokimos.core.models import Act, MacroStep, StepResult
from dokimos.core.report import (
    AttemptFailure,
    AttemptOutcome,
    AttemptRequest,
    Observation,
    ReportEnv,
    ScreenshotCapture,
    execute_batch,
    load_batch,
)

# One black and one white pixel captured with Chromium.
PNG = b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGJiYG"
    "AAAAAA///5C/FYAAAABklEQVQDAAAMAAMmccOwAAAAAElFTkSuQmCC"
)
OTHER_PNG = b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGL5//8/"
    "AAAA//+rxzhLAAAABklEQVQDAAYOAwJctCtXAAAAAElFTkSuQmCC"
)
COUNTS = dict(console=0, page=0, http=0, graphql_checked=0, graphql_errors=0, graphql_incomplete=0)


def clock(at: int, first: int = 1) -> ReportEnv:
    """Hold the time at `at` milliseconds and number the batches from `first`."""
    numbers = count(first)
    return ReportEnv(
        now_ns=lambda: at * 1_000_000, build=lambda: "tool", token=lambda: f"{next(numbers):012d}"
    )


def run_check(
    batch: str,
    case: str,
    route: str,
    env: ReportEnv,
    *,
    error: str | None = None,
    late: bool = False,
    api: ApiResult | None = None,
    scan: ScanResult | None = None,
) -> Observation:
    """Check `css:#tax` or click for API evidence. A late first sample reaches the deadline."""
    elapsed = 0

    async def attempt(request: AttemptRequest) -> AttemptOutcome:
        nonlocal elapsed
        assert request.batch
        elapsed += 30_000_000_000 * late
        result = StepResult(
            not error,
            int(error != "check_failed"),
            "https://app.example.test" + route,
            matched_route=route,
            evidence=COUNTS,
            error=error,
            check_failed=error == "check_failed" or msgspec.UNSET,
        )
        failure = AttemptFailure(error) if error and error != "check_failed" else None
        return AttemptOutcome(result, failure, ScreenshotCapture(PNG), api=api, scan=scan)

    step = MacroStep("click", "s1:e1") if api else MacroStep("check", "css:#tax", "visible")
    act = Act([step], batch)
    timed = msgspec.structs.replace(env, monotonic_ns=lambda: elapsed)
    asyncio.run(execute_batch(act, attempt, validate=lambda _: None, env=timed))
    return load_batch(batch, env=env).observations(case)[-1]
