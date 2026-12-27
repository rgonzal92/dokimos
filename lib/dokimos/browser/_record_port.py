"""Let the record guard read and change one Playwright page."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from functools import partial
from typing import Any, NamedTuple

from playwright.async_api import ElementHandle, Error, Locator
from playwright.async_api import TimeoutError as BrowserTimeout

from dokimos.browser._errors import PageError, PageTimeout, Refused
from dokimos.browser._field_state import FieldTracker
from dokimos.browser._locators import LocatorResolver
from dokimos.browser._prerequisites import select
from dokimos.browser._records import Label, control, labels
from dokimos.browser._refs import FIELDS
from dokimos.browser._roles import named_role
from dokimos.browser._snapshot import Snapshot
from dokimos.browser.record_guard import PreparedStep
from dokimos.core.models import REF_TOKEN, MacroStep, opt_str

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
_OWNER = (
    "xpath=ancestor-or-self::*[self::button or self::a or self::input or self::select"
    " or self::textarea or @role][1]"
)


@asynccontextmanager
async def _neutral() -> AsyncIterator[None]:
    """Keep Playwright's errors on this side of the guard, with their text."""
    try:
        yield
    except BrowserTimeout as exc:
        raise PageTimeout(str(exc)) from exc
    except Error as exc:
        raise PageError(str(exc)) from exc


async def _ask(handle: ElementHandle, script: str, given: Any = None) -> bool:
    async with asyncio.timeout(2):
        return bool(await handle.evaluate(script, given))


class _Element:
    def __init__(self, handle: ElementHandle) -> None:
        self._handle = handle

    @_neutral()
    async def has_focus(self) -> bool:
        return await _ask(self._handle, _FOCUSED)

    @_neutral()
    async def is_connected(self) -> bool:
        return await _ask(self._handle, "el => el.isConnected")

    @_neutral()
    async def is_select(self) -> bool:
        return await _ask(self._handle, "el => el.matches('select')")

    @_neutral()
    async def takes_entries(self) -> bool:
        return await _ask(self._handle, _ENTERED, _ENTRIES)

    @_neutral()
    async def wait_editable(self) -> None:
        await self._handle.wait_for_element_state("visible")
        await self._handle.wait_for_element_state("editable")


class Host(NamedTuple):
    """What the host does for one batch. `locate` finds what a change acts on, `perform` runs other steps.

    `path` is the page of a reviewed navigation, whose control is then checked and held.
    """

    locate: Callable[[MacroStep], Awaitable[Locator]]
    perform: Callable[[MacroStep], Awaitable[None]]
    path: str | None = None


class PlaywrightRecordPort:
    """Reach the page for the guard. The browser sets `host` before a run."""

    host: Host

    def __init__(
        self,
        view: Snapshot,
        fields: FieldTracker,
        locators: LocatorResolver,
        settle: Callable[[], Awaitable[None]],
        wait_seconds: float,
    ) -> None:
        self._view, self._fields, self._locators = view, fields, locators
        self._settle, self._wait_seconds = settle, wait_seconds

    @_neutral()
    async def settle(self) -> None:
        await self._settle()

    @_neutral()
    async def read(self) -> list[Any]:
        return await self._view.read()

    def refs_in(self, steps: list[MacroStep]) -> dict[str, bool]:
        return self._view.refs_in(steps)

    @_neutral()
    async def confirm(self, refs: dict[str, bool]) -> None:
        await self._view.confirm(refs)

    @_neutral()
    async def find(self, step: MacroStep, limit: int) -> Label | None:
        """Name what a selector or intent matches now. A Ref is only resolved, since the tree names it.

        Reading one element ends every Ref until the page is read again.
        """
        element, *_ = await self._locators.resolve(step, planning=True)
        if REF_TOKEN.fullmatch(step.target or ""):
            return None
        if named := named_role(step.target or ""):
            await element.wait_for(state="attached", timeout=limit)
            return control(*named)
        tree = await element.locator(_OWNER).aria_snapshot_json(mode="ai", timeout=limit)
        return labels(tree[0])[0] if tree and isinstance(tree[0], dict) else None

    @_neutral()
    async def pin(self, ref: str, value: str | None) -> _Element:
        """Hold one element. Given the value a later fill enters, refuse a field that would check it."""
        element = await self._view.page.get_by_ref(ref).element_handle(timeout=1000)
        if value is not None:
            await self._fields.check_input(element, value)
        return _Element(element)

    @_neutral()
    async def prepare(self, step: MacroStep, *, pin: bool) -> PreparedStep:
        if step.op == "press" and not step.target:
            return PreparedStep(partial(self._send, step, None))
        if step.op not in ("click", "hover", "press", "fill", "select"):
            return PreparedStep(partial(self._perform, step))
        target, path = await self.host.locate(step), self.host.path
        held = await _navigation(target, step, path) if path is not None else None
        element = held
        if not held and step.op in ("press", "fill"):
            element = await target.element_handle()
        send = partial(self._send, step, (element if pin else held) or target)
        return PreparedStep(send, _Element(element) if element else None)

    @_neutral()
    async def _perform(self, step: MacroStep) -> None:
        await self.host.perform(step)

    @_neutral()
    async def _send(self, step: MacroStep, element: Locator | ElementHandle | None) -> None:
        value = opt_str(step.value) or ""
        if element is None:
            await self._view.page.keyboard.press(value)
        elif step.op == "click":
            await element.click()
        elif step.op == "hover":
            await element.hover()
        elif step.op == "press":
            await element.press(value)
        else:
            choose = partial(select, wait_seconds=self._wait_seconds)
            write = partial(self._fields.fill if step.op == "fill" else choose, element, value)
            await self._view.enter(step.target or "", value, write)


async def _navigation(target: Locator, step: MacroStep, path: str) -> ElementHandle:
    element = await target.element_handle(timeout=1000)
    valid = await _ask(
        element,
        """(el, [path, op]) => {
        if (location.pathname !== path || el.form || el.closest("form,a,[contenteditable]") ||
            el.querySelector("button,a,input,select,textarea,[contenteditable]") ||
            [...el.attributes].some(a => a.name.startsWith("on"))) return false;
        const tab = el.matches('button[type=button][role=tab]');
        const search = el.matches('input[type=search]');
        if (op === "click") return tab || el.matches('button[type=button][aria-haspopup=dialog]');
        if (op === "press") return tab || search;
        if (op === "fill") return search;
        return op === "select" && el.matches("select") && !!el.closest("search,[role=search]");
    }""",
        [path, step.op],
    )
    if not valid:
        raise Refused("Navigation requires the reviewed tab, dialog opener or search filter.")
    return element
