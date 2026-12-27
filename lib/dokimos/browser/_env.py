"""Share one open page with the code that runs, checks and reports its steps."""

import sqlite3
from collections.abc import Awaitable, Callable

import msgspec
from playwright.async_api import Locator, Page

from dokimos.browser._field_state import FieldTracker
from dokimos.browser._health import PageHealth
from dokimos.browser._locators import LocatorResolver
from dokimos.browser._snapshot import Snapshot as View
from dokimos.browser.monitors import Monitor
from dokimos.browser.record_guard import RecordGuard
from dokimos.core.config import WorkspaceConfig
from dokimos.core.models import MacroStep, Snapshot


class PageEnv(msgspec.Struct, frozen=True):
    """One page and its collaborators. Each tree read here reaches the guard, even if a Ref then fails."""

    cfg: WorkspaceConfig
    load_cfg: Callable[[], WorkspaceConfig]
    conn: sqlite3.Connection
    page: Page
    view: View
    fields: FieldTracker
    locators: LocatorResolver
    guard: RecordGuard
    monitor: Monitor
    health: PageHealth
    settle: Callable[[], Awaitable[None]]

    async def check_page(self, *, check_tab: bool = True) -> None:
        self.health.require(check_tab=check_tab)
        await self.monitor.watch_windows(self.page)
        await self.view.documents.check()
        self.health.require(check_tab=check_tab)

    async def validate(self, steps: list[MacroStep], scope: str | None = None) -> None:
        """Check that every Ref still names the control that its Snapshot listed."""
        if refs := self.view.refs_in(steps, scope):
            self.guard.sync(await self.view.read(), False)
            await self.view.confirm(refs)

    async def live_root(self, snapshot_id: str, frame: str) -> Locator:
        self.view.require_current(snapshot_id)
        if not frame:
            return self.page.locator("body")
        await self.validate([], frame)
        return await self.view.frame_body(frame)

    async def capture(self, cmd: Snapshot) -> str:
        first = cmd.cursor is None
        intents = self.locators.intents() if first and cmd.find is None else []
        query = self.view.query(cmd)
        if first:
            await self.validate([], query.scope)
            self.guard.sync(await self.view.render(query, intents), True)
        return await self.view.page_of(cmd, query)
