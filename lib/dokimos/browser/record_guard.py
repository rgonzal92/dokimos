"""Refuse a change that could reach another record after an entry moved the page's records.

This module and everything it imports stay free of Playwright (test_record_guard_loads_without_playwright).
"""

import asyncio
import re
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Any, NamedTuple, Protocol

import msgspec

from dokimos.browser._errors import PageError as PageError
from dokimos.browser._errors import Refused
from dokimos.browser._records import Label, Records, control
from dokimos.browser._refs import MOVED
from dokimos.browser._roles import named_role
from dokimos.core.models import REF_TOKEN, MacroStep, opt_str, split_ref

_ELSEWHERE = (
    "The field of the last entry no longer has the focus. Take a fresh Snapshot, then give this key a target."
)
_ALONE = (
    "The page may move the focus before this key. Give the key a target, or end the batch before the key "
    "with snapshot=true and use a Ref from that Snapshot."
)


class LiveElement(Protocol):
    """One element of the page itself. A read may raise `PageError` or `TimeoutError`."""

    async def has_focus(self) -> bool: ...

    async def is_connected(self) -> bool: ...

    async def is_select(self) -> bool: ...

    async def takes_entries(self) -> bool: ...

    async def wait_editable(self) -> None: ...


class PreparedStep(NamedTuple):
    """A step that found its target and only needs `send`. `element` is what a fill or key will reach."""

    send: Callable[[], Awaitable[None]]
    element: LiveElement | None = None


class RecordPort(Protocol):
    """What the guard needs from a page.

    `refs_in` names the Refs of some steps, and `confirm` checks them on the tree that `read` returned.
    Preparing or sending raises `Refused` only when nothing was sent.
    Only a step prepared with `pin` must go to exactly the returned element.
    """

    async def settle(self) -> None: ...

    async def read(self) -> list[Any]: ...

    def refs_in(self, steps: list[MacroStep]) -> dict[str, bool]: ...

    async def confirm(self, refs: dict[str, bool]) -> None: ...

    async def find(self, step: MacroStep, limit: int) -> Label | None: ...

    async def pin(self, ref: str, value: str | None) -> LiveElement: ...

    async def prepare(self, step: MacroStep, *, pin: bool) -> PreparedStep: ...


class StepHooks(NamedTuple):
    """What a host does around each step. An error from either one ends the batch."""

    before: Callable[[MacroStep], Awaitable[None]]
    after: Callable[[MacroStep], Awaitable[None]]


class _Plan(NamedTuple):
    label: Label | None = None
    field: MacroStep | None = None
    ref: str = ""
    element: LiveElement | None = None


class _Progress(NamedTuple):
    """How far a plan got: the field that keeps the focus and the control of the last change."""

    entered: bool
    held: _Plan = _Plan()
    before: Label | None = None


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


def _alone(step: MacroStep) -> bool:
    return step.op == "press" and not step.target


def _tabs(step: MacroStep) -> bool:
    return step.op == "press" and str(step.value).rpartition("+")[2] == "Tab"


def _raw(step: MacroStep) -> str:
    return split_ref(step.target or "")[1] if REF_TOKEN.fullmatch(step.target or "") else ""


def _focus(step: MacroStep, now: _Plan, held: _Plan) -> _Plan:
    """Say which field keeps the focus. A click, a choice, a visit or a script can move it anywhere."""
    if step.op in ("hover", "wait", "check") or _alone(step) and not _tabs(step):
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


def _opened(before: Label | None, now: Label | None, records: Records) -> bool:
    return bool(
        before and now and (before.role, now.role) == ("combobox", "option") and now not in records.refs
    )


def advance_plan(
    step: MacroStep, found: Label | None, at: _Progress, records: Records, *, locked: bool
) -> tuple[_Plan, _Progress]:
    """Plan one step from the control its target matches. `locked` means an earlier batch entered a value."""
    now, before = _Plan(), at.before
    if _leaves(step, at.held, records):
        now, before = _Plan(field=at.held.field), None
    elif _changes(step):
        if _alone(step):
            now = at.held
            _require_focus(step, at.held, at.entered and not locked)
        else:
            now = _Plan(found, step, records.refs.get(found, ""))
        if at.entered and not _opened(before, now.label, records):
            records.require(now.label, repeated=bool(step.target and now.ref == at.held.ref))
        before = now.label
    return now, _Progress(at.entered or _enters(step), _focus(step, now, at.held), before)


def verify_confirmed(found: Label | None, now: _Plan, records: Records) -> bool:
    """Accept only the control that was planned, and say whether another element now carries its name."""
    records.require(found)
    if found != now.label:
        raise ValueError(MOVED)
    return bool(now.ref) and records.refs.get(found) != now.ref


def require_target_focus(step: MacroStep, *, focused: bool, select: bool) -> None:
    """Refuse a key whose target lost the focus. Tab may still leave a choice, which never held it."""
    if not focused and not (_tabs(step) and select):
        raise Refused(_ELSEWHERE)


class RecordGuard:
    """Remember an entry until a fresh Snapshot, and check each later change against it.

    Hold the entered element itself. The page, or somebody else, may focus any other one.
    """

    def __init__(self, port: RecordPort, wait_seconds: float = 4.0) -> None:
        self._port, self._wait_seconds = port, wait_seconds
        self._entered = False
        self._records, self._plans = Records(), deque[_Plan]()
        self._field: LiveElement | None = None

    def sync(self, tree: list[Any], fresh: bool) -> None:
        """Take in a page that was just read. A fresh Snapshot also forgets the last entry."""
        if fresh:
            self._entered = False
            self._records, self._plans = Records(), deque()
        self._records.note(tree)

    async def _read(self) -> None:
        self.sync(await self._port.read(), False)

    async def _validate(self, steps: list[MacroStep]) -> None:
        if refs := self._port.refs_in(steps):
            await self._read()
            await self._port.confirm(refs)

    def forget_focus(self) -> None:
        self._field = None

    async def plan(self, steps: list[MacroStep], limit: int = 100) -> None:
        """Refuse a batch before its entry when a later change could reach another record.

        Every control that a step after an entry uses must be on the page now, so a visit ends the plan.
        A list option may appear once its list is clicked open. When a visit comes before the entry,
        `run` plans the rest on the page it reached.
        """
        self._plans.clear()
        if not self._entered and not any(map(_enters, steps)):
            return
        await self._read()
        records, visited = self._records, False
        at, plans = _Progress(self._entered), list[_Plan]()
        for step in steps:
            visited = visited or step.op in ("goto", "back", "reload")
            if visited and not at.entered:
                break
            found = None
            if not visited and _changes(step) and not _alone(step) and not _leaves(step, at.held, records):
                found = await self._planned(step, limit)
            now, at = advance_plan(step, found, at, records, locked=self._entered)
            plans.append(now)
            limit = min(limit, 1000)
        self._plans = deque(await self._pins(plans))

    async def run(
        self, steps: list[MacroStep], *, planned: bool = False, hooks: StepHooks | None = None
    ) -> None:
        """Run a batch, and raise the first error. Pass `planned` when `plan` already accepted these steps.

        Later steps recheck their Refs before the host's own checks, in case an earlier step changed them.
        """
        if not planned:
            await self.plan(steps)
        for position, step in enumerate(steps):
            if position and not (self._entered and _changes(step)):
                await self._validate([step])
            if hooks:
                await hooks.before(step)
            ran = await self._step(steps[position:], first=not position)
            if hooks:
                await hooks.after(ran)

    async def _step(self, steps: list[MacroStep], *, first: bool) -> MacroStep:
        """Check and send the first of the remaining steps, and return it as it ran.

        A first step refused before dispatch changed nothing, so it leaves the record as it was.
        """
        before = self._entered
        try:
            step, pin = await self._admit(steps, first)
            if _alone(step):
                await self._press_key(step)
            else:
                await self._dispatch(step, pin)
        except Refused:
            if first:
                self._entered = before
            raise
        return step

    async def _admit(self, steps: list[MacroStep], first: bool) -> tuple[MacroStep, bool]:
        """Check the first step just before it runs. Say whether it must reach the checked element.

        After an entry the page settles first, even in a burst, since it may move records a moment later
        (test_a_stale_field_is_refused_before_focus_can_lock_its_record).
        """
        step, pin = steps[0], False
        guarded = self._entered and _changes(step)
        if not first and not self._entered and _enters(step):
            await self.plan(steps, round(self._wait_seconds * 1000))
        now = self._plans.popleft() if self._plans else _Plan()
        if guarded:
            await self._port.settle()
            if now.field and not now.label:
                if not await self._held():
                    raise ValueError(_ELSEWHERE)
                return msgspec.structs.replace(step, target=None), False
            await self._confirm(step, now)
            pin = step.op in ("fill", "press") and bool(step.target)
        self._entered = self._entered or _enters(step)
        return step, pin

    async def _dispatch(self, step: MacroStep, pin: bool) -> None:
        """Check the move locally and send to that same element before a picker can reopen.

        A click must stay one gesture, so it can still reach a record that moves as it leaves a field
        (test_a_click_that_leaves_a_field_can_reach_a_moved_record).
        """
        prepared = await self._port.prepare(step, pin=pin)
        element = prepared.element if step.op in ("fill", "press") else None
        if element and pin and step.op == "press":
            focused = await element.has_focus()
            select = not focused and _tabs(step) and await element.is_select()
            require_target_focus(step, focused=focused, select=select)
        await prepared.send()
        if step.op not in ("click", "fill", "press"):
            return
        if element or not await self._held():
            self.forget_focus()
        if element and not _tabs(step):
            with suppress(PageError, TimeoutError):
                if await element.takes_entries():
                    self._field = element

    async def _press_key(self, step: MacroStep) -> None:
        """Refuse a key that would no longer reach the entered field."""
        if self._field and not await self._held():
            raise Refused(_ELSEWHERE)
        if _tabs(step):
            self.forget_focus()
        await (await self._port.prepare(step, pin=False)).send()

    async def _held(self) -> bool:
        """Say whether the entered field still has the focus. A new document ends the question."""
        try:
            return bool(self._field and await self._field.has_focus())
        except (PageError, TimeoutError):
            self.forget_focus()
            return False

    async def _label(self, step: MacroStep, limit: int) -> Label | None:
        """Find what a target matches now."""
        if opt_str(step.scope):
            await self._read()
        found = await self._port.find(step, limit)
        return self._records.controls.get(raw) if (raw := _raw(step)) else found

    async def _planned(self, step: MacroStep, limit: int) -> Label | None:
        named = named_role(step.target or "")
        wanted = control(*named) if named else None
        known = named and (not wanted or wanted in self._records.refs)
        if step.op == "eval" or known or self._entered and not _raw(step):
            return wanted
        with suppress(PageError, TimeoutError, ValueError):
            async with asyncio.timeout(limit / 1000 + 0.5):
                wanted = await self._label(step, limit)
                if named:
                    await self._read()
        return wanted

    async def _pins(self, plans: list[_Plan]) -> list[_Plan]:
        if any(now.field and not _raw(now.field) for now in plans):
            await self._read()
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
        except (PageError, TimeoutError) as exc:
            if following:
                raise ValueError(MOVED) from exc
            return now

    async def _confirm(self, step: MacroStep, now: _Plan) -> None:
        """Accept only the control that was planned, and for a key alone only while it has the focus."""
        field, records = now.field or step, self._records
        if step.op == "fill" and now.element:
            async with asyncio.timeout(self._wait_seconds):
                await now.element.wait_editable()
        await self._validate([field])
        found = await self._label(field, round(self._wait_seconds * 1000))
        if not _raw(field):
            await self._read()
        if verify_confirmed(found, now, records) and await self._swapped(now):
            raise ValueError(MOVED)
        if _alone(step) and not await self._held():
            raise ValueError(_ELSEWHERE)

    async def _swapped(self, now: _Plan) -> bool:
        """A page may rebuild its Submit button while somebody types, which leaves no planned element."""
        try:
            return not now.element or await now.element.is_connected()
        except PageError:
            return True
