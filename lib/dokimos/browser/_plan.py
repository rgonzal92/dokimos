"""Refuse a change that could reach another record after an entry moved the page's records."""

import asyncio
import sqlite3
from contextlib import suppress

import msgspec
from playwright.async_api import Error

from dokimos.browser._act import named_role
from dokimos.browser._field_state import check_input
from dokimos.browser._focus import Focus, tabs
from dokimos.browser._records import (
    ALONE,
    ELSEWHERE,
    MOVED,
    Label,
    Plan,
    Records,
    changes,
    control,
    enters,
    labels,
)
from dokimos.browser.locators import resolve
from dokimos.browser.snapshot import Snapshot
from dokimos.core.models import REF_TOKEN, MacroStep, opt_str, split_ref

_OWNER = (
    "xpath=ancestor-or-self::*[self::button or self::a or self::input or self::select"
    " or self::textarea or @role][1]"
)


def _raw(step: MacroStep) -> str:
    return split_ref(step.target or "")[1] if REF_TOKEN.fullmatch(step.target or "") else ""


async def _label(
    view: Snapshot, conn: sqlite3.Connection, step: MacroStep, page_id: int, limit: int
) -> Label | None:
    """Find what a target matches now. Reading one element ends every Ref until the page is read again."""
    if opt_str(step.scope):
        await view.read()
    element, _, _, _, _ = await resolve(view, conn, step, page_id, planning=True)
    if raw := _raw(step):
        return view.records.controls.get(raw)
    if named := named_role(step.target or ""):
        await element.wait_for(state="attached", timeout=limit)
        return control(*named)
    tree = await element.locator(_OWNER).aria_snapshot_json(mode="ai", timeout=limit)
    return labels(tree[0])[0] if tree and isinstance(tree[0], dict) else None


async def _planned(
    view: Snapshot, conn: sqlite3.Connection, step: MacroStep, page_id: int, limit: int
) -> Label | None:
    named, records = named_role(step.target or ""), view.records
    wanted = control(*named) if named else None
    if step.op == "eval" or named and (not wanted or records.shows(wanted)):
        return wanted
    if records.entered and not _raw(step):
        return wanted
    with suppress(Error, TimeoutError, ValueError):
        async with asyncio.timeout(limit / 1000 + 0.5):
            wanted = await _label(view, conn, step, page_id, limit)
            if named:
                await view.read()
    return wanted


def _focus(step: MacroStep, now: Plan, held: Plan) -> Plan:
    """Say which field keeps the focus. A click, a choice, a visit or a script can move it anywhere."""
    if step.op in ("hover", "wait", "check") or step.op == "press" and not step.target and not tabs(step):
        return held
    if step.op == "press" and held.field and now.label and now.label != held.label:
        raise ValueError("A key would move to a different control. Take a fresh Snapshot first.")
    return now if step.op == "fill" or step.op == "press" and not tabs(step) else Plan()


def _require_focus(step: MacroStep, held: Plan, entered: bool) -> None:
    """Refuse a key alone when its batch shows that no entered field keeps the focus.

    A field that takes one character, as in a code, often passes the focus on by itself.
    """
    one = held.field and held.field.op == "fill" and len(str(held.field.value)) == 1
    if entered and not held.field or one and len(str(step.value)) == 1:
        raise ValueError(ALONE)


def _leaves(step: MacroStep, held: Plan, records: Records) -> bool:
    """A custom widget may have no named field. Keep its Tab on the exact focused element."""
    field = held.field
    if not tabs(step) or not field or not field.target or held.label and field.op == "fill":
        return False
    if held.label:
        records.require(held.label)
    return step.target is None or (step.target, step.scope) == (field.target, field.scope)


async def plan(
    view: Snapshot, conn: sqlite3.Connection, steps: list[MacroStep], page_id: int, limit: int = 100
) -> None:
    """Refuse a batch before its entry when a later change could reach another record.

    Every control that a step after an entry uses must be on the page now, so a visit ends the plan.
    A list option may appear once its list is clicked open. When a visit comes before the entry,
    `guard` plans the rest on the page it reached.
    """
    records = view.records
    records.expect([])
    if not records.entered and not any(map(enters, steps)):
        return
    await view.read()
    entered, visited, held, before, plans = records.entered, False, Plan(), None, list[Plan]()
    for step in steps:
        visited = visited or step.op in ("goto", "back", "reload")
        if visited and not entered:
            break
        now = Plan()
        if _leaves(step, held, records):
            now, before = Plan(field=held.field), None
        elif changes(step):
            if step.op == "press" and not step.target:
                now = held
                _require_focus(step, held, entered and not records.entered)
            elif not visited:
                found = await _planned(view, conn, step, page_id, limit)
                now = Plan(found, step, records.refs.get(found, ""))
            if entered and not _opened(before, now.label, records):
                records.require(now.label, repeated=bool(step.target and now.ref == held.ref))
            before = now.label
        held = _focus(step, now, held)
        entered = entered or enters(step)
        plans.append(now)
        limit = min(limit, 1000)
    records.expect(await _pins(view, plans))


async def _pins(view: Snapshot, plans: list[Plan]) -> list[Plan]:
    if any(now.field and not _raw(now.field) for now in plans):
        await view.read()
    entered = view.records.entered
    for index, now in enumerate(plans):
        if not now.field:
            continue
        following = entered and now.field.op == "fill"
        if now.ref and (following or not _raw(now.field)):
            plans[index] = await _pin(view, now, following)
        entered = entered or enters(now.field)
    return plans


async def _pin(view: Snapshot, now: Plan, following: bool) -> Plan:
    """Hold the planned element through any wait for it to become editable."""
    try:
        element = await view.page.get_by_ref(now.ref).element_handle(timeout=1000)
        if following and now.field:
            await check_input(element, opt_str(now.field.value) or "")
        return now._replace(element=element)
    except (Error, TimeoutError) as exc:
        if following:
            raise ValueError(MOVED) from exc
        return now


async def _swapped(now: Plan) -> bool:
    """A page may rebuild its Submit button while somebody types, which leaves no planned element."""
    try:
        async with asyncio.timeout(2):
            return not now.element or bool(await now.element.evaluate("el => el.isConnected"))
    except Error:
        return True


def _opened(before: Label | None, now: Label | None, records: Records) -> bool:
    return bool(
        before and now and (before.role, now.role) == ("combobox", "option") and not records.shows(now)
    )


async def guard(
    view: Snapshot,
    conn: sqlite3.Connection,
    steps: list[MacroStep],
    page_id: int,
    focus: Focus,
    first: bool,
) -> MacroStep:
    """Check the first of the remaining steps just before it runs, and return it.

    After an entry the page settles first, even in a burst, since it may move records a moment later
    (test_a_stale_field_is_refused_before_focus_can_lock_its_record).
    """
    step, records, focus.recheck = steps[0], view.records, False
    if not first and not records.entered and enters(step):
        await plan(view, conn, steps, page_id, 4000)
    now = records.next()
    if records.guards(step):
        await focus.settle()
        if now.field and not now.label:
            if not await focus.held():
                raise ValueError(ELSEWHERE)
            return msgspec.structs.replace(step, target=None)
        await _confirm(view, conn, step, page_id, now, focus)
        focus.recheck = step.op in ("fill", "press") and bool(step.target)
    records.entered = records.entered or enters(step)
    return step


async def _confirm(
    view: Snapshot, conn: sqlite3.Connection, step: MacroStep, page_id: int, now: Plan, focus: Focus
) -> None:
    """Accept only the control that was planned, and for a key alone only while it has the focus."""
    field, records = now.field or step, view.records
    if step.op == "fill" and now.element:
        async with asyncio.timeout(4):
            await now.element.wait_for_element_state("visible")
            await now.element.wait_for_element_state("editable")
    await view.validate([field])
    found = await _label(view, conn, field, page_id, 4000)
    if not _raw(field):
        await view.read()
    records.require(found)
    if found != now.label or now.ref and records.refs.get(found) != now.ref and await _swapped(now):
        raise ValueError(MOVED)
    if not step.target and step.op == "press" and not await focus.held():
        raise ValueError(ELSEWHERE)
