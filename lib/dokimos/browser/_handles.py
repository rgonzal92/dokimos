"""Hold and read single live elements without leaving handles or stale references behind."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Any

from playwright.async_api import ElementHandle, Error, Locator, Page

FIELDS = "input,textarea,select,option,[contenteditable],[role=textbox],[role=spinbutton]"


@asynccontextmanager
async def disposed(handle: ElementHandle) -> AsyncIterator[ElementHandle]:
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
