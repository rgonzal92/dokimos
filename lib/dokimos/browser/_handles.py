"""Hold and read single live elements without leaving handles or stale references behind."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Any

from playwright.async_api import Error, JSHandle, Locator, Page

FIELDS = "input,textarea,select,option,[contenteditable],[role=textbox],[role=spinbutton]"
ELEMENT_PATH = """el => {
    const path = [];
    while (el && path.length <= 128) {
        if (el.parentNode) {
            path.push(Array.prototype.indexOf.call(el.parentNode.children,el));
            el = el.parentNode;
        } else if (el.host) {
            path.push(-1);
            el = el.host;
        } else if (el.defaultView?.frameElement) {
            path.push(-2);
            el = el.defaultView.frameElement;
        } else break;
    }
    return path.reverse();
}"""


@asynccontextmanager
async def disposed[T: JSHandle](handle: T) -> AsyncIterator[T]:
    try:
        yield handle
    finally:
        with suppress(Error):
            await handle.dispose()


async def control_snapshot(page: Page, element: Locator) -> list[Any]:
    """Restore Playwright's page-wide references after reading one control."""
    tree: list[Any] = await element.aria_snapshot_json(mode="ai", timeout=500)
    await page.aria_snapshot_json(mode="ai")
    return tree
