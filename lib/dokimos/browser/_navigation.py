import sqlite3
from collections.abc import Awaitable, Callable
from urllib.parse import urljoin

from playwright.async_api import Page

from dokimos.browser._prerequisites import UnsafeSession
from dokimos.core.config import WorkspaceConfig


async def goto(page: Page, cfg: WorkspaceConfig, target: str | None, visit: bool) -> None:
    dest = urljoin(cfg.app.base_url if visit or page.url == "about:blank" else page.url, target or "")
    if not target or not cfg.app.allowed(dest):
        raise ValueError("Navigation blocked. Use a configured application URL.")
    response = await page.goto(dest, wait_until="domcontentloaded")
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


def locate(conn: sqlite3.Connection, url: str) -> tuple[str | None, int]:
    from dokimos.store import db
    from dokimos.store import navigation as nav

    route = nav.mapped_route(conn, url)
    if route is None:
        return None, 0
    row = conn.execute("SELECT page_id FROM pages WHERE route_pattern=?", (route,)).fetchone()
    try:
        with db.write(conn, busy_ms=100):
            page_id = int(row[0]) if row else nav.ensure_page(conn, route)
            nav.learn_route_sample(conn, route, url, "browser")
    except sqlite3.Error as exc:
        if not db.busy(exc):
            raise
        if not row:
            return route, 0
        page_id = int(row[0])
    return route, page_id
