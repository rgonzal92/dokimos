"""Choose an option in a native select, refusing every other control before anything is sent."""

from playwright.async_api import Locator

from dokimos.browser._prerequisites import AttemptStop
from dokimos.core.report import AttemptFailure

_READY = r"""async (el, wanted) => {
    const select = el.matches('select') ? el : el.closest('label')?.control;
    if (!select?.matches('select')) return {problem: 'custom'};
    const clean = text => text.replace(/[\u200b\u00ad]/g, '').trim().replace(/\s+/g, ' ');
    const found = () => [...select.options].find(
        option => [option.value, option.label].includes(wanted) || clean(option.label) === clean(wanted));
    for (const end = performance.now() + 4000; !found();) {
        if (performance.now() > end) return {problem: 'missing'};
        await new Promise(done => setTimeout(done, 50));
    }
    return {label: found().label};
}"""
_REFUSALS = {
    "custom": "Not a native select. Click it to open it, take a snapshot, then click the option's ref.",
    "missing": "This select has no such option. Take a snapshot and use a listed option.",
}


class Refused(AttemptStop):
    """A step stopped before dispatch. As the first step it leaves the record unlocked."""

    failure = AttemptFailure.PREFLIGHT


async def select(target: Locator, value: str) -> str:
    """Return the chosen label. Match as Playwright does and give late options its usual wait."""
    found = await target.evaluate(_READY, value)
    if problem := found.get("problem"):
        raise Refused(_REFUSALS[problem])
    await target.select_option(value)
    return str(found["label"])
