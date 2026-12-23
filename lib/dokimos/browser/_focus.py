"""Follow the field of the last entry, whose change a page may save only once another step leaves it."""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Any

from playwright.async_api import ElementHandle, Error, Locator

from dokimos.browser._records import ELSEWHERE
from dokimos.browser._refs import FIELDS
from dokimos.browser._select import Refused
from dokimos.core.models import MacroStep

type Settle = Callable[[], Awaitable[None]]
_ENTRIES = "input,textarea,[contenteditable]," + ",".join(f"[role={role}]" for role in sorted(FIELDS))
_ENTERED = "(el, entries) => el.matches(entries) || !el.matches('button,a,summary,[role]')"
_FOCUSED = """el => {
    for (let at = el; at?.isConnected;) {
        const root = at.getRootNode(), now = root.activeElement;
        if (!now || !at.contains(now)) return false;
        at = root.host;
        if (!at) try { at = root.defaultView.frameElement; } catch { return true; }
        if (!at) return true;
    }
    return false;
}"""


def tabs(step: MacroStep) -> bool:
    return step.op == "press" and str(step.value).rpartition("+")[2] == "Tab"


class Focus:
    """Hold the entered element itself. The page, or somebody else, may focus any other one."""

    def __init__(self, settle: Settle) -> None:
        self.settle = settle
        self.recheck = False
        self._field: ElementHandle | None = None

    def forget(self) -> None:
        self._field = None

    async def _ask(self, handle: ElementHandle, script: str, given: Any = None) -> Any:
        async with asyncio.timeout(2):
            return await handle.evaluate(script, given)

    async def held(self) -> bool:
        """Say whether the entered field still has the focus. A new document ends the question."""
        if self._field:
            try:
                return bool(await self._ask(self._field, _FOCUSED))
            except (Error, TimeoutError):
                self.forget()
        return False

    async def key(self, step: MacroStep) -> None:
        """Refuse a key that would no longer reach the entered field."""
        if self._field and not await self.held():
            raise Refused(ELSEWHERE)
        if tabs(step):
            self.forget()

    async def act(
        self, target: Locator, step: MacroStep, send: Callable[[Locator | ElementHandle], Awaitable[None]]
    ) -> None:
        """Check the move locally and send to that same element before a picker can reopen.

        A click must stay one gesture, so it can still reach a record that moves as it leaves a field
        (test_a_click_that_leaves_a_field_can_reach_a_moved_record).
        """
        element = None if step.op == "click" else await target.element_handle()
        if element and self.recheck:
            if step.op == "press" and not await self._ask(element, _FOCUSED):
                if not tabs(step) or not await self._ask(element, "el => el.matches('select')"):
                    raise Refused(ELSEWHERE)
            await send(element)
        else:
            await send(target)
        if element or not await self.held():
            self.forget()
        if element and not tabs(step):
            await self._hold(element)

    async def _hold(self, element: ElementHandle) -> None:
        with suppress(Error, TimeoutError):
            if await self._ask(element, _ENTERED, _ENTRIES):
                self._field = element
