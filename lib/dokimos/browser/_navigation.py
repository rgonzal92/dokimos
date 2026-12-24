from collections.abc import Awaitable, Callable
from urllib.parse import urljoin

from playwright.async_api import Frame, Page

from dokimos.browser import auth
from dokimos.browser._prerequisites import UnsafeSession
from dokimos.core.config import WorkspaceConfig


async def goto(
    page: Page, cfg: WorkspaceConfig, target: str | None, visit: bool, expire: Callable[[str], str]
) -> None:
    dest = urljoin(cfg.app.base_url if visit or page.url == "about:blank" else page.url, target or "")
    if not target or not cfg.app.allowed(dest):
        raise ValueError("Navigation blocked. Use a configured application URL.")
    response = await page.goto(dest, wait_until="domcontentloaded")
    if not visit and response:
        if response.status == 401:
            expire("HTTP 401")
        elif auth.unsafe_redirect(response, cfg.app, base_only=False):
            expire("login redirect")
    if visit and (not response or not response.ok or response.request.redirected_from or page.url != dest):
        raise UnsafeSession("Record navigation diverged. Stop. Never replay.")


async def history(page: Page, cfg: WorkspaceConfig, op: str, check: Callable[[], Awaitable[None]]) -> None:
    destination = page.url
    if op == "back":
        cdp = await page.context.new_cdp_session(page)
        try:
            history = await cdp.send("Page.getNavigationHistory", timeout=4000)
        finally:
            await cdp.detach()
        index = history["currentIndex"]
        destination = history["entries"][index - 1]["url"] if index else ""
    if not cfg.app.allowed(destination):
        raise ValueError("Navigation blocked. Destination must be inside the configured application.")
    await check()
    if op == "back":
        await page.go_back(wait_until="domcontentloaded")
    else:
        await page.reload(wait_until="domcontentloaded")


def watch_blob(child: Page, seen: Callable[[], None]) -> None:
    """Call `seen` once if this popup shows a blob, now or after a later navigation."""

    def detach(_: Page) -> None:
        child.remove_listener("framenavigated", observe)
        child.remove_listener("close", detach)

    def observe(frame: Frame) -> None:
        if frame is child.main_frame and frame.url.startswith("blob:"):
            detach(child)
            seen()

    # An immediate blob can already be loaded. A blank popup can navigate after the reply.
    child.on("framenavigated", observe)
    child.on("close", detach)
    observe(child.main_frame)
