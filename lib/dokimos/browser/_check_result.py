"""Read the visible result of a UI Check."""

from playwright.async_api import Locator as Element

from dokimos.browser._checkpoint import FIELDS
from dokimos.browser.field_state import FieldTracker


async def matches(fields: FieldTracker, element: Element, value: str) -> bool:
    if value in ("valid", "invalid", "retained"):
        return await fields.check(element, value)
    if value in ("visible", "hidden"):
        return await element.is_visible() == (value == "visible")
    if value in ("disabled", "enabled"):
        return await element.is_enabled() == (value == "enabled")
    if value == "editable":
        return await element.is_editable()
    if value == "readonly":
        script = "el => el.readOnly === true || el.getAttribute('aria-readonly') === 'true'"
        return bool(await element.evaluate(script))
    if value in ("checked", "unchecked"):
        return await element.is_checked() == (value == "checked")
    if value in ("pressed", "expanded"):
        return await element.get_attribute("aria-" + value) == "true"
    if value.startswith("count="):
        return await element.count() == int(value[6:])
    if value.startswith("text="):
        return await element.is_visible() and bool(
            await element.evaluate(
                r"""(el, [fields, expected]) => {
                    if (el.closest(fields) || el.querySelector(fields)) throw new Error();
                    return el.innerText?.trim().replace(/\s+/g, ' ') === expected;
                }""",
                [FIELDS, value[5:].strip()],
            )
        )
    raise ValueError("Invalid UI check.")
