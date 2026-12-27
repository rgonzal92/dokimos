"""Observe one action from an isolated world without changing its result (ADRs 0020 and 0021)."""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Any, Literal

import msgspec
from playwright.async_api import CDPSession, Error

from dokimos.browser._env import PageEnv
from dokimos.core.endpoints import page_route
from dokimos.core.report import AttemptOutcome, AttemptRequest

type Action = Callable[[AttemptRequest], Awaitable[AttemptOutcome]]
type Read[E] = Callable[[AttemptOutcome | None], Awaitable[E]]
type Lost[E] = Callable[[Literal["unavailable", "timeout"]], E]

_FAILED = (Error, OSError, KeyError, ValueError)


async def world(cdp: CDPSession, frame: str = "") -> tuple[str, int]:
    """Open an isolated world in a frame, by default the main one."""
    if not frame:
        frame = (await cdp.send("Page.getFrameTree"))["frameTree"]["frame"]["id"]
    made = await cdp.send("Page.createIsolatedWorld", {"frameId": frame})
    return frame, int(made["executionContextId"])


async def evaluate(cdp: CDPSession, context: int, expression: str, **options: object) -> dict[str, Any]:
    params = dict(contextId=context, expression=expression, **options)
    result: dict[str, Any] = (await cdp.send("Runtime.evaluate", params))["result"]
    return result


def _on_page(request: AttemptRequest, route: str | None) -> bool:
    return page_route(route or "") in map(page_route, request.pages)


def _require_snapshot(env: PageEnv, request: AttemptRequest) -> None:
    env.view.require_current(request.batch.snapshot_id if request.batch else "")


def admit(env: PageEnv, request: AttemptRequest, check: str, control: str) -> None:
    """Refuse a misplaced check before its action starts."""
    if not _on_page(request, env.locators.location()[1]):
        raise ValueError(f"{check} on a Page from this case.")
    _require_snapshot(env, request)
    if not env.view.main_ref(request.cmd.steps[0].target or ""):
        raise ValueError(f"{control} in the main frame.")


class Observer:
    """Hold what one action started from, so evidence of another page earns nothing."""

    def __init__(self, env: PageEnv, request: AttemptRequest) -> None:
        self._env, self._request, self._url = env, request, env.page.url

    @property
    def moved(self) -> bool:
        return self._env.page.url != self._url

    def stale(self, outcome: AttemptOutcome) -> bool:
        result = outcome.result
        return self.moved or not result.ok or not _on_page(self._request, result.matched_route)

    async def confirm(self) -> None:
        """Require the Snapshot, its controls and a healthy page after evidence was read."""
        await self._env.view.documents.check()
        await self._env.validate(self._request.cmd.steps)
        _require_snapshot(self._env, self._request)
        self._env.health.require()

    async def run[E](
        self,
        action: Action,
        prepare: Callable[[CDPSession], Awaitable[Read[E]]],
        lost: Lost[E],
        seconds: float,
    ) -> tuple[AttemptOutcome, E]:
        """Return a completed action even if reading is cancelled. The outcome then says so.

        `prepare` starts observing and returns what reads the evidence, or cleans up without an outcome.
        """
        cdp = read = completed = None
        evidence, cancelled = lost("unavailable"), False
        try:
            with suppress(*_FAILED):
                async with asyncio.timeout(2):
                    _require_snapshot(self._env, self._request)
                    cdp = await self._env.page.context.new_cdp_session(self._env.page)
                    read = await prepare(cdp)
            outcome = completed = await action(self._request)
        finally:
            if cdp:
                try:
                    evidence = await _finish(cdp, read(completed) if read else None, lost, seconds)
                except asyncio.CancelledError:
                    if not completed:
                        raise
                    cancelled = True
        return msgspec.structs.replace(outcome, cancelled=cancelled), evidence


async def _finish[E](cdp: CDPSession, reading: Awaitable[E] | None, lost: Lost[E], seconds: float) -> E:
    """Read within the time limit, then detach whatever happened."""
    try:
        if reading:
            async with asyncio.timeout(seconds):
                return await reading
    except TimeoutError:
        return lost("timeout")
    except _FAILED:
        pass
    finally:
        await cleanup(cdp.detach())
    return lost("unavailable")


async def cleanup(release: Awaitable[None]) -> None:
    """Bound cleanup separately because the observation itself may have timed out."""
    with suppress(Error, TimeoutError):
        async with asyncio.timeout(2):
            await release
