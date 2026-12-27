"""Shared browser fixtures and helpers for the disposable local application."""

import asyncio
import re
import sqlite3
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager, closing
from itertools import count
from pathlib import Path
from typing import Any

import msgspec
import pytest
import pytest_asyncio
from playwright.async_api import (
    Browser as PlaywrightBrowser,
)
from playwright.async_api import (
    BrowserContext,
    Page,
    async_playwright,
)

from dokimos.browser import auth
from dokimos.browser.connection import Browser
from dokimos.browser.monitors import Monitor
from dokimos.browser.session import LivePage
from dokimos.core.config import WorkspaceConfig, load_config
from dokimos.core.models import Act, Reset, Snapshot, StepResult
from dokimos.core.models import MacroStep as Step
from dokimos.store import db
from synthetic_app import serve, snapshot_id_of, system_browser

HOME = Step("goto", "/items/1")


class Harness:
    """Thin test driver over public Browser.execute(Act | Snapshot | Reset)."""

    def __init__(
        self,
        database: Path,
        cfg: WorkspaceConfig,
        shared_browser: PlaywrightBrowser | None = None,
    ) -> None:
        self.cfg = cfg
        self.context: BrowserContext | None = None
        self._conn: sqlite3.Connection | None = None
        self.on_launch: Callable[[Path | str], None] | None = None
        self.sleep_hook: auth.Sleeper | None = None
        self.settle_hook: Callable[[Monitor], Awaitable[None]] = Monitor.settle

        @asynccontextmanager
        async def open_context(
            c: WorkspaceConfig, path: Path | str, headless: bool
        ) -> AsyncIterator[BrowserContext]:
            if self.on_launch:
                self.on_launch(path)
            opts = auth.launch_options(c, headless=headless)
            if (
                shared_browser is not None
                and not path
                and headless
                and c.browser.executable_path == self.cfg.browser.executable_path
                and c.browser.channel == self.cfg.browser.channel
            ):
                async with await shared_browser.new_context(viewport=opts["viewport"]) as ctx:
                    self.context = ctx
                    try:
                        yield ctx
                    finally:
                        if self.context is ctx:
                            self.context = None
                return
            async with async_playwright() as pw:
                async with await pw.chromium.launch_persistent_context(path, **opts) as ctx:
                    self.context = ctx
                    try:
                        yield ctx
                    finally:
                        if self.context is ctx:
                            self.context = None

        async def sleep(seconds: float) -> None:
            if self.sleep_hook:
                await self.sleep_hook(seconds)
            else:
                await asyncio.sleep(seconds)

        self.driver = auth.BrowserDriver(open_context=open_context, sleep=sleep)

        async def settle(monitor: Monitor) -> None:
            await self.settle_hook(monitor)

        self.browser = Browser(database, driver=self.driver, settle=settle)

    @property
    def is_open(self) -> bool:
        return self.context is not None

    @property
    def page(self) -> Page:
        assert self.context is not None and self.context.pages
        return self.context.pages[0]

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = db.connect(self.browser.database)
        return self._conn

    async def reset(self, reload_auth: bool = True) -> str:
        outcome = await self.browser.execute(Reset(reload_auth))
        if outcome.error:
            raise ValueError(outcome.error)
        return outcome.text

    async def snapshot(
        self,
        scope: str | None = None,
        max_lines: int = 55,
        cursor: str | None = None,
        find: str | None = None,
        snapshot_id: str | None = None,
    ) -> str:
        outcome = await self.browser.execute(Snapshot(scope, max_lines, cursor, find, snapshot_id))
        if outcome.error:
            raise ValueError(outcome.error)
        return outcome.text

    async def act(
        self,
        steps: list[Step],
        run_id: str = "local",
        screenshot: bool = False,
        snapshot: bool = False,
        snapshot_id: str | None = None,
    ) -> StepResult:
        outcome = await self.browser.execute(Act(steps, run_id, screenshot, snapshot, snapshot_id))
        if outcome.error:
            raise ValueError(outcome.error)
        assert outcome.result is not None
        return outcome.result

    async def close(self) -> None:
        try:
            await self.browser.close()
        finally:
            if self._conn is not None:
                self._conn.close()
                self._conn = None


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def browser(tmp_path_factory: pytest.TempPathFactory) -> AsyncIterator[Harness]:
    workspace = tmp_path_factory.mktemp("browser")
    async with serve() as address:
        with pytest.MonkeyPatch.context() as mp:
            mp.chdir(workspace)
            mp.setenv("HOME", str(tmp_path_factory.mktemp("browser-home")))
            Path(".dokimos").mkdir(mode=0o700)
            Path(".dokimos/config.toml").write_text(
                f'[app]\nbase_url="{address}"\n'
                'allowed_hosts=["127.0.0.1"]\n'
                'auth_hosts=["localhost"]\n'
                'ignore_noise=["/ignored"]\n'
                f'[browser]\nexecutable_path="{system_browser()}"\n'
            )
            cfg = load_config()
            async with async_playwright() as pw:
                chromium = await pw.chromium.launch(executable_path=system_browser(), headless=True)
                try:
                    harness = Harness(Path(".dokimos/state.db"), cfg, chromium)
                    try:
                        yield harness
                    finally:
                        await harness.close()
                finally:
                    await chromium.close()


@pytest.fixture(scope="module")
def empty_database(browser: Harness) -> Iterator[sqlite3.Connection]:
    with closing(sqlite3.connect(":memory:")) as empty:
        browser.conn.backup(empty)
        yield empty


@pytest_asyncio.fixture(loop_scope="module")
async def app(browser: Harness, empty_database: sqlite3.Connection, tmp_path: Path) -> Harness:
    runs = Path(".dokimos/runs")
    if runs.exists():
        runs.rename(tmp_path / "previous-runs")
    await browser.reset(reload_auth=False)
    empty_database.backup(browser.conn)
    browser.settle_hook = Monitor.settle
    await browser.snapshot()
    return browser


def long_refs(tree: str) -> str:
    """Join each row's short refs to the snapshot ID on the first line, giving refs that work alone."""
    sid = snapshot_id_of(tree)
    return re.sub(
        r"(?m)^( *)((?:f\d+)?e\d+)(?: (f\d+))?(?= )",
        lambda m: f"{m[1]}{sid}:{m[2]}" + (f" {sid}:{m[3]}" if m[3] else ""),
        tree,
    )


def ref(snapshot: str, label: str) -> str:
    match = re.search(r"(s\d+:(?:f\d+)?e\d+) " + label, long_refs(snapshot))
    assert match, snapshot
    return match[1]


def frame_scopes(tree: str) -> list[str]:
    return re.findall(r"(s\d+:f\d+) iframe", long_refs(tree))


async def home_snapshot(app: Harness) -> str:
    assert (await app.act([HOME])).ok
    form = app.page.frame_locator("#form")
    await form.frame_locator("iframe[name=details]").get_by_role("button", name="Details").wait_for()
    return await app.snapshot()


@asynccontextmanager
async def limited(app: Harness, **limits: Any) -> AsyncIterator[LivePage]:
    """Drive the open tab with other wait limits. Short ones keep the tests fast."""
    cfg = msgspec.structs.replace(app.cfg, browser=msgspec.structs.replace(app.cfg.browser, **limits))
    live = LivePage(cfg, app.conn, app.page, count(1))
    try:
        yield live
    finally:
        await live.close()
        app.page.set_default_timeout(4000)


def _awaits(task: "asyncio.Task[Any]") -> set[str]:
    """Name each coroutine the task is suspended in, such as `CDPSession.detach`."""
    names, inner = set[str](), task.get_coro()
    while inner:
        names.add(getattr(inner, "__qualname__", ""))
        inner = getattr(inner, "cr_await", None)
    return names


async def cancel_in(task: "asyncio.Task[Any]", *stages: str) -> set[str]:
    """Cancel once the task has waited in each stage in turn. Return where it waited afterwards."""
    async with asyncio.timeout(20):
        for stage in stages:
            while stage not in _awaits(task):
                assert not task.done(), f"Finished before {stage}"
                await asyncio.sleep(0)
        task.cancel()
        later = set[str]()
        while not task.done():
            await asyncio.sleep(0)
            later |= _awaits(task)
    return later
