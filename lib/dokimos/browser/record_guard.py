"""Refuse a change that could reach another record after an entry moved the page's records."""

import asyncio
import re
import sqlite3
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from functools import partial
from typing import Any, NamedTuple, Protocol

import msgspec
from playwright.async_api import ElementHandle, Error, Locator

from dokimos.browser._act import named_role
from dokimos.browser._prerequisites import Refused, select
from dokimos.browser._records import Label, Records, control, labels
from dokimos.browser._refs import FIELDS, MOVED
from dokimos.browser.field_state import FieldTracker
from dokimos.browser.locators import resolve
from dokimos.browser.snapshot import Snapshot
from dokimos.core.models import REF_TOKEN, MacroStep, opt_str, split_ref

_ELSEWHERE = (
    "The field of the last entry no longer has the focus. Take a fresh Snapshot, then give this key a target."
)
_ALONE = (
    "The page may move the focus before this key. Give the key a target, or end the batch before the key "
    "with snapshot=true and use a Ref from that Snapshot."
)
type _Call = Callable[[], Awaitable[None]]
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


class _Plan(NamedTuple):
    label: Label | None = None
    field: MacroStep | None = None
    ref: str = ""
    element: ElementHandle | None = None


def _scripted(step: MacroStep) -> bool:
    """A script given one element can change it. One without a parameter never receives the element."""
    script = opt_str(step.value) or step.target or ""
    given = "e" in split_ref(opt_str(step.scope) or "")[1] and not re.match(
        r"(async\s*)?\(\s*\)", script.strip()
    )
    return step.op == "eval" and given


def _changes(step: MacroStep) -> bool:
    return step.op in ("click", "press", "hover", "fill", "select") or _scripted(step)


def _enters(step: MacroStep) -> bool:
    key = step.op == "press" and step.value != "Escape"
    return key or step.op in ("fill", "select") or _scripted(step)


def _tabs(step: MacroStep) -> bool:
    return step.op == "press" and str(step.value).rpartition("+")[2] == "Tab"


def _raw(step: MacroStep) -> str:
    return split_ref(step.target or "")[1] if REF_TOKEN.fullmatch(step.target or "") else ""


def _focus(step: MacroStep, now: _Plan, held: _Plan) -> _Plan:
    """Say which field keeps the focus. A click, a choice, a visit or a script can move it anywhere."""
    if step.op in ("hover", "wait", "check") or step.op == "press" and not step.target and not _tabs(step):
        return held
    if step.op == "press" and held.field and now.label and now.label != held.label:
        raise ValueError("A key would move to a different control. Take a fresh Snapshot first.")
    return now if step.op == "fill" or step.op == "press" and not _tabs(step) else _Plan()


def _require_focus(step: MacroStep, held: _Plan, entered: bool) -> None:
    """Refuse a key alone when its batch shows that no entered field keeps the focus.

    A field that takes one character, as in a code, often passes the focus on by itself.
    """
    one = held.field and held.field.op == "fill" and len(str(held.field.value)) == 1
    if entered and not held.field or one and len(str(step.value)) == 1:
        raise ValueError(_ALONE)


def _leaves(step: MacroStep, held: _Plan, records: Records) -> bool:
    """A custom widget may have no named field. Keep its Tab on the exact focused element."""
    field = held.field
    if not _tabs(step) or not field or not field.target or held.label and field.op == "fill":
        return False
    if held.label:
        records.require(held.label)
    return step.target is None or (step.target, step.scope) == (field.target, field.scope)


async def _swapped(now: _Plan) -> bool:
    """A page may rebuild its Submit button while somebody types, which leaves no planned element."""
    try:
        return not now.element or bool(await _ask(now.element, "el => el.isConnected"))
    except Error:
        return True


def _opened(before: Label | None, now: Label | None, records: Records) -> bool:
    return bool(
        before and now and (before.role, now.role) == ("combobox", "option") and now not in records.refs
    )


async def _ask(handle: ElementHandle, script: str, given: Any = None) -> Any:
    async with asyncio.timeout(2):
        return await handle.evaluate(script, given)


class RecordPort(Protocol):
    """What the guard needs from a page.

    Every read reaches `RecordGuard.sync`. `send` raises `Refused` only when nothing was sent.
    """

    def settle(self) -> Awaitable[None]: ...

    async def read(self) -> None: ...

    async def validate(self, steps: list[MacroStep]) -> None: ...

    async def find(self, step: MacroStep, page_id: int, limit: int) -> Label | None: ...

    async def pin(self, ref: str, value: str | None) -> ElementHandle: ...

    async def send(self, step: MacroStep, element: Locator | ElementHandle | None) -> None: ...


class PlaywrightRecordPort:
    def __init__(
        self,
        view: Snapshot,
        conn: sqlite3.Connection,
        fields: FieldTracker,
        settle: _Call,
        wait_seconds: float,
    ) -> None:
        self._view, self._conn, self._fields = view, conn, fields
        self._wait_seconds = wait_seconds
        self.settle, self.read, self.validate = settle, view.read, view.validate

    async def find(self, step: MacroStep, page_id: int, limit: int) -> Label | None:
        """Name what a selector or intent matches now. A Ref is only resolved, since the tree names it.

        Reading one element ends every Ref until the page is read again.
        """
        element, *_ = await resolve(self._view, self._conn, step, page_id, planning=True)
        if _raw(step):
            return None
        if named := named_role(step.target or ""):
            await element.wait_for(state="attached", timeout=limit)
            return control(*named)
        tree = await element.locator(_OWNER).aria_snapshot_json(mode="ai", timeout=limit)
        return labels(tree[0])[0] if tree and isinstance(tree[0], dict) else None

    async def pin(self, ref: str, value: str | None) -> ElementHandle:
        """Hold one element. Given the value a later fill enters, refuse a field that would check it."""
        element = await self._view.page.get_by_ref(ref).element_handle(timeout=1000)
        if value is not None:
            await self._fields.check_input(element, value)
        return element

    async def send(self, step: MacroStep, element: Locator | ElementHandle | None) -> None:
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


class RecordGuard:
    """Remember an entry until a fresh Snapshot, and check each later change against it.

    Hold the entered element itself. The page, or somebody else, may focus any other one.
    """

    def __init__(self, port: RecordPort, wait_seconds: float = 4.0) -> None:
        self._port, self._wait_seconds = port, wait_seconds
        self._entered = self._recheck = False
        self._records, self._plans = Records(), deque[_Plan]()
        self._field: ElementHandle | None = None

    @classmethod
    def for_page(
        cls,
        view: Snapshot,
        conn: sqlite3.Connection,
        fields: FieldTracker,
        settle: _Call,
        wait_seconds: float,
    ) -> "RecordGuard":
        return cls(PlaywrightRecordPort(view, conn, fields, settle, wait_seconds), wait_seconds)

    def sync(self, tree: list[Any], fresh: bool) -> None:
        """Take in a page that was just read. A fresh Snapshot also forgets the last entry."""
        if fresh:
            self._entered = False
            self._records, self._plans = Records(), deque()
        self._records.note(tree)

    def forget_focus(self) -> None:
        self._field = None

    def close(self) -> None:
        self.forget_focus()
        self._plans.clear()

    async def plan(self, steps: list[MacroStep], page_id: int, limit: int = 100) -> None:
        """Refuse a batch before its entry when a later change could reach another record.

        Every control that a step after an entry uses must be on the page now, so a visit ends the plan.
        A list option may appear once its list is clicked open. When a visit comes before the entry,
        `step` plans the rest on the page it reached.
        """
        self._plans.clear()
        if not self._entered and not any(map(_enters, steps)):
            return
        await self._port.read()
        records, entered, visited = self._records, self._entered, False
        held, before, plans = _Plan(), None, list[_Plan]()
        for step in steps:
            visited = visited or step.op in ("goto", "back", "reload")
            if visited and not entered:
                break
            now = _Plan()
            if _leaves(step, held, records):
                now, before = _Plan(field=held.field), None
            elif _changes(step):
                if step.op == "press" and not step.target:
                    now = held
                    _require_focus(step, held, entered and not self._entered)
                elif not visited:
                    found = await self._planned(step, page_id, limit)
                    now = _Plan(found, step, records.refs.get(found, ""))
                if entered and not _opened(before, now.label, records):
                    records.require(now.label, repeated=bool(step.target and now.ref == held.ref))
                before = now.label
            held = _focus(step, now, held)
            entered = entered or _enters(step)
            plans.append(now)
            limit = min(limit, 1000)
        self._plans = deque(await self._pins(plans))

    async def recheck(self, step: MacroStep) -> None:
        """Refuse a Ref that an earlier step changed. After an entry, `step` checks a change itself."""
        if not (self._entered and _changes(step)):
            await self._port.validate([step])

    @asynccontextmanager
    async def step(self, steps: list[MacroStep], page_id: int, *, first: bool) -> AsyncIterator[MacroStep]:
        """Check the first of the remaining steps, yield it as it may run, and hold it while it runs.

        A first step refused before dispatch changed nothing, so it leaves the record as it was.
        """
        before = self._entered
        try:
            yield await self._admit(steps, page_id, first)
        except Refused:
            if first:
                self._entered = before
            raise

    async def _admit(self, steps: list[MacroStep], page_id: int, first: bool) -> MacroStep:
        """Check the first step just before it runs, and return it.

        After an entry the page settles first, even in a burst, since it may move records a moment later
        (test_a_stale_field_is_refused_before_focus_can_lock_its_record).
        """
        step, self._recheck = steps[0], False
        guarded = self._entered and _changes(step)
        if not first and not self._entered and _enters(step):
            await self.plan(steps, page_id, round(self._wait_seconds * 1000))
        now = self._plans.popleft() if self._plans else _Plan()
        if guarded:
            await self._port.settle()
            if now.field and not now.label:
                if not await self._held():
                    raise ValueError(_ELSEWHERE)
                return msgspec.structs.replace(step, target=None)
            await self._confirm(step, page_id, now)
            self._recheck = step.op in ("fill", "press") and bool(step.target)
        self._entered = self._entered or _enters(step)
        return step

    async def dispatch(self, target: Locator, step: MacroStep, path: str | None = None) -> None:
        """Check the move locally and send to that same element before a picker can reopen.

        A click must stay one gesture, so it can still reach a record that moves as it leaves a field
        (test_a_click_that_leaves_a_field_can_reach_a_moved_record).
        """
        pinned = await _navigation(target, step, path) if path is not None else None
        if step.op in ("hover", "select"):
            await self._port.send(step, pinned or target)
            return
        element = None if step.op == "click" else pinned or await target.element_handle()
        if element and self._recheck and step.op == "press" and not await _ask(element, _FOCUSED):
            if not _tabs(step) or not await _ask(element, "el => el.matches('select')"):
                raise Refused(_ELSEWHERE)
        await self._port.send(step, element if element and self._recheck else pinned or target)
        if element or not await self._held():
            self.forget_focus()
        if element and not _tabs(step):
            with suppress(Error, TimeoutError):
                if await _ask(element, _ENTERED, _ENTRIES):
                    self._field = element

    async def press_key(self, step: MacroStep) -> None:
        """Refuse a key that would no longer reach the entered field."""
        if self._field and not await self._held():
            raise Refused(_ELSEWHERE)
        if _tabs(step):
            self.forget_focus()
        await self._port.send(step, None)

    async def _held(self) -> bool:
        """Say whether the entered field still has the focus. A new document ends the question."""
        try:
            return bool(self._field and await _ask(self._field, _FOCUSED))
        except (Error, TimeoutError):
            self.forget_focus()
            return False

    async def _label(self, step: MacroStep, page_id: int, limit: int) -> Label | None:
        """Find what a target matches now."""
        if opt_str(step.scope):
            await self._port.read()
        found = await self._port.find(step, page_id, limit)
        return self._records.controls.get(raw) if (raw := _raw(step)) else found

    async def _planned(self, step: MacroStep, page_id: int, limit: int) -> Label | None:
        named = named_role(step.target or "")
        wanted = control(*named) if named else None
        known = named and (not wanted or wanted in self._records.refs)
        if step.op == "eval" or known or self._entered and not _raw(step):
            return wanted
        with suppress(Error, TimeoutError, ValueError):
            async with asyncio.timeout(limit / 1000 + 0.5):
                wanted = await self._label(step, page_id, limit)
                if named:
                    await self._port.read()
        return wanted

    async def _pins(self, plans: list[_Plan]) -> list[_Plan]:
        if any(now.field and not _raw(now.field) for now in plans):
            await self._port.read()
        entered = self._entered
        for index, now in enumerate(plans):
            if not now.field:
                continue
            following = entered and now.field.op == "fill"
            if now.ref and (following or not _raw(now.field)):
                plans[index] = await self._pin(now, following)
            entered = entered or _enters(now.field)
        return plans

    async def _pin(self, now: _Plan, following: bool) -> _Plan:
        """Hold the planned element through any wait for it to become editable."""
        value = (opt_str(now.field.value) or "") if following and now.field else None
        try:
            return now._replace(element=await self._port.pin(now.ref, value))
        except (Error, TimeoutError) as exc:
            if following:
                raise ValueError(MOVED) from exc
            return now

    async def _confirm(self, step: MacroStep, page_id: int, now: _Plan) -> None:
        """Accept only the control that was planned, and for a key alone only while it has the focus."""
        field, records = now.field or step, self._records
        if step.op == "fill" and now.element:
            async with asyncio.timeout(self._wait_seconds):
                await now.element.wait_for_element_state("visible")
                await now.element.wait_for_element_state("editable")
        await self._port.validate([field])
        found = await self._label(field, page_id, round(self._wait_seconds * 1000))
        if not _raw(field):
            await self._port.read()
        records.require(found)
        if found != now.label or now.ref and records.refs.get(found) != now.ref and await _swapped(now):
            raise ValueError(MOVED)
        if not step.target and step.op == "press" and not await self._held():
            raise ValueError(_ELSEWHERE)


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
