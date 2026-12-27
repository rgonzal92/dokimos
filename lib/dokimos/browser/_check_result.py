"""Decide UI Checks from what the page shows."""

from playwright.async_api import Error, FrameLocator
from playwright.async_api import Locator as Element

from dokimos.browser._act import check_value
from dokimos.browser._checkpoint import Checkpoint, require_visible_text
from dokimos.browser._env import PageEnv
from dokimos.browser._errors import CheckFailed
from dokimos.browser._field_state import FieldTracker
from dokimos.browser._handles import FIELDS, disposed
from dokimos.browser._locators import EXPLICIT, ROWS, LocatorResolver, in_frame
from dokimos.browser._roles import EXPLICIT_ROLE
from dokimos.core.models import MacroStep, absence

_CHECKED = """el => {
    if (!el.matches('input, textarea, select') && !el.isContentEditable) {
        const control = el.closest('button, [role=button], [role=checkbox], [role=radio]');
        if (control) el = control;
        else if (!el.matches('a, option, optgroup, [role=link]')) el = el.closest('label')?.control || el;
    }
    if (el instanceof HTMLInputElement && ['checkbox', 'radio'].includes(el.type))
        return el.indeterminate ? 'mixed' : el.checked;
    const roleOf = EXPLICIT_ROLE;
    const role = roleOf(el) || (el.matches('option') ? 'option' : null);
    const checkable = ['checkbox', 'menuitemcheckbox', 'option', 'radio', 'switch',
                       'menuitemradio', 'treeitem'];
    if (!checkable.includes(role)) throw new Error();
    const checked = el.getAttribute('aria-checked')?.toLowerCase();
    if (['option', 'treeitem'].includes(role) && !['true', 'false', 'mixed'].includes(checked))
        throw new Error();
    return checked === 'mixed' ? 'mixed' : checked === 'true';
}""".replace("EXPLICIT_ROLE", EXPLICIT_ROLE)

_BUTTON_STATE = """(el, state) => {
    if (state === 'expanded') {
        if (el.matches('details > summary:first-of-type')) return el.parentElement.open;
        const target = el.popoverTargetElement;
        if (target?.popover != null && el.matches(':enabled') &&
            ['button', 'submit', 'reset'].includes(el.type) && !(el.form && el.type === 'submit'))
            return target.matches(':popover-open');
    }
    return el.getAttribute('aria-' + state)?.toLowerCase() === 'true';
}"""


async def check_targets(locators: LocatorResolver, steps: list[MacroStep]) -> None:
    """Reject ambiguous selectors before a check-only batch starts. Recheck at execution."""
    for position, step in enumerate(steps, 1):
        if not (step.target or "").startswith(EXPLICIT) or check_value(step).startswith("count="):
            continue
        element, *_ = await locators.resolve(step)
        if await element.count() > 1:
            raise ValueError(
                f"UI check unavailable. Step {position} matches several elements. "
                "Use a fresh Snapshot Ref for the intended one."
            )


async def check(env: PageEnv, step: MacroStep, checkpoint: Checkpoint | None) -> None:
    value = check_value(step)
    try:
        element, cached, _, _, chain = await env.locators.resolve(step)
        frame = in_frame(env.page, chain or "")
        if isinstance(frame, FrameLocator) and not await frame.owner.is_visible():
            raise ValueError("UI check frame unavailable. Verify readiness.")
        if cached and await element.evaluate_all("(els,rows)=>els.some(el=>el.closest(rows))", ROWS):
            raise ValueError("Verify the row using a fresh Snapshot Ref.")
        if cached and not absence(step) and not await element.count():
            raise CheckFailed("UI check failed (target absent).")
        if checkpoint and await element.count() == 1 and await element.is_visible():
            await checkpoint.reveal(env, element, step)
        elif not checkpoint and value.startswith("text=") and await element.is_visible():
            await require_visible_text(element)
        if await _matches(env.fields, element, value):
            return
    except Error:
        raise ValueError("UI check unavailable. Verify target and readiness.") from None
    raise CheckFailed(f"UI check failed ({value.partition('=')[0]}).")


async def _matches(fields: FieldTracker, element: Element, value: str) -> bool:
    if value in ("valid", "invalid", "retained"):
        return await fields.check(element, value)
    if value in ("visible", "hidden"):
        return await element.is_visible() == (value == "visible")
    if value in ("disabled", "enabled"):
        return await element.is_enabled() == (value == "enabled")
    if value == "editable":
        script = """el => el.isConnected && getComputedStyle(el).interactivity !== 'inert' &&
            !el.closest('[inert],dialog:modal')?.hasAttribute('inert')"""
        async with disposed(await element.element_handle()) as field:
            return await field.is_editable() and bool(await field.evaluate(script))
    if value == "readonly":
        script = """el => el.hasAttribute('readonly') && (
            el instanceof HTMLTextAreaElement || (el instanceof HTMLInputElement &&
                ['text', 'search', 'url', 'tel', 'email', 'password', 'number',
                 'date', 'month', 'week', 'time', 'datetime-local'].includes(el.type))
        )"""
        return bool(await element.evaluate(script))
    if value in ("checked", "unchecked"):
        return await element.evaluate(_CHECKED) is (value == "checked")
    if value in ("pressed", "expanded"):
        return bool(await element.evaluate(_BUTTON_STATE, value))
    if value.startswith("count="):
        return await element.count() == int(value[6:])
    if value.startswith("text="):
        return await element.is_visible() and bool(
            await element.evaluate(
                """(el, [fields, expected]) => {
                    if (el.closest(fields) || el.querySelector(fields)) throw new Error();
                    return el.innerText?.trim() === expected;
                }""",
                [FIELDS, value[5:].strip()],
            )
        )
    raise ValueError("Invalid UI check.")
