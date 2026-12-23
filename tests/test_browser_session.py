"""TEST-006 through TEST-008 against a disposable local application."""

import asyncio
import base64
import re
import sqlite3
import stat
import subprocess
import tempfile
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager, closing, suppress
from itertools import count
from pathlib import Path
from typing import Any, Literal, cast
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import msgspec
import pytest
import pytest_asyncio
from playwright.async_api import (
    Browser as PlaywrightBrowser,
)
from playwright.async_api import (
    BrowserContext,
    Error,
    Locator,
    Page,
    Route,
    async_playwright,
)

from diagnostics import record
from dokimos.browser import auth, locators
from dokimos.browser.auth import SAVED_WRITE_GRACE, SAVED_WRITE_QUIET
from dokimos.browser.connection import Browser
from dokimos.browser.field_state import FieldTracker
from dokimos.browser.monitors import Monitor
from dokimos.browser.session import LivePage, PageOptions
from dokimos.core.config import App, CountedControl, WorkspaceConfig, load_config
from dokimos.core.files import personal_storage
from dokimos.core.models import Act, Reset, Snapshot, StepResult
from dokimos.core.models import Locator as SavedLocator
from dokimos.core.models import MacroStep as Step
from dokimos.store import db
from dokimos.store import navigation as nav
from synthetic_app import serve, snapshot_id_of, system_browser

pytestmark = pytest.mark.asyncio(loop_scope="module")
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


@pytest_asyncio.fixture(loop_scope="module")
async def profile_launches(app: Harness, verified: bool) -> AsyncIterator[list[bool]]:
    matches: list[bool] = []
    with auth.profile(app.cfg, True) as expected:
        app.on_launch = lambda path: matches.append(path == expected)
        if verified:
            async with auth.browser_page(app.cfg, expected, True, driver=app.driver) as page:
                assert await auth.verify_page(page, app.cfg.app) == "VALID"
                await page.evaluate("localStorage.earlier = 'set'")
    try:
        yield matches
    finally:
        app.on_launch = None


@pytest.mark.parametrize("verified", [True, False])
async def test_reset_verified_first(app: Harness, profile_launches: list[bool], verified: bool) -> None:
    await compare_reset(app, profile_launches, verified, "later_batch")


async def test_saved_reset_keeps_session_sign_in_and_discards_drafts(app: Harness) -> None:
    with auth.profile(app.cfg, True):
        pass
    await app.reset()
    assert (await app.act([HOME])).ok
    previous = app.page
    await previous.evaluate("""() => {
        document.cookie='trial=active; path=/'
        sessionStorage.draft='private'
    }""")
    old = ref(await app.snapshot(), "button Open")
    await app.reset()
    assert previous.is_closed() and previous.context.pages == [app.page]
    assert app.page.url == "about:blank" and app.browser.info().page == "blank"
    with pytest.raises(ValueError, match="BUSY"), auth.profile(app.cfg):
        pytest.fail("reset released a live profile")
    assert (await app.act([Step("goto", "/owner-login")])).ok
    assert await app.page.evaluate("sessionStorage.draft") is None
    assert "Stale" in str((await app.act([Step("click", old)])).error)


async def test_saved_reset_rechecks_profile_permissions(app: Harness) -> None:
    with auth.profile(app.cfg, True) as path:
        pass
    await app.reset()
    assert app.browser.info().owned
    path.chmod(0o750)
    try:
        assert not app.browser.info().owned
        with pytest.raises(ValueError, match="setup"):
            await app.reset()
        assert not app.is_open
    finally:
        path.chmod(0o700)


async def test_cancel_during_saved_close(app: Harness, verified_profile: None) -> None:
    async def cancel_write_grace(seconds: float) -> None:
        if seconds == SAVED_WRITE_GRACE:
            assert saved.is_closed() and popup.is_closed()
            (blank,) = saved.context.pages
            assert blank.url == "about:blank"
            with pytest.raises(ValueError, match="BUSY"), auth.profile(app.cfg):
                pytest.fail("profile unlocked before close")
            raise asyncio.CancelledError
        await asyncio.sleep(seconds)

    app.sleep_hook = cancel_write_grace
    try:
        await app.reset(False)
        await app.reset()
        saved = app.page
        popup = await saved.context.new_page()
        with pytest.raises(asyncio.CancelledError):
            await app.reset(False)
    finally:
        app.sleep_hook = None
    assert not saved.context.pages
    with auth.profile(app.cfg):
        assert not app.is_open
    with pytest.raises(ValueError, match="Reset failed"):
        await app.snapshot()


async def test_saved_close_cross_site_burst_and_drain_cancel(app: Harness, verified_profile: None) -> None:
    port = app.cfg.app.base_url.rsplit(":", 1)[1]
    iframe_url = f"http://localhost:{port}/items/1"
    await app.reset()
    assert (await app.act([HOME])).ok
    await app.page.evaluate(
        """(src) => {
            const f = document.createElement('iframe')
            f.id = 'oopif'
            f.src = src
            document.body.appendChild(f)
        }""",
        iframe_url,
    )
    sub = app.page.frame_locator("#oopif").locator("body")
    await sub.wait_for()
    await sub.evaluate("""() => {
        for (let i = 0; i < 10000; i++) localStorage.space = String(i)
        localStorage.space = 'Green'
        localStorage.recent = 'latest'
    }""")
    await app.close()
    await app.reset()
    assert (await app.act([HOME])).ok
    await app.page.evaluate(
        """(src) => {
            const f = document.createElement('iframe')
            f.id = 'oopif'
            f.src = src
            document.body.appendChild(f)
        }""",
        iframe_url,
    )
    sub2 = app.page.frame_locator("#oopif").locator("body")
    await sub2.wait_for()
    assert await sub2.evaluate("[localStorage.space, localStorage.recent]") == ["Green", "latest"]

    cancelled = False

    async def cancel_drain(seconds: float) -> None:
        nonlocal cancelled
        if not cancelled and 0 < seconds <= SAVED_WRITE_QUIET:
            cancelled = True
            with pytest.raises(ValueError, match="BUSY"), auth.profile(app.cfg):
                pytest.fail("profile unlocked before close")
            raise asyncio.CancelledError
        await asyncio.sleep(seconds)

    saved = app.page
    app.sleep_hook = cancel_drain
    try:
        with pytest.raises(asyncio.CancelledError):
            await app.reset(False)
    finally:
        app.sleep_hook = None
    assert cancelled and not saved.context.pages
    with auth.profile(app.cfg):
        assert not app.is_open
    with pytest.raises(ValueError, match="Reset failed"):
        await app.snapshot()


async def compare_reset(app: Harness, launches: list[bool], verified: bool, batch: str) -> None:
    case = batch + ("_verified" if verified else "_fresh")
    await app.reset()
    spaces = Step("goto", "/spaces")
    result = await app.act([spaces, Step("click", "role:button:Green")])
    expected_origin = app.page.url.startswith(app.cfg.app.base_url + "/")
    record(case + "_start", navigation_ok=result.ok, expected_origin=expected_origin)
    assert result.ok and expected_origin
    assert await app.page.get_by_role("status").inner_text() == "Green"
    before = await app.page.evaluate("""() => {
        localStorage.recent = 'set'
        return {earlier: localStorage.earlier === 'set', recent: localStorage.recent === 'set',
                selected: localStorage.space === 'Green'}
    }""")
    record(case + "_before", **before)
    assert before == {"earlier": verified, "recent": True, "selected": True}

    # /spaces writes a default on load. Inspect storage on a passive page first.
    await reopen(app, HOME, case)
    same_profile = launches == [True] * (2 if verified else 1)
    after = await app.page.evaluate("""() => ({
        earlier: localStorage.earlier === 'set', recent: localStorage.recent === 'set',
        selected: localStorage.space === 'Green', missing: localStorage.getItem('space') === null
    })""")
    record(case + "_after", same_profile=same_profile, **after)
    assert same_profile
    assert after == {**before, "missing": False}
    assert (await app.act([spaces])).ok
    assert await app.page.get_by_role("status").inner_text() == "Green"


async def test_heal_frame_and_replay(app: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    start = await app.act([HOME])
    assert start.ok and start.matched_route == "/items/:id"
    await app.page.wait_for_load_state("load")
    snapshot = await app.snapshot()
    submit = ref(snapshot, "button Submit")
    assert re.search(r":f\d+e", submit)
    assert "Submit" in await app.snapshot(scope=frame_scopes(snapshot)[0])
    current = await app.snapshot()
    details = ref(current, "button Details")
    assert "Stale" in str((await app.act([Step("click", submit)])).error)
    submit = ref(current, "button Submit")
    result = await app.act([Step("click", submit, save_as="submit_order"), Step("click", details)])
    assert result.ok
    assert result.cache == ((1, "stored", "submit_order"), (2, "stored", "button_details"))
    saved = (Step("click", "submit_order"), Step("click", "button_details"))
    assert "submit_order" in await app.snapshot()
    page_id = nav.ensure_page(app.conn, "/items/:id")
    item = nav.get_locator(app.conn, page_id, "submit_order")
    assert item and (item.frame_chain, item.test_id, item.stable_selector) == ("#form", "v1", "#save")
    nested = nav.get_locator(app.conn, page_id, "button_details")
    assert nested and nested.frame_chain == "#form >> iframe[name=details]"
    blocked = AsyncMock(side_effect=AssertionError("Unexpected snapshot"))
    for cls in (Page, Locator):
        monkeypatch.setattr(cls, "aria_snapshot_json", blocked)
        monkeypatch.setattr(cls, "aria_snapshot", blocked)
    result = await app.act([Step("goto", "/items/2?private"), *saved])
    assert result.ok and result.healed_locators == ("submit_order",)
    assert result.cache == ((2, "healed", "submit_order"), (3, "reused", "button_details"))
    assert "private" not in result.current_url
    assert await app.page.frame_locator("#form").locator("#save").get_attribute("title") == "sent"
    assert (await app.act(list(saved))).healed_locators == ()
    blocked.assert_not_called()
    row = app.conn.execute("SELECT * FROM locator_cache WHERE intent='submit_order'").fetchone()
    assert (row["test_id"], row["heal_count"], row["hit_count"], row["a11y_regressed"]) == ("v2", 1, 2, 0)
    samples = app.conn.execute("SELECT sample_path FROM route_samples").fetchall()
    assert {row[0] for row in samples} >= {"/items/1", "/items/2"}
    assert not any("private" in row[0] for row in samples)


@pytest.mark.parametrize("replacement", [False, True])
@pytest.mark.parametrize("repair", [False, True])
async def test_changed_during_action(
    app: Harness, monkeypatch: pytest.MonkeyPatch, replacement: bool, repair: bool
) -> None:
    await app.act([HOME])
    page = nav.ensure_page(app.conn, "/items/:id")
    saved = SavedLocator(page, "race", "#form", "old" if repair else "v1", "button", "Submit", "#save")
    nav.upsert_locator(app.conn, saved)
    current = SavedLocator(page, "race", test_id="new") if replacement else None
    original = Locator.click
    calls = 0

    async def concurrent_change(button: Locator) -> None:
        nonlocal calls
        await original(button)
        calls += 1
        with closing(db.connect(Path(".dokimos/state.db"))) as other:
            other.execute("DELETE FROM locator_cache WHERE intent='race'")
            if current:
                nav.upsert_locator(other, current)

    monkeypatch.setattr(Locator, "click", concurrent_change)
    result = await app.act([Step("click", "race")])
    assert result.ok and result.steps_completed == calls == 1
    assert result.cache == ((1, "unknown", "race"),) and not result.healed_locators
    assert nav.get_locator(app.conn, page, "race") == current
    assert not app.conn.execute(
        "SELECT 1 FROM locator_cache WHERE intent='race' AND (hit_count OR heal_count)"
    ).fetchall()


async def test_cache_partial_and_late_failure(app: Harness) -> None:
    save = Step("wait", "css:#note", save_as="visible")
    result = await app.act(
        [HOME, save, Step("goto", "/items/2"), Step("wait", "visible"), Step("click", "absent")]
    )
    assert not result.ok and result.steps_completed == 4
    assert result.cache == ((2, "stored", "visible"), (4, "reused", "visible"))
    app.settle_hook = AsyncMock(side_effect=ValueError("late failure"))
    result = await app.act([Step("fill", "visible", "private")])
    assert not result.ok and result.steps_completed == 0 and result.error == "late failure"
    assert result.cache == ((1, "reused", "visible"),)
    assert app.conn.execute("SELECT hit_count FROM locator_cache WHERE intent='visible'").fetchone()[0] == 2


async def test_failed_cache_commit(app: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    await app.act([HOME])
    page = nav.ensure_page(app.conn, "/items/:id")
    old = SavedLocator(page, "rollback", "#form", "old", "button", "Submit", "#save")
    nav.upsert_locator(app.conn, old)
    step = Step("click", "rollback")
    with monkeypatch.context() as patch:

        def fail(*args: object, **kwargs: object) -> None:
            raise ValueError("rollback")

        patch.setattr(nav, "record_heal", fail)
        result = await app.act([step])
        assert (
            not result.ok and result.error == "rollback" and not result.cache and not result.healed_locators
        )

    # Deny COMMIT after the repair has run and allow the real rollback.
    app.conn.set_authorizer(
        lambda op, arg, *_: (
            sqlite3.SQLITE_DENY if op == sqlite3.SQLITE_TRANSACTION and arg == "COMMIT" else sqlite3.SQLITE_OK
        )
    )
    direct = LivePage(app.cfg, app.conn, app.page, count(1))
    try:
        with pytest.raises(sqlite3.DatabaseError):
            await direct.execute(Act([step]))
    finally:
        await direct.close()
        app.conn.set_authorizer(None)
    assert not app.conn.in_transaction and nav.get_locator(app.conn, page, "rollback") == old
    row = app.conn.execute(
        "SELECT hit_count,heal_count FROM locator_cache WHERE intent='rollback'"
    ).fetchone()
    assert tuple(row) == (0, 0)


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


@pytest.mark.parametrize(("seconds", "unfinished"), [(0.2, True), (5, False)])
async def test_the_settle_limit_decides_when_a_slow_response_is_incomplete(
    app: Harness, seconds: float, unfinished: bool
) -> None:
    assert (await app.act([HOME])).ok

    async def slowly(route: Route) -> None:
        await asyncio.sleep(0.6)
        with suppress(Error):
            await route.fulfill(json={"data": {}})

    await app.page.route("**/slow/**", slowly)
    script = "() => { fetch('/slow/items'); fetch('/slow/graphql', {method: 'POST', body: '{}'}); }"
    async with limited(app, settle_timeout_seconds=seconds) as live:
        started = time.monotonic()
        result = (await live.execute(Act([Step("eval", value=script)]))).result
        took = time.monotonic() - started
        assert result and result.ok and result.evidence
        assert bool(result.evidence.get("incomplete_requests")) is unfinished
        assert bool(result.evidence["graphql_incomplete"]) is unfinished
        assert took < 3
        if not unfinished:
            started = time.monotonic()
            assert (await live.execute(Act([Step("eval", value="() => 1")]))).result
            assert time.monotonic() - started < 1
    await app.page.unroute("**/slow/**")


async def test_the_wait_limit_covers_every_element_wait(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    form = """<input aria-label="First"><input aria-label="Later">
        <select aria-label="Kind"><option>A</option></select>"""
    lock = "() => document.querySelector('[aria-label=Later]').disabled = true"
    async with limited(app, wait_timeout_seconds=0.4) as live:
        for steps in (
            [Step("wait", "text:Absent")],
            [Step("click", "text:Absent")],
            [Step("fill", "role:textbox:Later", "2")],
            [Step("select", "css:select", "B")],
            [Step("fill", "role:textbox:First", "1"), Step("fill", "role:textbox:Later", "2")],
        ):
            await app.page.set_content(form)
            if len(steps) == 2:
                await app.page.evaluate("() => document.querySelector('input').oninput = " + lock)
            elif steps[0].op == "fill":
                await app.page.evaluate(lock)
            await live.execute(Snapshot())
            started = time.monotonic()
            result = (await live.execute(Act(steps))).result
            assert result and not result.ok and result.steps_completed == len(steps) - 1, result
            assert time.monotonic() - started < 2.5, steps


@pytest.mark.parametrize("unrelated", [False, True])
async def test_ambiguous_then_missing_label(app: Harness, unrelated: bool) -> None:
    submit = ref(await home_snapshot(app), "button Submit")
    saved = await app.act([Step("click", submit, save_as="confirm")])
    assert saved.ok, saved.error
    control = app.page.frame_locator("#form").locator("#save")
    await control.evaluate("el => el.after(el.cloneNode(true))")
    result = await app.act([Step("click", "confirm")])
    assert not result.ok and "Ambiguous" in str(result.error)
    assert not result.cache
    await control.first.evaluate(
        """el => {el.nextElementSibling.remove()
            el.removeAttribute('data-testid')
            el.onclick=()=>el.remove()}"""
    )
    if unrelated:
        await control.evaluate("el => el.insertAdjacentHTML('afterend', '<button>Submit</button>')")
    for name in ("Cancel", ""):
        await control.evaluate("(el, name) => el.innerText=name", name)
        result = await app.act([Step("click", "confirm")])
        assert not result.ok and not result.cache and "accessible name" in str(result.error)
        assert await control.count() == 1
    await control.evaluate("el => el.innerText='Submit'")
    contradicted = await app.act([Step("click", "confirm")])
    assert not contradicted.ok and not contradicted.cache and await control.count() == 1
    page = nav.ensure_page(app.conn, "/items/:id")
    assert nav.page_hints(app.conn, page, "/items/:id", "#form")[2] == 1
    assert nav.get_locator(app.conn, page, "confirm") == SavedLocator(
        page, "confirm", "#form", "v1", "button", "Submit", "#save"
    )


async def test_blocked_before_navigation(app: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    await app.act([HOME])
    forbidden = AsyncMock(side_effect=AssertionError("Unexpected navigation"))
    monkeypatch.setattr(app.page, "goto", forbidden)
    for url in ("https://example.com", "//example.test/path", "file:///tmp", "http://user@127.0.0.1"):
        result = await app.act([Step("goto", url), Step("click", "css:#events")], run_id="demo")
        assert not result.ok and result.steps_completed == 0 and result.screenshot_path
        shot = Path(result.screenshot_path)
        assert shot.parent == Path(".dokimos/runs/demo") and shot.name.startswith("fail-")
        assert shot.read_bytes().startswith(b"\x89PNG")
        assert stat.S_IMODE(shot.stat().st_mode) == 0o600
    forbidden.assert_not_called()
    for steps in ([], [HOME] * 21):
        with pytest.raises(ValueError, match="Use 1 to 20 steps"):
            await app.act(steps, "demo")
    with pytest.raises(ValueError, match="Invalid run"):
        await app.act([HOME], "../outside")


async def test_screenshot_write_off_loop(app: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    owner = threading.get_ident()
    create = tempfile.NamedTemporaryFile

    def check_thread(*args: Any, **kwargs: Any) -> object:
        assert threading.get_ident() != owner
        return create(*args, **kwargs)

    monkeypatch.setattr(tempfile, "NamedTemporaryFile", check_thread)
    result = await app.act([HOME], screenshot=True, run_id="worker")
    assert result.ok and result.screenshot_path
    assert Path(result.screenshot_path).read_bytes().startswith(b"\x89PNG")


async def test_batch_validation_before_input(app: Harness) -> None:
    scope = frame_scopes(await home_snapshot(app))[0]
    await app.page.evaluate("""() => {
        window.eventsSeen = [];
        for (const event of ['click', 'keydown'])
            document.addEventListener(event, () => eventsSeen.push(event));
    }""")
    for invalid in (
        Step("wait"),
        Step("wait", ""),
        Step("wait", " \t"),
        Step("wait", value="3000"),
        Step("wait", "text:Open", "private"),
        Step("click"),
        Step("click", "text:Open", "private"),
        Step("hover", " "),
        Step("hover", "text:Open", "private"),
        Step("check", value="visible"),
        Step("check", "text:Open"),
        Step("fill", value="private"),
        Step("fill", "css:#note"),
        Step("select", value="private"),
        Step("select", "css:#region"),
        Step("eval"),
        Step("eval", value="  "),
        Step("eval", "private", "private"),
        Step("eval", value="private", save_as="name"),
        Step("scroll", scope=scope),
        Step("field_state", "e1"),
        Step("back", scope=scope),
        Step("reload", save_as="name"),
        Step("goto", "/spaces", scope=scope),
        Step("goto", "/spaces", save_as="name"),
        Step("goto", "/spaces", scope=""),
        Step("goto"),
        Step("goto", "  "),
        Step("goto", value="/private"),
        Step("goto", value=app.cfg.app.base_url + "/private"),
        Step("goto", "/spaces", value=""),
        Step("goto", "/spaces", value="/private"),
        Step("press", value="Tab", scope=scope),
        Step("press", value=""),
        Step("press", "css:#note"),
        Step("press", value="Tab", save_as="name"),
        Step("press", " ", "Tab", scope="s0:f999"),
        Step("press", "", "Tab", scope=""),
    ):
        result = await app.act([Step("click", "text:Open"), invalid])
        assert not result.ok and result.steps_completed == 0 and invalid.op in str(result.error)
        if invalid.op == "wait":
            assert "target" in str(result.error) and "value" in str(result.error)
            assert "private" not in str(result.error)
        if invalid.op == "goto":
            assert "target" in str(result.error) and "private" not in str(result.error)
    assert await app.page.evaluate("eventsSeen") == []
    pressed = await app.act([Step("press", "css:#amount", "a", scope=scope), Step("press", value="b")])
    assert pressed.ok, pressed.error
    assert await app.page.frame_locator("#form").locator("#amount").input_value() == "ab"

    await app.snapshot()
    learned = Step("fill", "css:#note", "demo", save_as="100")
    assert (await app.act([learned])).ok
    assert (await app.act([Step("goto", "/spaces"), HOME, Step("wait", "100")])).ok
    unknown = await app.act([HOME, Step("wait", "101")])
    assert not unknown.ok and unknown.steps_completed == 1 and "Unknown intent" in str(unknown.error)
    assert unknown.check_failed is msgspec.UNSET


async def test_blank_values_can_clear_controls_and_press_space(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <select aria-label="Kind"><option>A</option><option value="">None</option></select>
        <input aria-label="Note" value="note">
    """)
    result = await app.act(
        [
            Step("select", "css:select", ""),
            Step("fill", "css:input", ""),
            Step("press", value=" "),
            Step("press", "css:input", "Shift+A"),
            Step("check", "css:button", "count=000000000"),
        ]
    )
    assert result.ok and await app.page.locator("select").input_value() == ""
    assert await app.page.locator("input").input_value() == " A"


async def test_bad_selector_or_check_never_reaches_first_input(app: Harness) -> None:
    tree = await home_snapshot(app)
    frame = frame_scopes(tree)[0]
    button = ref(tree, "button Open")
    for bad in (
        Step("click", "role:button"),
        Step("wait", "role:"),
        Step("hover", "role::private"),
        Step("wait", "role:button: "),
        Step("check", "role:button:password=private", "visible"),
        Step("check", "role:nonexistent:Open", "count=0"),
        Step("check", "text:password=private", "visible"),
        Step("check", "css:input[value=private]", "count=0"),
        Step("check", "css:   ", "count=0"),
        Step("wait", "css:["),
        *(
            step
            for target in ("css:#", "css:.", "css:button,,input", "css:[id", "css:[id=")
            for step in (Step("check", target, "visible"), Step("wait", target))
        ),
        Step("fill", "testid:", "private"),
        Step("select", "text: ", "private"),
        Step("press", "bad:private", "Tab"),
        Step("wait", "s0:private"),
        Step("check", "cached", "visible", scope=frame),
        Step("wait", button, scope=frame),
        Step("hover", frame),
        Step("check", "text:Open", "visible", save_as="private"),
        Step("wait", "css:#note", save_as="x" * 301),
        Step("wait", "css:#note", save_as="password=private"),
        *(
            Step("check", "text:Open", value)
            for value in (
                "unpressed",
                "count=-1",
                "count=1.0",
                "count=١",
                "count=1000000000",
                "text= ",
                "text=" + "x" * 301,
                "text=password=private",
            )
        ),
    ):
        result = await app.act([Step("click", "text:Open"), bad])
        assert result.steps_completed == 0 and result.error and "private" not in str(result), bad
        assert not result.screenshot_path and result.check_failed is msgspec.UNSET
    assert not await app.page.locator("dialog").is_visible()
    await app.page.set_content('<button title="A,,B">Open</button>')
    assert (await app.act([Step("wait", """css:button[title="A,,B"]:has-text('Open')""")])).ok


async def test_snapshots_actions_and_storage(app: Harness) -> None:
    result = await app.act(
        [
            HOME,
            Step("fill", "css:#note", "example"),
            Step("select", "css:#region", "B"),
            Step("press", "css:#region", "Tab"),
            Step("wait", "text:Sample"),
        ],
        screenshot=True,
    )
    assert result.ok and result.steps_completed == 5 and result.screenshot_path
    snapshot = await app.snapshot()
    assert "hidden" not in snapshot and "example" not in snapshot
    assert snapshot.count("</untrusted_evidence>") == 1
    inside = await app.snapshot(ref(snapshot, "button Open"))
    assert "Open" in inside and "Submit" not in inside
    assert not (await app.act([Step("wait", "testid:v1", scope="f1")])).ok
    frame = frame_scopes(await app.snapshot())[0]
    assert (await app.act([Step("wait", "testid:v1", scope=frame)])).ok
    result = await app.act([Step("eval", value="({password:'hidden', choice:region.value})")])
    assert "hidden" not in result.eval_results[0] and '"B"' in result.eval_results[0]
    await app.act([Step("goto", "/long")])
    with pytest.raises(ValueError, match="Stale reference"):
        await app.snapshot(ref(snapshot, "button Open"))
    output = await app.snapshot()
    assert len(output.splitlines()[2:-1]) == 55 and "pass scope=" not in output
    assert "main Choices" in output.splitlines()[2] and "next=" in output
    assert len((await app.snapshot(max_lines=3)).splitlines()[2:-1]) == 3


async def test_readiness_before_dependent_action(app: Harness) -> None:
    missing = await app.act([Step("goto", "/missing")])
    assert missing.ok and missing.evidence and missing.evidence["http"] == 1
    assert (await app.act([Step("goto", "/shell")])).ok
    page = app.page
    status = page.get_by_role("status")
    assert await status.inner_text() == "No access"
    marker = Step("wait", "text:Workspace ready")
    page.set_default_timeout(150)
    for label in ("No access", "Page unavailable"):
        await status.evaluate("(el,label)=>el.textContent=label", label)
        blocked = await app.act([marker, Step("click", "text:Open")])
        assert not blocked.ok and blocked.steps_completed == 0
        assert await page.evaluate("hits") == 0
    page.set_default_timeout(4000)
    await page.evaluate("""() => setTimeout(() => {
        document.querySelector('p').textContent='Workspace ready';
        const frame = document.createElement('iframe');
        frame.src='/frame/1';
        document.body.append(frame);
    }, 50)""")
    assert (await app.act([marker])).ok
    await page.frame_locator("iframe").frame_locator("iframe").get_by_text("Details").wait_for()
    current = await app.snapshot()
    outer, inner = frame_scopes(current)
    page.set_default_timeout(150)
    denied = await app.act(
        [
            Step("wait", "text:Details", scope=outer),
            Step("click", "text:Submit", scope=outer),
            Step("eval", value="() => 42", scope=outer),
        ]
    )
    assert not denied.ok and denied.steps_completed == 0 and not denied.eval_results
    assert await page.frame_locator("iframe").locator("#save").get_attribute("title") is None
    page.set_default_timeout(4000)
    stale = await app.snapshot(scope=outer)
    assert "Details" in stale
    assert not (await app.act([Step("eval", value="() => []", scope=inner)])).ok
    (inner,) = frame_scopes(stale)
    for selector in ("css:button[data-testid]", "role:button:Details", "testid:deep", "text:Details"):
        assert (await app.act([Step("wait", selector, scope=inner)])).ok
    assert (await app.act([marker, Step("click", "text:Open")])).ok
    assert await page.evaluate("hits") == 1


@pytest.mark.parametrize("op", ["check", "wait"])
async def test_checkpoint_shows_the_whole_nested_comparison(
    app: Harness, op: Literal["check", "wait"]
) -> None:
    assert (await app.act([HOME])).ok
    page = app.page
    await page.set_viewport_size({"width": 1280, "height": 720})
    await page.set_content("""
        <header style="position:sticky;top:0;height:96px;background:black"></header>
        <iframe width=1100 height=420 style="margin-block:1000px"></iframe>
    """)
    outer = page.frame_locator("iframe")
    await outer.locator("body").evaluate("""el => el.innerHTML =
        '<iframe width=800 height=260 style="margin-block:600px"></iframe>'""")
    inner = outer.frame_locator("iframe")
    await inner.locator("body").evaluate("""el => el.innerHTML = `
        <header style="position:sticky;top:0;height:32px;background:red"></header>
        <div role="table" aria-label="Comparison"
            style="margin-block:500px;background:lime;width:640px;height:180px">
            <input value="private" style="width:120px;height:24px;box-sizing:border-box;border-radius:0">
        </div>`""")
    _, scope = frame_scopes(await app.snapshot())
    target = Step(op, "role:table:Comparison", "visible" if op == "check" else msgspec.UNSET, scope)
    result = await app.act([target], screenshot=True)
    assert result.ok and result.screenshot_path
    image = base64.b64encode(Path(result.screenshot_path).read_bytes()).decode()
    pixels = await page.evaluate(
        """async png => {
        const img = new Image();
        img.src = 'data:image/png;base64,' + png;
        await img.decode();
        const canvas = document.createElement('canvas');
        canvas.width = img.width; canvas.height = img.height;
        const ctx = canvas.getContext('2d');
        ctx.drawImage(img, 0, 0);
        const {data} = ctx.getImageData(0,0,img.width,img.height);
        let lime = 0, masked = 0;
        for(let i = 0; i < data.length; i += 4) {
            if(data[i] === 0 && data[i+1] === 255 && data[i+2] === 0) lime++;
            if(data[i] === 255 && data[i+1] === 0 && data[i+2] === 255) masked++;
        }
        return [lime, masked];
    }""",
        image,
    )
    assert pixels == [640 * 180 - 120 * 24, 0]

    await page.evaluate("""document.body.insertAdjacentHTML('beforeend',
        '<div style="position:fixed;inset:0 0 50% 0;background:red"></div>')""")
    blocked = await app.act([target], screenshot=True)
    assert not blocked.ok and blocked.screenshot_path and "obscured" in str(blocked.error)
    assert blocked.check_failed is msgspec.UNSET


async def test_checkpoint_cannot_skip_deep_ancestors(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.evaluate("""() => {
        let body = document.body
        for (let depth=0; depth<10; depth++) {
            body.innerHTML = '<iframe></iframe>'
            body.style.margin = '0'
            body = body.firstChild.contentDocument.body
        }
        body.innerHTML = '<button>Deep</button>'
    }""")
    page = nav.ensure_page(app.conn, "/items/:id")
    chain = " >> ".join(["iframe"] * 10)
    nav.upsert_locator(app.conn, SavedLocator(page, "deep", chain, aria_role="button", aria_name="Deep"))
    result = await app.act([Step("check", "deep", "visible")], screenshot=True)
    assert not result.ok and result.screenshot_path and "obscured" in str(result.error)


@pytest.mark.parametrize(
    "scenario", ["mixed", "complete", "partial", "other-record", "other-revision", "other-build"]
)
async def test_oversized_comparison_needs_two_read_only_checkpoints(
    app: Harness, scenario: str, capsys: pytest.CaptureFixture[str]
) -> None:
    from dokimos.core.build import running_build
    from dokimos.surface.cli import main
    from test_report import issue, record, start

    mixed = scenario == "mixed"
    run = "crop-" + scenario
    expected = "First and last rows visible"
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <button onclick="runs++;comparison.hidden=false">Compare</button>
        <main hidden id="comparison" style="height:1600px">
            <table><tr><td>First row</td></tr><tr><td style="padding-top:1500px">
                <span>Last row</span></td></tr></table>
        </main>
        <script>let runs = 0</script>
    """)
    trigger = Step("click", "text:Compare")
    if not mixed:
        assert (await app.act([trigger])).ok
    assert record(start(), run) == 0
    token = issue(capsys, run=run, expected=expected)
    steps = [Step("check", "css:main", "visible")]
    whole = await app.act([trigger, *steps] if mixed else steps, run_id=token, screenshot=True)
    assert not whole.ok and whole.screenshot_path and "cropped" in str(whole.error)
    batch = dict(kind="batch", case="C0", revision="abc", record="item1")
    assert record(batch | dict(attempt=1), run) == 1
    if mixed:
        assert "Record locked" in capsys.readouterr().err and await app.page.evaluate("runs") == 1
        return
    token = issue(capsys, attempt=2, run=run, expected=expected)
    views: set[bytes] = set()
    labels = ("First row",) if scenario == "partial" else ("First row", "Last row")
    for label in labels:
        if views:
            if scenario == "other-record":
                batch["record"] = "item2"
                assert record(batch | dict(attempt=2), run) == 1
                assert "Record alias" in capsys.readouterr().err
                old = Path(".dokimos/runs", run, "report.jsonl")
                old.write_text(old.read_text().replace(',"scoped":true', ""))
            if scenario == "other-revision":
                batch["revision"] = "def"
            if scenario == "other-build":
                prior = Path(".dokimos/runs", run, "report.jsonl")
                prior.write_text(prior.read_text().replace(running_build(), "0" * 64))
            assert record(batch | dict(attempt=2), run) == 0
            token = capsys.readouterr().out.strip()
        result = await app.act([Step("check", f"text:{label}", "visible")], run_id=token, screenshot=True)
        assert result.ok and result.screenshot_path
        views.add(Path(result.screenshot_path).read_bytes())
    assert len(views) == len(labels) and await app.page.evaluate("runs") == 1
    claim = dict(
        kind="assessment",
        case="C0",
        attempt=2,
        batch=token,
        actual=", ".join(labels),
        decisive=scenario != "partial",
        conclusion="match",
    )
    assert record(claim, run) == 0
    assert main(argv=["report", run]) == 0
    report = capsys.readouterr().out
    assert '"error":"cropped"' in report and "Uncertain action" not in report
    assert ("## C0 PASS" if scenario == "complete" else "## C0 BLOCKED") in report
    if scenario == "other-record":
        legacy = Path(".dokimos/runs", run, "report.jsonl")
        legacy.write_text(legacy.read_text().replace(',"require_same_record":true', ""))
        assert main(argv=["report", run]) == 0
        assert "## C0 PASS" in capsys.readouterr().out


async def test_original_screenshots_and_private_snapshot_values(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    page = app.page
    await page.set_content("""
        <style>body {margin:0} input,div,iframe,select{display:block;width:180px;height:36px}</style>
        <input type="date" value="2026-01-01">
        <input type="search" value="North">
        <input type="password" value="masked-sentinel">
        <div role="combobox" autocomplete="on" aria-expanded="false"></div>
        <div contenteditable></div>
        <iframe srcdoc="<input value='nested-sentinel'>"></iframe>
        <select aria-label="Region"><option>North</option><option selected>West</option></select>
    """)
    await page.frame_locator("iframe").locator("input").wait_for()
    tree = await app.snapshot()
    assert "masked-sentinel" not in tree and "nested-sentinel" not in tree
    assert "West" in tree and "[selected=True]" in tree
    result = await app.act([Step("wait", "css:select")], screenshot=True)
    assert result.ok and result.screenshot_path and "sentinel" not in str(result)
    original = await page.screenshot()
    assert Path(result.screenshot_path).read_bytes() == original
    failure = await app.act([Step("wait", "css:input")])
    assert not failure.ok and failure.screenshot_path and "sentinel" not in str(failure)
    assert Path(failure.screenshot_path).read_bytes() == original


async def test_validation_cannot_prove_retention(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <input aria-label="Duration" type=number onblur="check(this)">
        <input aria-label="Date" type=date onblur="this.value='2027-02-03'">
        <div role="textbox" aria-label="Units" contenteditable></div>
        <input type=checkbox checked aria-label="Calendar">
        <p>Checked</p><output></output>
        <script>
        function check(el) {
          if (window.replaceInput) el.value=7;
          window.retained=el.value==='0';
          document.querySelector('p').textContent='Checked';
        }
        </script>
    """)
    evidence = []
    for replace in (False, True):
        await app.page.evaluate("flag=>window.replaceInput=flag", replace)
        result = await app.act(
            [
                Step("fill", "css:[type=number]", "0"),
                Step("press", "css:[type=number]", "Tab"),
                Step("fill", "css:[type=date]", "2026-01-01"),
                Step("press", "css:[type=date]", "Tab"),
            ],
            screenshot=True,
        )
        assert result.ok and result.screenshot_path and not result.eval_results
        assert await app.page.evaluate("retained") is not replace  # Fixture oracle only.
        tree = re.sub(r"(?m)^( *)(?:f\d+)?e\d+", r"\1ref", (await app.snapshot()).partition("\n")[2])
        assert "Checked" in tree and "Calendar [checked=True]" in tree
        assert not re.search(r"202[67]|\b[07]\b", tree)
        evidence.append((tree, result.evidence))
    assert evidence[0] == evidence[1]
    await app.page.evaluate("document.querySelector('output').textContent='Duration preview: 7'")
    assert "Duration preview: 7" in await app.snapshot()


async def test_matching_labels_do_not_identify_the_edited_field(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(
        """<iframe name="shell" srcdoc="<iframe name='left'></iframe><iframe name='right'></iframe>">
        </iframe>"""
    )
    left, right = app.page.frame(name="left"), app.page.frame(name="right")
    assert left and right
    for frame in (left, right):
        await frame.set_content("""
            <input type=number aria-label="Duration" oninput="writes++" onblur="finish(this)">
            <output>Idle</output>
            <script>
              let writes=0, blurs=0;
              function finish(field) {
                blurs++;
                const marker=document.querySelector('output');
                marker.textContent='Busy';
                requestAnimationFrame(() => {
                  if (window.name==='right') field.value='8071029';
                  marker.textContent='Ready';
                });
              }
            </script>""")
    tree = await app.snapshot()
    assert "Cached (effects unknown):" not in tree
    targets = re.findall(r"(s\d+:f\d+e\d+) spinbutton Duration", long_refs(tree))
    assert len(targets) == 2 and targets[0] != targets[1]
    result = await app.act([Step("fill", targets[1], "8050321")])
    assert result.ok and result.steps_completed == 1 and not result.eval_results
    # Only the disposable fixture observes the value after the focus change.
    await right.locator("input").blur()
    await right.get_by_text("Ready").wait_for()
    state = "[writes, blurs, document.querySelector('input').value]"
    assert await left.evaluate(state) == [0, 0, ""]
    assert await right.evaluate(state) == [1, 1, "8071029"]
    evidence = await app.snapshot()
    assert "Ready" in evidence
    assert all(value not in evidence + str(result) for value in ("8050321", "8071029"))


type Capture = tuple[AsyncMock, Callable[..., Awaitable[bytes]]]


@pytest.fixture
def capture_hook(app: Harness, monkeypatch: pytest.MonkeyPatch) -> Capture:
    screenshot = app.page.screenshot
    capture = AsyncMock(wraps=screenshot)
    monkeypatch.setattr(app.page, "screenshot", capture)
    return capture, screenshot


async def test_errors_during_a_late_401_check_stay_with_their_batch(
    app: Harness, capture_hook: Capture, capsys: pytest.CaptureFixture[str]
) -> None:
    from test_report import issue, record, start

    assert (await app.act([HOME])).ok
    page, (capture, screenshot) = app.page, capture_hook

    async def reject_during_capture(**kwargs: Any) -> bytes:
        await page.evaluate("fetch('/401').then(() => null)")
        return await screenshot(**kwargs)

    async def fail_during_check(route: Route) -> None:
        if route.request.frame.page != page:
            await page.evaluate("console.error('Selection failed')")
        await route.fallback()

    capture.side_effect = reject_during_capture
    await page.context.route(app.cfg.app.base_url + "/", fail_during_check)
    assert record(start(), "late") == 0
    token = issue(capsys, run="late")
    try:
        stopped = await app.act([Step("wait", "css:h1")], run_id=token, screenshot=True)
    finally:
        await page.context.unroute(app.cfg.app.base_url + "/")
    assert not stopped.ok and "HTTP 401 interrupted" in str(stopped.error)
    saved = Path(".dokimos/runs/late/report.jsonl").read_text()
    rows = msgspec.json.decode(saved.splitlines()[-1])[1]["diagnostics"]
    first, last = rows[0], rows[-1]
    assert (first["kind"], first["phase"]) == ("http", "evidence after 1 completed steps")
    assert (last["kind"], last["phase"]) == ("unassigned_console", "background")


async def test_capture_once_at_batch_end(app: Harness, capture_hook: Capture) -> None:
    assert (await app.act([HOME])).ok
    capture, screenshot = capture_hook
    folder = Path(".dokimos/runs/captures")
    ready = Step("wait", "text:Sample")
    for requested in (False, True):
        for fail in (False, True):
            steps = [ready, Step("wait", "missing_intent") if fail else ready]
            result = await app.act(steps, run_id="captures", screenshot=requested)
            assert result.ok is not fail and not result.cache and not result.healed_locators
            assert result.steps_completed == (1 if fail else 2)
            assert bool(result.screenshot_path) == (fail or requested)
            if result.screenshot_path:
                assert Path(result.screenshot_path).is_file()
    assert capture.await_count == len(list(folder.glob("*.png"))) == 3
    rejected = await app.act([Step("wait")], screenshot=True)
    assert not rejected.screenshot_path and capture.await_count == 3
    capture.side_effect = OSError("private")
    missing = await app.act([ready], screenshot=True)
    assert not missing.ok and not missing.screenshot_path and capture.await_count == 4
    assert "private" not in str(missing)

    async def obscure(**kwargs: Any) -> bytes:
        await app.page.evaluate("""() => {
            const heading = document.querySelector('h1');
            heading.style.opacity = heading.style.opacity === "0" ? "1" : "0";
        }""")
        return await screenshot(**kwargs)

    capture.side_effect = obscure
    await app.page.set_content("""
        <button onclick="writes++;document.querySelector('h1').hidden=false">Save</button>
        <h1 hidden>Sample</h1>
        <script>let writes = 0;</script>""")
    moved = await app.act([Step("click", "text:Save"), ready], screenshot=True)
    assert not moved.ok and moved.screenshot_path and "obscured" in str(moved.error)
    assert capture.await_count == 5 and await app.page.evaluate("writes") == 1
    uncovered = await app.act([ready], screenshot=True)
    assert not uncovered.ok and uncovered.screenshot_path and "obscured" in str(uncovered.error)


async def test_document_trigger_is_not_content_evidence(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    page = app.page
    pdf = base64.b64encode(await page.pdf()).decode()
    await page.set_content("""
        <button onclick="previews++;window.open(asset)">Preview</button>
        <a download="sample.pdf" onclick="exports++">Export</a>
        <script>let previews=0,exports=0</script>
    """)
    await page.evaluate(
        """data => {
        const bytes = Uint8Array.from(atob(data), c=>c.charCodeAt(0));
        window.asset = URL.createObjectURL(new Blob([bytes], {type:'application/pdf'}));
        document.querySelector('a').href = asset;
    }""",
        pdf,
    )
    assert (await app.act([Step("wait", "text:Preview")])).ok
    blocked = await app.act([Step("wait", "missing_intent"), Step("click", "text:Preview")])
    assert blocked.evidence and "popup" not in blocked.evidence and not blocked.steps_completed
    async with page.expect_download() as download:
        export = await app.act([Step("click", "text:Export")])
    assert await (await download.value).failure() is None
    assert export.ok and export.evidence and export.evidence["download"] == 1
    assert "popup" not in export.evidence and not list(Path(".").rglob("*.pdf"))
    async with page.expect_popup() as popup:
        preview = await app.act([Step("click", "text:Preview"), Step("click", "text:Export")])
    child = await popup.value
    assert child.url.startswith("blob:") and not child.is_closed()
    assert not preview.ok and preview.evidence and preview.evidence["popup"] == 1
    assert preview.evidence["popup_blob_seen"] == 1
    assert "Document unverified" in str(preview.error) and "Never replay" in str(preview.error)
    assert "download" not in preview.evidence and not preview.errors_observed
    assert "approved reset" in str(preview.error)
    assert await page.evaluate("[previews, exports]") == [1, 1]
    for result in (preview, export):
        assert result.steps_completed == 1 and not result.eval_results
        assert "blob:" not in str(result) and "sample.pdf" not in str(result)
    with pytest.raises(ValueError, match="Popup"):
        await app.snapshot()
    refused = await app.act([HOME])
    assert refused.steps_completed == 0 and not refused.evidence and not child.is_closed()
    await app.reset(False)
    assert child.is_closed() and (await app.act([HOME])).ok


async def test_same_frame_download_can_be_unrelated_to_click(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    page = app.page
    await page.set_content("<p>Sample report</p>")
    pdf = base64.b64encode(await page.pdf()).decode()
    await page.set_content("""
        <button onclick="if (enabled) generate('button')">Export</button>
        <script>
          function generate(source) {
            window.originator=source;
            const link=document.createElement('a');
            link.href=URL.createObjectURL(new Blob([bytes], {type:'application/pdf'}));
            link.download='report.pdf';
            link.click();
          }
        </script>""")
    await page.evaluate("data=>{window.bytes=Uint8Array.from(atob(data), c=>c.charCodeAt(0))}", pdf)

    async def observe(source: str) -> dict[str, int]:
        await page.evaluate("flag=>window.enabled=flag", source == "button")
        # Deliver the unrelated event inside the batch, independently of browser timing.
        async with page.expect_download() as event:

            async def during_batch(monitor: Monitor) -> None:
                if source == "background":
                    await page.evaluate("generate('background')")
                await event.value
                await monitor.settle()

            app.settle_hook = during_batch
            result = await app.act([Step("click", "text:Export")])
        download = await event.value
        assert download.page is page and await download.failure() is None
        assert await page.evaluate("originator") == source
        assert result.ok and result.steps_completed == 1 and result.evidence
        assert result.evidence["download"] == 1 and "report.pdf" not in str(result)
        assert "blob:" not in str(result) and not result.eval_results
        return result.evidence

    triggered = await observe("button")
    unrelated = await observe("background")
    assert triggered == unrelated


async def test_pending_popup_stops_export(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    page = app.page
    await page.set_content("""
        <button onclick="window.open('/slow-preview')">Preview</button>
        <a download="sample.pdf" href="data:application/pdf,example" onclick="exports++">Export</a>
        <script>let exports=0</script>""")
    release = asyncio.Event()

    async def hold_preview(route: Route) -> None:
        await release.wait()
        await route.fulfill(body="preview")

    # Playwright cannot report the popup until its first response arrives.
    await page.context.route("**/slow-preview", hold_preview)
    async with page.expect_popup():
        try:
            result = await app.act([Step("click", "text:Preview"), Step("click", "text:Export")])
        finally:
            release.set()
    assert await page.evaluate("exports") == 0
    assert not result.ok and result.steps_completed == 1 and "Popup" in str(result.error)
    assert result.evidence and "download" not in result.evidence and "popup" not in result.evidence
    blocked = await app.act([HOME])
    assert not blocked.ok and blocked.steps_completed == 0 and blocked.evidence == {"unassigned_popup": 1}


async def test_popup_during_control_lookup_stops_click(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    page = app.page
    await page.set_content('<button onclick="edits++">Edit</button><script>let edits=0</script>')

    async def find_edit(*_: object, **__: object) -> locators.Control:
        async with page.expect_popup():
            await page.evaluate("() => { window.open() }")
        return locators.Control(page.get_by_text("Edit"))

    with patch.object(locators, "control", find_edit):
        result = await app.act([Step("click", "text:Edit")])
    assert await page.evaluate("edits") == 0
    assert not result.ok and result.steps_completed == 0 and result.evidence and result.evidence["popup"] == 1


async def test_delayed_preview_stops_the_next_action(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    page = app.page
    await page.set_content("""
        <button onclick="ready.then(() => window.open('/viewer'))">Preview</button>
        <button onclick="edits++">Edit</button>
        <script>let edits=0; const ready=new Promise(resolve => window.finish=resolve)</script>""")
    requested = await app.act([Step("click", "text:Preview")])
    assert requested.ok and requested.evidence and "popup" not in requested.evidence
    async with page.expect_popup():
        await page.evaluate("finish()")
    blocked = await app.act([Step("click", "text:Edit")])
    assert not blocked.ok and blocked.steps_completed == 0 and await page.evaluate("edits") == 0
    assert blocked.evidence == {"unassigned_popup": 1} and "/viewer" not in str(blocked)
    assert "popup" not in requested.evidence
    assert "unassigned_" not in await app.reset(False)


async def test_popup_reset_saved_profile(app: Harness) -> None:
    with auth.profile(app.cfg, True):
        pass
    await app.reset(True)
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
      <button onclick="document.querySelector('a').click();window.open('about:blank')">Both</button>
      <a download="private.pdf" href="data:text/plain,fixture">Other</a>
    """)
    async with app.page.expect_popup(), app.page.expect_download():
        result = await app.act([Step("click", "text:Both")])
    assert result.evidence and result.evidence["popup"] == result.evidence["download"] == 1
    assert "popup_blob_seen" not in result.evidence
    assert "private.pdf" not in str(result) and len(app.page.context.pages) == 2
    old_context = app.page.context
    assert "unassigned_" not in await app.reset(True)
    assert not old_context.pages
    assert app.page.context.pages == [app.page] and app.page.url == "about:blank"
    assert await app.snapshot()
    assert (await app.act([HOME, Step("wait", "text:Sample")])).ok


async def test_page_state(app: Harness) -> None:
    assert Browser(app.browser.database, driver=app.driver).info().page == "none"
    assert app.browser.info().page == "blank"
    await app.page.goto(app.cfg.app.base_url)
    await app.page.goto("about:blank")
    assert app.browser.info().page == "open"
    assert (await app.act([HOME])).ok and app.browser.info().page == "open"
    await app.reset(False)
    assert (await app.act([Step("eval", value="document.write('<input value=draft>')")])).ok
    assert app.page.url == "about:blank" and app.browser.info().page == "open"
    await app.reset(False)
    async with app.page.expect_popup():
        await app.page.evaluate("window.open('about:blank')")
    assert app.page.url == "about:blank" and app.browser.info().page == "open"
    await app.reset(False)
    expired = await app.act([HOME, Step("eval", value="fetch('/401').then(r => r.status)")])
    assert not expired.ok and not expired.auth_expired and app.is_open
    await app.reset(False)
    assert app.browser.info().page == "blank"


async def test_extra_page_does_not_wait_for_popup() -> None:
    ctx_handlers: dict[str, Callable[..., Any]] = {}
    cdp_handlers: dict[str, Callable[..., Any]] = {}

    class FakeCdp:
        def on(self, event: str, fn: Callable[..., Any]) -> None:
            cdp_handlers[event] = fn

        async def send(self, *_: object) -> None:
            pass

        def remove_listener(self, *_: object) -> None:
            pass

    class Context:
        pages = [object()]

        def on(self, event: str, fn: Callable[..., Any]) -> None:
            ctx_handlers[event] = fn

        def remove_listener(self, *_: object) -> None:
            pass

        async def new_cdp_session(self, *_: object) -> FakeCdp:
            return FakeCdp()

    class FakePage:
        context = Context()

        def on(self, *_: object) -> None:
            pass

        def remove_listener(self, *_: object) -> None:
            pass

    page = cast(Any, FakePage())
    monitor = Monitor(page, App("https://app.example.test"), testing=True)
    try:
        ctx_handlers["page"](None)
        assert monitor.stopped
        started = time.monotonic()
        await monitor.settle()
        assert time.monotonic() - started < 0.5
        await monitor.watch_windows(page)
        cdp_handlers["Page.windowOpen"](None)
        waiting = asyncio.create_task(monitor.settle())
        await asyncio.sleep(0.08)
        assert not waiting.done()
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
    finally:
        monitor.close()


async def test_busy_route_memory_does_not_fail_action(app: Harness) -> None:
    assert (await app.act([Step("goto", "/shell")])).ok
    with closing(db.connect(app.browser.database)) as other:
        other.execute("BEGIN IMMEDIATE")
        try:
            started = time.monotonic()
            result = await app.act([Step("goto", "/items/299")])
            assert result.ok and time.monotonic() - started < 2
        finally:
            other.execute("ROLLBACK")
    assert (await app.act([Step("wait", "css:h1")])).ok
    samples = nav.list_route_samples(app.conn, "/items/:id")
    assert any(sample.endswith("/items/299") for sample in samples)


async def test_idle_errors_stay_outside_the_next_case(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    events = "console.error('idle'); reportError(new Error('idle')); alert('private')"
    await app.page.evaluate(events)
    await app.snapshot()
    result = await app.act([Step("wait", "css:h1")])
    assert result.ok and result.evidence
    assert {k: v for k, v in result.evidence.items() if v} == {
        "unassigned_console": 1,
        "unassigned_page": 1,
        "unassigned_dialog": 1,
    }
    assert result.evidence["console"] == result.evidence["page"] == 0
    assert not result.errors_observed
    quiet = await app.act([Step("wait", "css:h1")])
    assert quiet.ok and quiet.evidence and not any(quiet.evidence.values()) and not quiet.errors_observed

    receipts = set()
    for _ in range(2):
        await app.page.evaluate(events)
        summary = await app.reset(False)
        assert summary.endswith("\nunassigned_console=1 unassigned_dialog=1 unassigned_page=1")
        receipt = re.search(r"reset_id=([0-9a-f]{16})\n", summary)
        assert receipt
        receipts.add(receipt[1])
    assert len(receipts) == 2
    empty = await app.reset(False)
    assert "unassigned_" not in empty and "reset_id" not in empty


@pytest.mark.parametrize("hold", ["document", "script", "async", "timeout", "poll"])
async def test_child_startup_stays_with_navigation(
    app: Harness, hold: str, capsys: pytest.CaptureFixture[str]
) -> None:
    from dokimos.surface.cli import main
    from test_report import issue, record, start

    run = "child-start-" + hold
    assert record(start(), run) == 0
    assert (await app.act([HOME], run_id=issue(capsys, run=run))).ok
    entered, release = asyncio.Event(), asyncio.Event()

    async def child(route: Route) -> None:
        if hold == "document":
            entered.set()
            await release.wait()
        mode = "async" if hold == "async" else "defer"
        await route.fulfill(content_type="text/html", body=f'<script {mode} src="/boot.js"></script>')

    async def boot(route: Route) -> None:
        entered.set()
        await release.wait()
        code = "" if hold == "poll" else "fetch('/graphql/boot')"
        await route.fulfill(content_type="text/javascript", body=code)

    errors = hold == "script"
    body = {"errors": [{"message": "private"}]} if errors else {"data": {"ready": True}}
    await app.page.route("**/frame/2", child)
    await app.page.route("**/boot.js", boot)
    await app.page.route("**/graphql/boot", lambda route: route.fulfill(json=body))
    batch = dict(
        kind="batch", case="C0", attempt=1, revision="abc", record="item1", graphql_required=hold == "poll"
    )
    assert record(batch, run) == 0
    token = capsys.readouterr().out.strip()
    task = asyncio.create_task(app.act([Step("goto", "/items/2")], run_id=token, screenshot=True))
    try:
        await asyncio.wait_for(entered.wait(), 4)
        if hold != "timeout":
            await asyncio.wait({task}, timeout=0.15)
            if hold == "poll":
                await app.page.evaluate("fetch('/graphql/boot')")
            release.set()
        opening = await asyncio.wait_for(task, 5)
    finally:
        release.set()
    assert opening.ok and opening.evidence
    claim = dict(kind="assessment", case="C0", attempt=1, batch=token, actual="Open visible")
    if hold == "timeout":
        assert opening.evidence["frame_load_incomplete"]
        claim["explanation"] = "Unrelated"
    else:
        assert opening.evidence["graphql_checked"] == opening.evidence["graphql_during_load"] == 1
        assert opening.evidence["graphql_errors"] == int(errors)
        assert "private" not in str(opening.errors_observed)
    assert record(claim | dict(conclusion="match", decisive=True), run) == 0
    assert main(argv=["report", run]) == 0
    assert ("## C0 PASS" if hold in ("document", "async") else "## C0 BLOCKED") in capsys.readouterr().out
    if hold == "timeout":
        return
    await app.page.evaluate("fetch('/graphql/boot')")
    other = await app.act([Step("check", "text:Open", "visible")])
    assert other.evidence and other.evidence["unassigned_graphql"] == 1
    assert other.evidence["graphql_checked"] == 0


async def test_between_batch_events(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
      <a download="private.pdf" href="data:text/plain,fixture">Download</a>
      <button onclick="window.open('about:blank').close()">Flash</button>""")
    async with app.page.expect_download():
        await app.page.locator("a").click()
    assert "Download" in await app.snapshot()
    delivered = await app.act([Step("wait", "text:Download")])
    assert delivered.evidence and delivered.evidence["unassigned_download"] == 1
    assert "download" not in delivered.evidence
    async with app.page.expect_popup() as opened:
        await app.page.locator("button").click()
    child = await opened.value
    if not child.is_closed():
        await child.wait_for_event("close", timeout=2000)
    with pytest.raises(ValueError, match="Popup"):
        await app.snapshot()
    result = await app.act([HOME])
    assert result.evidence == {"unassigned_popup": 1} and result.steps_completed == 0
    assert (await app.act([HOME])).evidence is None
    assert "unassigned_" not in await app.reset(False)
    await app.page.context.new_page()
    extra = await app.act([HOME])
    assert not extra.ok and not extra.evidence


async def test_pending_reset_summary(app: Harness) -> None:
    from dokimos.surface import build_info, mcp_server

    fail = False

    def read_cfg() -> WorkspaceConfig:
        if fail:
            raise ValueError("private")
        return app.cfg

    opened_ctx: list[BrowserContext] = []

    @asynccontextmanager
    async def track_ctx(
        c: WorkspaceConfig, path: Path | str, headless: bool
    ) -> AsyncIterator[BrowserContext]:
        async with async_playwright() as pw:
            async with await pw.chromium.launch_persistent_context(
                path, **auth.launch_options(c, headless=headless)
            ) as ctx:
                opened_ctx.append(ctx)
                try:
                    yield ctx
                finally:
                    opened_ctx.clear()

    driver = Browser(
        Path(".dokimos/state.db"),
        build_info(),
        load_cfg=read_cfg,
        driver=auth.BrowserDriver(open_context=track_ctx),
    )
    server = mcp_server.Server(Path("unused"), browser=driver)
    try:
        assert not (await server.call(Reset(False)))["isError"]
        assert not (await server.call(Act([HOME])))["isError"]
        assert opened_ctx
        page = opened_ctx[0].pages[0]
        await page.evaluate("fetch('/graphql').then(r=>r.json())")
        await page.set_content('<a download="hidden" href="data:text/plain,private">File</a>')
        async with page.expect_download():
            await page.locator("a").click()
        async with page.expect_popup():
            await page.evaluate("() => {window.open('about:blank')}")

        fail = True
        assert "config.toml" in str(await server.call(Reset(False)))
        assert "config.toml" in str(await server.call(Snapshot()))
        assert not opened_ctx
        fail = False
        assert "config.toml" in str(await server.call(Snapshot()))
        reply = await server.call(Reset(False))
        assert not reply["isError"]
        body, usage = reply["content"][0]["text"].rsplit("\n", 1)
        assert body.startswith(server.build) and usage.startswith(f"usage bytes={len(body.encode())} ms=")
        assert body.endswith("\nunassigned_download=1 unassigned_graphql=1 unassigned_popup=1")
        assert "unassigned_" not in str(await server.call(Reset(False)))
    finally:
        await driver.close()


async def test_late_popup_blobs_count_windows_once(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    page = app.page
    asset = await page.evaluate("URL.createObjectURL(new Blob(['private'], {type:'text/html'}))")
    await page.set_content('<button onclick="window.open()">Report</button>')
    async with page.expect_popup() as first:
        result = await app.act([Step("click", "text:Report"), HOME])
    child = await first.value
    assert result.steps_completed == 1 and not result.ok
    assert result.evidence and result.evidence["popup"] == 1 and "popup_blob_seen" not in result.evidence
    await child.set_content(f'<iframe src="{asset}"></iframe>')
    assert child.frames[1].url == asset
    await child.goto(asset)
    await child.reload()
    async with page.expect_popup() as second:
        await page.evaluate("url => { window.open(url) }", asset)
    await (await second.value).close()
    with pytest.raises(ValueError, match="Popup"):
        await app.snapshot()
    refused = await app.act([HOME])
    assert refused.evidence == {"unassigned_popup": 1, "unassigned_popup_blob_seen": 2}
    assert asset not in str(refused) and not (await app.act([HOME])).evidence
    assert "unassigned_" not in await app.reset(False)


async def test_popup_stop_survives_opener_close(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    page = app.page
    await page.set_content('<button onclick="window.open()">Open</button>')

    async def close_opener(_: Monitor) -> None:
        await page.close()

    app.settle_hook = close_opener
    result = await app.act([Step("click", "text:Open"), HOME])
    assert not result.ok and result.error and "Popup" in result.error and not app.is_open
    assert result.evidence and result.evidence["popup"] == 1
    with pytest.raises(ValueError, match="Popup"):
        await app.snapshot()
    blocked = await app.act([HOME])
    assert blocked.error == result.error and not blocked.auth_expired and not app.is_open
    await app.reset(False)
    assert (await app.act([HOME])).ok


async def test_blob_pending_until_successful_reset(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    async with app.page.expect_popup() as opened:
        await app.page.evaluate("() => {window.open()}")
    child = await opened.value
    await child.goto(await app.page.evaluate("URL.createObjectURL(new Blob(['text'], {type:'text/plain'}))"))
    with auth.profile(app.cfg, True), pytest.raises(ValueError, match="BUSY"):
        await app.reset()
    with pytest.raises(ValueError, match="Reset failed"):
        await app.snapshot()
    with pytest.raises(ValueError, match="Reset failed"):
        await app.act([HOME])
    assert not app.is_open
    assert (await app.reset(False)).endswith("\nunassigned_popup=1 unassigned_popup_blob_seen=1")
    assert "unassigned_" not in await app.reset(False)


async def test_document_window_boundaries(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    page = app.page
    await page.set_content(
        '<input id="note"><a id="dl" download="sample.pdf" href="data:text/plain,fixture">File</a>'
    )
    async with page.expect_download():
        await page.locator("#dl").click()
    rejected = await app.act([Step("wait")])
    assert rejected.evidence == {"unassigned_download": 1}

    async def late_event(monitor: Monitor) -> None:
        await monitor.settle()
        async with page.expect_download():
            await page.evaluate("document.getElementById('dl').click()")

    app.settle_hook = late_event
    unrelated = await app.act([Step("fill", "css:#note", "test")])
    assert unrelated.evidence and unrelated.evidence["download"] == 1
    assert "unassigned_download" not in unrelated.evidence
    quiet = await app.act([Step("wait", "css:#note")])
    assert quiet.evidence and len(quiet.evidence) == 6 and not any(quiet.evidence.values())


@pytest_asyncio.fixture(loop_scope="module")
async def verified_profile(app: Harness) -> None:
    # Mirror setup's live check without relying on another test having opened the profile.
    with auth.profile(app.cfg, True) as path:
        assert await auth.check_session(app.cfg, path) == "VALID"


async def reopen(app: Harness, page: Step, checkpoint: str) -> None:
    before = app.page if app.is_open else None
    start = time.perf_counter()
    await app.reset()
    opened = time.perf_counter()
    assert before is None or before.is_closed()
    assert app.page.context.pages == [app.page]
    assert app.page.url == "about:blank"
    result = await app.act([page])
    expected_origin = app.page.url.startswith(app.cfg.app.base_url + "/")
    record(
        checkpoint,
        reset_s=opened - start,
        navigation_s=time.perf_counter() - opened,
        previous_closed=before is None or before.is_closed(),
        pages=len(app.page.context.pages),
        navigation_ok=result.ok,
        expected_origin=expected_origin,
        expired=result.auth_expired,
    )
    assert result.ok
    assert expected_origin


async def test_local_401_preserves_tab_and_failure_evidence(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    page = app.page
    result = await app.act([Step("eval", value="fetch('/401').then(() => null)"), HOME])
    assert not result.ok and not result.auth_expired and result.steps_completed == 0
    assert result.error and "Sign-in verified" in result.error
    assert result.evidence and result.evidence["http"] == 1
    assert result.screenshot_path and app.page == page and page.context.pages == [page]
    assert (await app.act([HOME])).ok


async def test_inconclusive_401_blocks_further_actions(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    page = app.page

    async def fail_verification(route: Route) -> None:
        await route.fulfill(status=500, body="unavailable")

    await page.context.route(app.cfg.app.base_url + "/", fail_verification)
    await page.evaluate("fetch('/401').then(() => null)")
    first = await app.act([HOME])
    second = await app.act([HOME])
    assert first.error and "inconclusive" in first.error
    assert second.error == first.error and second.steps_completed == 0
    assert not first.auth_expired and page.context.pages == [page]


@pytest.mark.parametrize(
    ("run", "mode", "recorded"),
    [
        ("read-local-401", "read", "read_interrupted"),
        ("write-local-401", "write", "execution"),
        ("read-unverified-401", "unverified", "safety"),
    ],
)
async def test_recorded_401_unlocks_reads_locks_writes_and_stops_on_unverified(
    app: Harness, capsys: pytest.CaptureFixture[str], run: str, mode: str, recorded: str
) -> None:
    from dokimos.surface.cli import main
    from test_report import issue, record, start

    assert (await app.act([HOME])).ok
    assert record(start(), run) == 0
    token = issue(capsys, run=run)
    if mode == "unverified":
        await app.page.context.route(app.cfg.app.base_url + "/", lambda r: r.fulfill(status=500, body="down"))
    if mode == "write":
        await app.page.set_content("<button onclick=\"fetch('/401')\">Go</button>")
        steps = [Step("click", "role:button:Go")]
    else:
        steps = [Step("goto", "/session")]
    stopped = await app.act(steps, run_id=token)
    assert not stopped.ok and stopped.evidence and stopped.evidence["http"] == 1
    assert main(argv=["report", run]) == 0
    report = capsys.readouterr().out
    assert f'"error":"{recorded}"' in report and "## C0 BLOCKED" in report
    if mode == "read":
        assert "Uncertain action" not in report
        fresh = issue(capsys, attempt=2, run=run)
        with pytest.raises(ValueError, match="read-only Attempt"):
            await app.act([Step("click", "css:h1")], run_id=fresh)
        assert (await app.act([HOME], run_id=fresh, screenshot=True)).ok
    elif mode == "write":
        assert "Uncertain action" in report
    else:
        assert "inconclusive" in str(stopped.error)


async def test_resolve_401_skips_verification_tab_when_already_expired(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    checks: list[str] = []

    async def count_checks(route: Route) -> None:
        checks.append(route.request.url)
        await route.continue_()

    await app.page.context.route(app.cfg.app.base_url + "/", count_checks)
    await app.page.set_content(
        "<button onclick=\"fetch('/401').then(() => location.assign('/redirect'))\">Go</button>"
    )
    result = await app.act([Step("click", "role:button:Go")])
    assert not result.ok and result.auth_expired and not checks


@pytest.mark.parametrize("snapshot", [False, True])
async def test_pending_401_skips_verification_after_window_close(app: Harness, snapshot: bool) -> None:
    assert (await app.act([HOME])).ok
    opened: list[Page] = []
    page = app.page
    page.context.on("page", opened.append)
    await page.evaluate("fetch('/401').then(r => r.status)")
    await page.close()
    if snapshot:
        with pytest.raises(ValueError, match="Window closed. Call browser_reset."):
            await app.snapshot()
    else:
        stopped = await app.act([HOME])
        assert stopped.error == "Window closed. Call browser_reset." and not stopped.current_url
    assert not opened


async def test_expiration_and_reset(app: Harness, verified_profile: None) -> None:
    assert (await app.act([HOME])).ok

    async def reject_verification(route: Route) -> None:
        await route.fulfill(status=401, body="expired")

    await app.page.context.route(app.cfg.app.base_url + "/", reject_verification)
    result = await app.act([Step("eval", value="fetch('/401').then(r => r.status)"), HOME])
    assert result.auth_expired and result.steps_completed == 0 and not result.screenshot_path
    assert result.error and "Temporary" in result.error and "saved" in result.error
    assert "HTTP 401 during step 1" in result.error and "action may have run" in result.error
    assert "auth login" not in result.error
    blocked = await app.act([HOME])
    assert blocked.error == result.error and blocked.auth_expired and blocked.steps_completed == 0
    with pytest.raises(ValueError, match="Temporary"):
        await app.snapshot()
    await app.reset(False)
    result = await app.act([Step("goto", "/redirect")])
    assert result.auth_expired and not result.screenshot_path
    error = str(result.error)
    assert "during step 1, page requested, sign-in interrupted it, no click or form step ran, at " in error
    assert "may have run" not in error and "Never replay" in error
    await app.reset(False)
    mixed = await app.act([HOME, Step("fill", "css:#note", "draft"), Step("goto", "/redirect")])
    assert mixed.auth_expired and "during step 3, action may have run" in str(mixed.error)
    await reopen(app, HOME, "start_saved")
    await app.page.evaluate("localStorage.sample='yes'")
    with pytest.raises(ValueError, match="BUSY"), auth.profile(app.cfg):
        pytest.fail("profile not locked")
    assert not (await app.act([Step("click", "missing_intent")])).ok
    with pytest.raises(ValueError, match="BUSY"), auth.profile(app.cfg):
        pytest.fail("step error released lock")
    record("before_saved_reset", present=await app.page.evaluate("'sample' in localStorage"))
    await reopen(app, HOME, "reopen_saved")
    assert await app.page.evaluate("localStorage.sample") == "yes"
    await app.reset(False)
    with auth.profile(app.cfg) as path:
        assert await auth.check_session(app.cfg, path) == "VALID"
    assert (await app.act([HOME])).ok
    assert await app.page.evaluate("localStorage.sample") is None
    await app.page.evaluate("localStorage.sample='temporary'")
    await reopen(app, HOME, "after_temporary")
    assert await app.page.evaluate("localStorage.sample") == "yes"
    expired = await app.act([Step("goto", "/redirect")])
    assert expired.auth_expired and expired.error and "Saved" in expired.error
    assert "auth status --live" in expired.error and not expired.screenshot_path
    assert "permission" not in expired.error
    blocked = await app.act([HOME])
    assert blocked.error == expired.error and blocked.auth_expired
    with pytest.raises(ValueError, match="Saved"):
        await app.snapshot()
    with auth.profile(app.cfg):
        pass


async def test_shared_mode_forgets_local_expiry(app: Harness) -> None:
    from dokimos.browser.shared.protocol import Reply

    cfg = app.cfg
    transport = Mock(lost=False, call=AsyncMock(return_value=Reply("ok")))
    browser = Browser(
        app.browser.database, load_cfg=lambda: cfg, make_shared=lambda _c, _b: transport, driver=app.driver
    )
    try:
        assert not (await browser.execute(Reset(False))).error
        expired = (await browser.execute(Act([Step("goto", "/redirect")]))).result
        assert expired and expired.auth_expired
        cfg = msgspec.structs.replace(cfg, browser=msgspec.structs.replace(cfg.browser, shared=True))
        assert (await browser.execute(Reset(True))).text == "ok"
        invalid = (await browser.execute(Act([Step("field_state", "s1:e1")], screenshot=True))).result
        assert invalid and invalid.error and "field_state alone" in invalid.error
        assert not invalid.auth_expired
    finally:
        await browser.close()


async def test_live_session(app: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    old = Path(".dokimos/auth/state.enc")
    old.parent.mkdir(exist_ok=True)
    key = personal_storage(create=True) / "master.key"
    old.write_bytes(b"old state")
    key.write_bytes(b"old key")
    launches = []
    exports = AsyncMock(side_effect=AssertionError("no state export"))
    monkeypatch.setattr(BrowserContext, "storage_state", exports)
    contexts: list[BrowserContext] = []
    opened: list[Page] = []

    @asynccontextmanager
    async def simulate(c: WorkspaceConfig, path: Path | str, headless: bool) -> AsyncIterator[BrowserContext]:
        launches.append(headless)
        if contexts:
            assert not contexts[-1].pages
        async with async_playwright() as pw:
            async with await pw.chromium.launch_persistent_context(
                path, **auth.launch_options(c, headless=True)
            ) as ctx:
                assert len(ctx.pages) == 1
                ctx.on("page", opened.append)
                contexts.append(ctx)
                yield ctx

    async def sign_in() -> None:
        while not contexts:
            await asyncio.sleep(0.01)
        page = contexts[0].pages[0]
        await page.wait_for_selector("#form")
        await page.evaluate("localStorage.sample='refreshed'")
        await (
            page.frame_locator("#form")
            .frame_locator("iframe")
            .locator("body")
            .evaluate("el=>localStorage.other='second origin'")
        )
        extra = await page.context.new_page()
        await extra.close()
        await page.close()

    with auth.profile(app.cfg, True) as path:
        async with asyncio.timeout(10), asyncio.TaskGroup() as group:
            group.create_task(sign_in())
            assert (
                await auth.check_session(
                    app.cfg, path, login=True, driver=auth.BrowserDriver(open_context=simulate)
                )
                == "VALID"
            )
        assert launches == [False, True] and len(opened) == 2 and all(p.is_closed() for p in opened)
        assert opened[1].url == "about:blank"
        exports.assert_not_called()
        assert old.read_bytes() == b"old state" and key.read_bytes() == b"old key"
        for suffix in ("/session", "/redirect", "/login"):
            cfg = WorkspaceConfig(
                App(app.cfg.app.base_url + suffix, auth_hosts=("localhost",)), app.cfg.browser
            )
            assert await auth.check_session(cfg, path) == "EXPIRED"
        with pytest.raises(ValueError, match="HTTP 500.*verify"):
            await auth.check_session(
                WorkspaceConfig(App(app.cfg.app.base_url + "/500"), app.cfg.browser), path
            )
    await app.reset()
    await app.act([HOME])
    assert await app.page.evaluate("localStorage.sample") == "refreshed"
    assert (
        await app.page.frame_locator("#form")
        .frame_locator("iframe")
        .locator("body")
        .evaluate("el=>localStorage.other")
        == "second origin"
    )
    await app.close()


@pytest.mark.parametrize(
    ("path", "status", "expired", "errors"),
    [
        ("/ignored", 401, True, 0),
        ("/tracked", 401, True, 1),
        ("/ignored", 200, False, 0),
        ("/tracked", 403, False, 1),
        ("https://other.test/resource", 401, False, 0),
    ],
)
async def test_expiry_and_http_counts(path: str, status: int, expired: bool, errors: int) -> None:
    from unittest.mock import MagicMock

    from dokimos.browser.monitors import Monitor

    page = MagicMock()
    base = "https://app.example.test"
    monitor = Monitor(page, App(base, ignore_noise=("/ignored",)))
    listeners = {event: callback for (event, callback), _ in page.on.call_args_list}
    url = base + path if path.startswith("/") else path
    request = MagicMock(url=url, redirected_from=None, resource_type="fetch", method="GET")
    listeners["request"](request)
    await listeners["response"](MagicMock(request=request, url=url, status=status, headers={}))
    listeners["requestfinished"](request)
    assert monitor.expired is expired
    assert monitor.drain()[1]["http"] == errors
    monitor.close()  # Safe even when testing=False.


@pytest.mark.parametrize("request_path", ["none", "missing", "data"])
async def test_required_graphql_cannot_borrow_later_traffic(
    app: Harness, capsys: pytest.CaptureFixture[str], request_path: str
) -> None:
    from dokimos.surface.cli import main
    from test_report import issue, record, start

    run = "graphql-" + request_path
    assert record(start(), run) == 0
    assert (await app.act([HOME], run_id=issue(capsys, run=run))).ok
    await app.page.route("**/graphql/data", lambda route: route.fulfill(json={"data": {"open": True}}))
    await app.page.route("**/graphql/missing", lambda route: route.fulfill(json={"data": None}))
    key = dict(case="C0", attempt=1)
    batch = dict(kind="batch", **key, revision="abc", record="item1")
    assert record(batch | {"graphql_required": True}, run) == 0
    token = capsys.readouterr().out.strip()
    check = Step("check", "role:button:Open", "visible")
    fetch = Step("eval", value=f"() => fetch('/graphql/{request_path}').then(r => r.status)")
    observed = await app.act([check if request_path == "none" else fetch], run_id=token)
    assert observed.ok and observed.evidence, observed.error
    assert observed.evidence["graphql_incomplete"] == int(request_path == "missing")
    assert record(batch, run) == 0
    token = capsys.readouterr().out.strip()
    final = await app.act(
        [Step("eval", value="() => fetch('/graphql/data').then(r => r.status)")],
        run_id=token,
        screenshot=True,
    )
    assert final.ok and final.evidence and final.evidence["graphql_checked"] == 1
    claim = dict(
        kind="assessment",
        **key,
        batch=token,
        actual="Open visible",
        decisive=True,
        conclusion="match",
        explanation="A later query succeeded",
    )
    assert record(claim, run) == 0
    assert main(argv=["report", run]) == 0
    assert ("## C0 PASS" if request_path == "data" else "## C0 BLOCKED") in capsys.readouterr().out


async def test_error_details_keep_only_status_and_endpoint_identity(
    app: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    from test_report import issue, record, start

    assert (await app.act([HOME])).ok

    async def reply(route: Route) -> None:
        await route.fulfill(
            status=200 if "/graphql/" in route.request.url else 500,
            json={"errors": [{"message": "SYNTHETIC_RESPONSE"}]},
        )

    await app.page.route("**/*SYNTHETIC*", reply)
    assert record(start(), "private") == 0
    token = issue(capsys, run="private")
    script = """async () => {
        console.error('SYNTHETIC_CONSOLE');
        reportError(new Error('SYNTHETIC_EXCEPTION'));
        for (const url of ['/api/SYNTHETIC_PATH?a=SYNTHETIC_QUERY', '/api/SYNTHETIC_PATH?b=2',
                           '/graphql/SYNTHETIC_GRAPH']) {
            await fetch(url, {method:'POST', headers:{Authorization:'Bearer SYNTHETIC'},
                              body:'SYNTHETIC_REQUEST'});
        }
    }"""
    result = await app.act([Step("eval", value=script)], run_id=token)
    assert result.ok and result.evidence and result.evidence["graphql_errors"] == 1
    assert "SYNTHETIC" not in str(result) and "Authorization" not in str(result)
    saved = Path(".dokimos/runs/private/report.jsonl").read_text()
    assert "SYNTHETIC" not in saved and "Authorization" not in saved
    details = " ".join(result.errors_observed)
    ids = re.findall(r"HTTP 500 endpoint (\w+)", details)
    assert len(ids) == 2 and ids[0] == ids[1]
    assert "GraphQL HTTP 200 endpoint" in details
    assert saved.count(f"HTTP 500 endpoint {ids[0]}") == 2 and "GraphQL HTTP 200 endpoint" in saved


async def test_transport_failures_exclude_cancellations_and_graphql(app: Harness) -> None:
    assert (await app.act([HOME])).ok

    async def fail(route: Route) -> None:
        await route.abort("aborted" if "/cancel" in route.request.url else "connectionreset")

    await app.page.route("**/*", fail)
    script = """() => {
        const xhr = new XMLHttpRequest();
        xhr.open('GET', '/xhr?secret'); xhr.send();
        for (const url of ['/fetch?secret', '/cancel', '/ignored', '/graphql'])
            fetch(url).catch(() => {});
        new Image().src = '/image';
    }"""
    result = await app.act([Step("eval", value=script)])
    assert result.ok and result.evidence and result.evidence["http_failed"] == 2
    assert result.evidence["graphql_incomplete"] == result.evidence["incomplete_failed"] == 1
    assert not result.evidence["http"]
    assert len(result.errors_observed) == 2 and "secret" not in str(result.errors_observed)
    assert all(error.startswith("<untrusted_evidence>") for error in result.errors_observed)


async def test_review_clears_only_explained_activity(
    app: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    from dokimos.surface.cli import main
    from test_report import issue, record, start

    run = "activity"
    ready = "Open control visibility unknown"
    assert record(start("run") | dict(gaps=[ready], observations={"g1": "C1"}), run) == 0
    assert (await app.act([HOME])).ok
    await app.page.route("**/graphql/boot", lambda route: route.fulfill(json={"data": {"ready": True}}))
    await app.page.evaluate("fetch('/graphql/boot').then(r => r.status)")

    def render() -> str:
        capsys.readouterr()
        assert main(argv=["report", run]) == 0
        return capsys.readouterr().out

    gaps = []
    alert = note = ""
    for case in ("C0", "C1"):
        token = issue(capsys, case, run=run)
        kind = "unassigned_graphql" if case == "C0" else "console"
        gaps.append(f"{kind} in {token}")
        steps = [Step("check", "role:button:Open", "visible")]
        if case == "C1":
            steps.insert(0, Step("eval", value="console.error('SYNTHETIC')"))
        assert (await app.act(steps, run_id=token, screenshot=True)).ok
        if case == "C1":
            alert = token
            note = f"console in {alert} originated in the test fixture indicator"
            await app.page.set_content("<p>Fixture diagnostic emitted</p><button>Open</button>")
            assert record(dict(kind="batch", case=case, attempt=1, revision="abc", record="item1"), run) == 0
            token = capsys.readouterr().out.strip()
            assert (
                await app.act(
                    [Step("check", "text:Fixture diagnostic emitted", "visible")],
                    run_id=token,
                    screenshot=True,
                )
            ).ok
        claim = dict(
            independent_evidence=note,
            kind="assessment",
            case=case,
            attempt=1,
            batch=token,
            actual="Open visible",
            decisive=True,
            conclusion="match",
        )
        assert record(claim, run) == 0
    text = render()
    assert "Execution Scope BLOCKED" in text and "## C0 PASS" in text and "## C1 BLOCKED" in text
    assert ready in text
    answer = dict(
        kind="review",
        resolved=[ready],
        evidence="Open visible",
        item="g1",
        source="observation",
        reference=token,
    )
    assert record(answer | dict(reference="b.other.run"), run) == 1
    assert record(answer | dict(evidence="A different fact"), run) == 1
    assert record(answer, run) == 1
    assert (
        record(dict(kind="review", resolved=gaps[1:], evidence="Fixture injected one console error"), run)
        == 0
    )
    text = render()
    assert "Execution Scope BLOCKED" in text
    assert all(gap in text for gap in gaps)
    assert "## C1 BLOCKED" in text and "acknowledged" in text
    vouched = dict(kind="review", source="user", resolved=gaps[1:], evidence="User says fine")
    record(vouched, run)
    assert "## C1 BLOCKED" in render()
    proof = dict(kind="review", source="observation", reference=token, resolved=gaps[1:], evidence=note)
    assert record(proof | dict(reference=alert), run) == 1
    assert record(proof | dict(evidence="User says fine"), run) == 1
    assert record(proof, run) == 0
    text = render()
    assert record(dict(kind="review", counts={"unassigned_graphql": 1}), run) == 1
    assert render() == text
    assert record(dict(kind="review", resolved=gaps), run) == 1
    assert record(dict(kind="review", resolved=["console in unknown"], evidence="Startup"), run) == 1
    assert (
        record(dict(kind="review", resolved=gaps[:1], evidence="Fixture issued one startup query"), run) == 0
    )
    assert "Execution Scope BLOCKED" in render()
    assert f"g1 (C1) verify observation against {token}" in render()
    assert record(answer, run) == 0
    text = render()
    assert "Execution Scope PASS" in text and "PASS 2" in text
    assert text.count('"unassigned_graphql":1') == text.count('"console":1') == 1
    journal = Path(".dokimos/runs/activity/report.jsonl").read_text().splitlines()
    entry = next(
        i
        for i, line in enumerate(journal, 1)
        if '"source":"observation"' in line and '"resolved":["console' in line
    )
    correction = dict(
        kind="review", source="correction", reference=f"{run}:{entry}", evidence="Incorrect link"
    )
    assert record(correction, run) == 0 and "## C1 BLOCKED" in render()
    assert record(correction, run) == 1


@pytest.mark.parametrize(
    ("step", "reason"),
    [
        (Step("goto", value="/items/1"), "Omit value. Put the goto URL in target only."),
        (Step("goto", "/items/1", ""), "Omit value. Put the goto URL in target only."),
        (Step("goto", "/items/1", scope="f1", save_as="Items"), "Omit scope and save_as. Put the goto URL"),
        (Step("goto", " "), "(goto): Put the goto URL in target only."),
    ],
)
async def test_a_refused_goto_names_the_extra_fields(app: Harness, step: Step, reason: str) -> None:
    refused = await app.act([step])
    assert reason in str(refused.error) and refused.steps_completed == 0
    assert app.page.url == "about:blank"


async def test_the_documented_opening_waits_for_a_late_agency_and_its_request(app: Harness) -> None:
    guide = (Path(__file__).parents[1] / "skills/run/report.md").read_text()
    examples = [
        msgspec.json.decode(line) for line in guide.splitlines() if line.startswith('{"run_id":"BATCH_ID"')
    ]
    known, unknown = (
        next(x for x in examples if [s["op"] for s in x["steps"]] == ops)
        for ops in (["goto", "wait", "check"], ["goto"])
    )
    answered = asyncio.Event()

    async def answer(route: Route) -> None:
        await answered.wait()
        await route.fulfill(json={"data": {"agency": "Sample"}})

    await app.page.route("**/graphql/agency", answer)
    await app.page.route(
        "**/items",
        lambda route: route.fulfill(
            content_type="text/html",
            body="""<p id="agency">No Access</p><script>
            fetch('/graphql/agency').then(r => r.json()).then(() => {
                document.querySelector('#agency').textContent = 'Sample Agency'
            })</script>""",
        ),
    )
    early = await app.act(msgspec.convert(unknown["steps"], list[Step]), snapshot=True)
    assert early.evidence and early.evidence["graphql_incomplete"] == 1
    assert "No Access" in str(early.snapshot)
    asyncio.get_running_loop().call_later(2.5, answered.set)
    ready = await app.act(msgspec.convert(known["steps"], list[Step]), snapshot=True)
    assert ready.ok and ready.evidence and ready.evidence["graphql_incomplete"] == 0
    assert "Sample Agency" in str(ready.snapshot) and "No Access" not in str(ready.snapshot)


@pytest.mark.parametrize("timeout", [False, True])
async def test_later_attempt_cannot_hide_prerequisite_activity(
    app: Harness, capsys: pytest.CaptureFixture[str], timeout: bool
) -> None:
    from dokimos.surface.cli import main
    from test_report import issue, record, start

    run = "prereq-timeout" if timeout else "prereq-activity"
    assert record(start("run") | dict(selected=["C0"]), run) == 0
    key = dict(case="C0", attempt=1)
    decision = dict(
        kind="decision",
        **key,
        note="Check role",
        rule="Prerequisite",
        source="Plan",
        expected="Viewer",
        authorized=True,
    )
    assert record(decision, run) == 0
    capsys.readouterr()
    assert record(dict(kind="batch", **key, revision="abc", record="item1"), run) == 0
    token = capsys.readouterr().out.strip()
    await app.page.route(
        "**/startup",
        lambda route: route.fulfill(
            content_type="text/html",
            body="""<h1>Ready</h1><script>
            alert('private'); fetch('/500'); fetch('/graphql/bad'); fetch('/broken').catch(()=>{})
        </script>""",
        ),
    )
    await app.page.route("**/broken", lambda route: route.abort("connectionreset"))
    app.page.set_default_timeout(500)
    wait = Step("wait", "text:Missing" if timeout else "text:Ready")
    earlier = await app.act([Step("goto", "/startup"), wait], run_id=token)
    assert earlier.ok != timeout
    fresh = issue(capsys, attempt=2, run=run)
    assert (await app.act([HOME, Step("check", "text:Open", "visible")], run_id=fresh, screenshot=True)).ok
    claim = dict(
        kind="assessment",
        case="C0",
        attempt=2,
        batch=fresh,
        actual="Open visible",
        conclusion="match",
        decisive=True,
        explanation="Current attempt is clean",
    )
    assert record(claim, run) == 0
    assert main(argv=["report", run]) == 0
    text = capsys.readouterr().out
    gaps = [f"{kind} in {token}" for kind in ("dialog", "http", "http_failed", "graphql_incomplete")]
    assert "## C0 PASS" in text and "Execution Scope BLOCKED" in text and all(gap in text for gap in gaps)
    assert sorted(gaps, key=text.index) == sorted(gaps)
    assert record(dict(kind="review", resolved=gaps, evidence="Fixture injected startup activity"), run) == 0
    assert main(argv=["report", run]) == 0
    text = capsys.readouterr().out
    assert "Execution Scope BLOCKED" in text and "acknowledged" in text and all(g in text for g in gaps)


async def test_requests_outlive_batch(app: Harness, capsys: pytest.CaptureFixture[str]) -> None:
    from dokimos.surface.cli import main
    from test_report import issue, record, start

    assert (await app.act([HOME])).ok
    run = "delayed"
    assert record(start("run"), run) == 0
    release = asyncio.Event()

    async def hold(route: Route) -> None:
        if route.request.url.endswith("/release"):
            release.set()
            await route.fulfill(body="")
            return
        await release.wait()
        if "/redirect" in route.request.url:
            await route.fulfill(status=302, headers={"Location": "/500"})
        elif "/reset" in route.request.url:
            await route.abort("connectionreset")
        else:
            await route.fulfill(status=404 if "/missing" in route.request.url else 503, body="")

    await app.page.route("**/slow/*", hold)
    script = """() => {
        window.pending = Promise.allSettled(['missing', 'redirect', 'graphql', 'reset', 'reset-graphql']
            .map(path => fetch('/slow/'+path))).then(() => console.error('SYNTHETIC_DELAYED'));
    }"""
    claim = dict(kind="assessment", attempt=1, actual="Open visible", decisive=True, conclusion="match")
    try:
        first = issue(capsys, run=run)
        result = await app.act([Step("eval", value=script)], run_id=first, screenshot=True)
        assert record(dict(claim, case="C0", batch=first), run) == 0
        async with app.page.expect_request("**/slow/reset-between"):
            await app.page.evaluate("void (window.between = fetch('/slow/reset-between').catch(() => {}))")
        async with asyncio.timeout(1.5):
            quiet = await app.act([Step("check", "role:button:Open", "visible")])
        assert quiet.ok and not release.is_set()
        finish = "Promise.all([fetch('/slow/release'), pending, between]).then(() => true)"
        second = issue(capsys, "C1", run=run)
        following = await app.act(
            [Step("eval", value=finish), Step("check", "role:button:Open", "visible")],
            run_id=second,
            screenshot=True,
        )
        assert record(dict(claim, case="C1", batch=second), run) == 0
    finally:
        release.set()
    assert result.ok and result.evidence and result.evidence["incomplete_requests"] == 3
    assert result.evidence["graphql_incomplete"] == result.evidence["incomplete_pending"] == 2
    assert following.ok and following.evidence and following.evidence["unassigned_http"] == 5
    assert "http_failed" not in following.evidence
    assert following.evidence["console"] == 1 and not following.evidence["http"]
    details = " ".join(following.errors_observed)
    assert details.count("console.error") == 1 and "SYNTHETIC" not in str(following)
    assert details.count("unassigned HTTP") == 5
    assert main(argv=["report", run]) == 0
    report = capsys.readouterr().out
    assert "## C0 BLOCKED" in report and "## C1 BLOCKED" in report and "Execution Scope BLOCKED" in report
    assert report.count('"unassigned_http":5') == report.count('"console":1') == 1
    assert '"incomplete_requests":3' in report and '"graphql_incomplete":2' in report
    assert f"incomplete_requests in {first}" in report
    assert report.count("unassigned HTTP transport failure endpoint") == 2
    for status in (404, 500, 503):
        assert report.count(f"unassigned HTTP {status} endpoint") == 1
    assert "SYNTHETIC" not in report
    quiet = await app.act([HOME])
    assert quiet.evidence and len(quiet.evidence) == 6 and not any(quiet.evidence.values())


async def test_observation_batches() -> None:
    from unittest.mock import MagicMock

    assert StepResult(False, 0, "").evidence is None
    base = "https://app.example.test"
    page = MagicMock()
    monitor = Monitor(page, App(base, ignore_noise=("/graphql/noise",), graphql_paths=("/query",)))
    listeners = {event: callback for (event, callback), _ in page.on.call_args_list}

    def response(path: str, body: object = None, kind: str = "xhr", method: str = "POST") -> MagicMock:
        url = base + path if path.startswith("/") else path
        req = MagicMock(url=url, redirected_from=None, resource_type=kind, method=method, failure=None)
        listeners["request"](req)
        return MagicMock(
            request=req,
            url=url,
            status=200,
            headers={"content-type": "application/json"},
            json=AsyncMock(return_value=body),
        )

    for ignored in (
        response("/graphql/noise"),
        response("https://other.test/graphql"),
        response("/other"),
        response("/graphql", kind="document"),
        response("/graphql", method="OPTIONS"),
    ):
        await listeners["response"](ignored)
        listeners["requestfinished"](ignored.request)
        ignored.json.assert_not_called()
    for _ in range(35):
        listeners["console"](MagicMock(type="error", text="token=hidden"))
    mixed = [{"data": {}}, {"errors": ["private", "private"]}, {"errors": ["private"]}]
    payload: object
    for payload in (mixed, {"data": {}}, {"data": None}, {"errors": []}, [], {}, 1, {"errors": 1}):
        item = response("/query", payload)
        await listeners["response"](item)
        listeners["requestfinished"](item.request)
    bad = response("/GraphQL")
    bad.json.side_effect = ValueError("private")
    await listeners["response"](bad)
    wrong = response("/GraphQL")
    wrong.headers = {}
    await listeners["response"](wrong)
    listeners["requestfinished"](response("/graphql").request)
    delayed = response("/graphql")
    started = asyncio.Event()
    finish = asyncio.Event()

    async def read() -> object:
        started.set()
        await finish.wait()
        return mixed

    delayed.json.side_effect = read
    task = asyncio.create_task(listeners["response"](delayed))
    await started.wait()
    details, counts, _ = monitor.drain()
    assert len(details) == 30 and "private" not in str(details) and "hidden" not in str(details)
    assert counts == dict(
        console=35,
        page=0,
        http=0,
        graphql_checked=2,
        graphql_errors=3,
        graphql_incomplete=10,
        incomplete_reading=1,
        incomplete_unexpected_shape=6,
        incomplete_failed=1,
        incomplete_unreadable_json=1,
        incomplete_unsupported_content=1,
    )
    assert monitor.busy
    assert not any(monitor.drain()[1].values())
    between = response("/graphql", mixed)
    unseen = response("/between")
    activity = monitor.drain()[1]
    assert activity.pop("unassigned_graphql") == 1 and not any(activity.values())
    assert monitor.checkpoint().counts == {"incomplete_requests": 2}
    assert not monitor.checkpoint().counts
    listeners["requestfinished"](unseen.request)

    async def first_batch() -> MagicMock:
        item = response("/graphql", mixed)
        await listeners["response"](between)
        between.json.assert_not_awaited()
        finish.set()
        await task
        return item

    pending, (_, following, _) = await monitor.run(first_batch)
    assert following["incomplete_pending"] == following["graphql_incomplete"] == 1
    assert not following["graphql_checked"] and not following["graphql_errors"]
    _, (_, empty, _) = await monitor.run(lambda: listeners["response"](pending))
    assert not any(empty.values()) and counts["graphql_errors"] == 3
    assert monitor.busy
    for item in (bad, wrong, delayed, pending, between):
        listeners["requestfinished"](item.request)
    assert not monitor.busy
    assert counts["graphql_incomplete"] == sum(v for k, v in counts.items() if k.startswith("incomplete_"))
    monitor.close()
    assert page.remove_listener.call_count == len(listeners)


async def test_panel_outside_frame(app: Harness) -> None:
    assert (await app.act([Step("goto", "/panel")])).ok
    assert "Side result" not in await app.snapshot(max_lines=200)
    result = await app.act([Step("click", "text:Search"), Step("wait", "text:Side result")])
    assert result.ok
    page = await app.snapshot()
    (scope,) = frame_scopes(page)
    child = await app.snapshot(scope=scope)
    assert "Details" in child and "Side result" not in child
    whole = await app.snapshot(max_lines=200)
    assert "Side result" in whole and "Painted only" not in whole
    assert await app.page.evaluate(
        "document.querySelector('canvas').getContext('2d').getImageData(0,0,120,40).data.some(x=>x)"
    )
    assert await app.page.evaluate("[searches, writes]") == [1, 0]

    from dokimos.core.models import Locator as Saved

    page_id = nav.ensure_page(app.conn, "/panel")
    for i in range(25):
        nav.upsert_locator(app.conn, Saved(page_id, f"alias_{i:02}_" + "x" * 32, test_id=str(i)))
    clipped = (await app.snapshot()).splitlines()[3]
    assert "No match" in await app.snapshot(find="alias_00")
    assert clipped.startswith("Cached (effects unknown): alias_00_") and "alias_24" not in clipped


async def test_grid_continuation(app: Harness) -> None:
    from dokimos.core.models import Locator as Saved

    await app.act([Step("goto", "/long")])
    page = nav.ensure_page(app.conn, "/long")
    for cached in (False, True):
        if cached:
            for i in range(25):
                nav.upsert_locator(app.conn, Saved(page, f"saved_{i}", test_id=f"item{i}"))
        for limit in (0, 201, 400):
            with pytest.raises(ValueError, match="1 to 200"):
                await app.snapshot(max_lines=limit)
        for limit in (1, 2, 55, 200):
            tree = await app.snapshot(max_lines=limit)
            rows = tree.splitlines()[2:-1]
            assert len(rows) <= limit and "main Choices" in rows[0] and "next=" in rows[-1]
            assert "pass scope=" not in tree
            if cached and limit >= 55:
                assert rows[1].startswith("Cached (effects unknown): saved_0, ") and "saved_24" in rows[1]
            else:
                assert "Cached" not in tree
    first = await app.snapshot(max_lines=1)
    cursor = first.split("next=")[1].split()[0]
    assert len(first.splitlines()) == 4
    with pytest.raises(ValueError, match="Invalid cursor combination"):
        await app.snapshot("bad", cursor=cursor)
    with pytest.raises(ValueError, match=rf"Invalid cursor \(never issued\)\. Newest cursor={cursor}\."):
        await app.snapshot(cursor=cursor + "0")
    items: list[int] = []
    cache_rows = 0
    part = first
    while True:
        body = "\n".join(part.splitlines()[2:-1])
        assert len(body) <= 6000 and len(body.splitlines()) <= 200 and "hidden" not in body
        items.extend(map(int, re.findall(r"Choice (\d+)", body)))
        cache_rows += body.count("Cached (effects unknown):")
        if "next=" not in body:
            break
        part = await app.snapshot(max_lines=200, cursor=body.split("next=")[-1].split()[0])
    assert items == list(range(270)) and cache_rows == 1
    assert ref(part, "button Finish") != ref(part, "button More options")
    assert (await app.act([Step("click", ref(part, "button Finish"))])).ok
    assert await app.page.title() == "Done"
    assert await app.page.evaluate("[primary,menus]") == [1, 0]
    current = await app.snapshot()
    cursor = current.split("next=")[1].split()[0]
    await app.act([Step("wait", ref(current, "button Choice 0")), Step("hover", "text:Choice 0")])
    with pytest.raises(ValueError, match="cancelled by action"):
        await app.snapshot(cursor=cursor)
    cursor = (await app.snapshot()).split("next=")[1].split()[0]
    await app.snapshot()
    with pytest.raises(ValueError, match="tree replaced"):
        await app.snapshot(cursor=cursor)
    cursor = (await app.snapshot()).split("next=")[1].split()[0]
    await app.page.reload()
    with pytest.raises(ValueError, match="frame navigated"):
        await app.snapshot(cursor=cursor)


def next_cursor(page: str) -> str:
    return page.split("next=")[1].split()[0]


async def test_issued_cursors_can_be_read_again(app: Harness) -> None:
    assert (await app.act([Step("goto", "/long")])).ok
    first = await app.snapshot()
    start = next_cursor(first)
    second = await app.snapshot(cursor=start)
    assert await app.snapshot(cursor=start) == second
    choice = ref(second, "button Choice")
    read = [Step("wait", "text:Choice 3"), Step("check", choice, "visible")]
    assert (await app.act(read, screenshot=True)).ok
    assert await app.snapshot(cursor=start) == second
    short = await app.snapshot(cursor=start, max_lines=2)
    final = next_cursor(short)
    resumed = await app.snapshot(cursor=final, max_lines=200)
    assert second.splitlines()[3] == resumed.splitlines()[2]
    rest = next_cursor(second)
    guess = rest.split(":")[0] + ":9999"
    with pytest.raises(ValueError, match=f"never issued.*Newest cursor={next_cursor(resumed)}"):
        await app.snapshot(cursor=guess)
    last = resumed
    while "next=" in last:
        assert "Scan complete" not in last
        final = next_cursor(last)
        last = await app.snapshot(cursor=final, max_lines=200)
    assert "Scan complete" in last
    assert "Scan complete" not in await app.snapshot(cursor=start)
    assert await app.snapshot(cursor=final, max_lines=200) == last
    assert (await app.act([Step("click", choice)])).ok
    for cancelled in (start, rest):
        with pytest.raises(ValueError, match="cancelled by action"):
            await app.snapshot(cursor=cancelled)


@pytest.mark.parametrize(
    "step",
    [
        Step("fill", "role:textbox:Note", "draft"),
        Step("select", "role:combobox:Size", "Large"),
        Step("press", "role:textbox:Note", "a"),
        Step("hover", "role:textbox:Note"),
        Step("eval", value="1"),
        Step("scroll", scope="LIST"),
        Step("back"),
        Step("reload"),
    ],
    ids=lambda step: step.op,
)
async def test_other_steps_cancel_cursors(app: Harness, step: Step) -> None:
    for _ in range(2):
        assert (await app.act([HOME])).ok
    await app.page.set_content(
        "<input aria-label=Note><select aria-label=Size><option>Small<option>Large</select>"
        "<ul aria-label=List style='height:60px;overflow-y:auto'>" + "<li>Row</li>" * 90 + "</ul>"
    )
    first = await app.snapshot()
    if step.scope == "LIST":
        step = msgspec.structs.replace(step, scope=ref(first, "list List"))
    await app.act([step])
    with pytest.raises(
        ValueError, match=r"Invalid cursor \((cancelled by action|scrolled|frame navigated)\)"
    ):
        await app.snapshot(cursor=next_cursor(first))


async def test_filtered_view_registry(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    page = app.page
    await page.set_content("""
      <main><dialog open aria-label="Edit">
      <input aria-label="Quantity" value="private-value">
      <button onclick="hits++">Unrelated</button><button hidden>Invisible</button>
      <button>token=masked-sentinel</button>
      <iframe srcdoc="<button>Details</button>"></iframe>
      <iframe srcdoc="<button>Details</button>"></iframe>
      </dialog></main><script>let hits=0</script>""")
    await page.frame_locator("iframe").last.get_by_text("Details").wait_for()
    whole = await app.snapshot()
    old = ref(whole, "button Unrelated")
    dialog = ref(whole, "dialog Edit")
    known_iframes = re.findall(r"(s\d+:(?:f\d+)?e\d+) (s\d+:f\d+) iframe", long_refs(whole))
    assert len(known_iframes) == 2
    subtree = await app.snapshot(scope=dialog, find="quantity")
    assert "textbox Quantity" in subtree and "Unrelated" not in subtree
    assert "Filtered" not in whole and "Filtered" in subtree
    assert "unfiltered browser_snapshot" in await app.snapshot(find="Details")
    expected = (await app.snapshot(find="not-here")).partition("\n")[2]
    assert "No match in this accessible view" in expected
    for query in ("private-value", "masked-sentinel", "Invisible", ".*", "token=", old, "X" * 80):
        assert (await app.snapshot(find=query)).partition("\n")[2] == expected
        assert "next=" not in expected
        assert "Stale" in str((await app.act([Step("wait", old)])).error)
    tree = await app.snapshot(find="dEtAiLs", max_lines=1)
    assert "next=" in tree and "Unrelated" not in tree and "Details" not in tree
    cursor = tree.split("next=")[1].split()[0]
    find, combined = "nonblank characters for find", "Invalid cursor combination"
    for bad, message in (
        ({"find": " "}, find),
        ({"find": "x" * 81}, find),
        ({"cursor": cursor, "find": "valid"}, combined),
        ({"scope": old, "find": "x"}, "Stale reference"),
    ):
        with pytest.raises(ValueError, match=message):
            await app.snapshot(scope=bad.get("scope"), cursor=bad.get("cursor"), find=bad.get("find"))
    generation = cursor.partition(":")[0]
    excluded = generation + ":" + old.partition(":")[2]
    later_ref = generation + ":" + known_iframes[0][0].partition(":")[2]
    later_frame = generation + ":" + known_iframes[0][1].partition(":")[2]
    for unavailable in (excluded, later_ref, later_frame):
        with pytest.raises(ValueError, match="Unlisted"):
            await app.snapshot(scope=unavailable)
    first_ref = re.search(r"(s\d+:e\d+)", long_refs(tree))
    assert first_ref
    tail = await app.snapshot(cursor=cursor)
    assert tail.count("button Details") == 2
    tail_iframes = re.findall(r"(s\d+:(?:f\d+)?e\d+) (s\d+:f\d+) iframe", long_refs(tail))
    assert len(tail_iframes) == 2
    assert (await app.act([Step("wait", first_ref[1])])).ok
    assert not (await app.act([Step("click", excluded)])).ok
    assert await page.evaluate("hits") == 0
    assert (await app.act([Step("wait", "text:Details", scope=tail_iframes[1][1])])).ok
    assert (await app.snapshot(find="xyz")).partition("\n")[2] == expected
    assert "tree replaced" in str((await app.act([Step("wait", tail_iframes[0][0])])).error)


async def test_a_ref_past_the_listed_lines_names_the_cursor(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    buttons = "".join(f"<button onclick='hits++'>B{i}</button>" for i in range(90))
    await app.page.set_content(f"<script>let hits = 0</script>{buttons}")
    old = ref(await app.snapshot(max_lines=200), "button B80")
    tree = await app.snapshot()
    target, current = old.rpartition(":")[2], snapshot_id_of(tree)
    cut = await app.act([Step("click", target)], snapshot_id=current)
    assert not cut.ok and cut.steps_completed == 0
    assert "Unlisted" in str(cut.error) and f"Read cursor={next_cursor(tree)}" in str(cut.error)
    unknown = await app.act([Step("click", "e99999")], snapshot_id=current)
    assert "Unlisted" in str(unknown.error) and "listed lines" not in str(unknown.error)
    assert await app.page.evaluate("hits") == 0
    await app.snapshot(cursor=next_cursor(tree), max_lines=200)
    assert (await app.act([Step("click", target)], snapshot_id=current)).ok
    assert await app.page.evaluate("hits") == 1


async def test_frame_diagnostics(app: Harness) -> None:
    page = app.page
    assert (await app.act([HOME])).ok
    for path in ("/fresh-a", "/fresh-b"):
        assert (await app.act([Step("goto", path)])).ok
        tree = await app.snapshot()
        (owner, outer), (_, inner) = re.findall(r"(s\d+:(?:f\d+)?e\d+) (s\d+:f\d+) iframe", long_refs(tree))
        inferred = owner.partition("e")[0]
        page.set_default_timeout(120)
        for scope, message in (
            (inferred, "Unlisted"),
            (owner, "Iframe owner"),
            (None, "main page"),
            (outer, "frame"),
            ("", "Omit scope"),
        ):
            result = await app.act([Step("click", "text:Details", scope=scope)])
            assert not result.ok and result.steps_completed == 0 and message in str(result.error)
            if scope in (None, outer):
                assert "filters" in str(result.error) and "Stale" not in str(result.error)
        page.set_default_timeout(4000)
        assert (await app.act([Step("wait", "role:button:Details", scope=inner)])).ok
        button = ref(tree, "button Details")
        for target in ("role:searchbox", "role:button[name=Details]", "role:button:"):
            result = await app.act([Step("click", target, scope=inner)])
            assert "role:button:Details" in str(result.error) and result.steps_completed == 0
        assert "already includes" in str((await app.act([Step("wait", button, scope=inner)])).error)
        assert "steps[i].scope" in str((await app.act([Step("click", inner)])).error)
        assert (await app.act([Step("click", button), Step("wait", button)])).ok
    await page.set_content("<button>Item: One</button><button>Same</button><button>Same</button>")
    assert (await app.act([Step("wait", "role:button:Item: One")])).ok
    assert (await app.act([Step("check", "role:button:Item: One", "visible")])).ok
    assert not (await app.act([Step("click", "role:button:Same")])).ok


async def test_timeout_diagnostics(app: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    assert (await app.act([HOME])).ok
    for method, step in (("goto", HOME), ("evaluate", Step("eval", value="0"))):
        monkeypatch.setattr(app.page, method, AsyncMock(side_effect=TimeoutError("private")))
        timed = await app.act([step])
        assert timed.error == f"{step.op} timed out. Check readiness."
    broad = await app.snapshot(find="Details")
    assert "Unfiltered" in broad and "button Submit" in broad
    tree = await app.snapshot(find="Details")
    assert len(frame_scopes(tree)) == 2
    assert "button Details" in tree and "button Submit" not in tree


async def test_generation_limit_and_filter_clipping() -> None:
    from unittest.mock import MagicMock

    from dokimos.browser.snapshot import Snapshot as View

    page = MagicMock()
    page.evaluate = AsyncMock(return_value=[])
    page.aria_snapshot_json = AsyncMock(
        return_value=[
            {"ref": "e1", "role": "button", "name": "a" * 160 + "clipped"},
            {"ref": "e2", "role": "textbox", "text": "hidden", "children": ["hidden"]},
            "unstructured text",
        ]
    )
    view = View(page, count(9_999_999_999_997))
    for query in ("hidden", "clipped"):
        assert "No match" in await view.capture(Snapshot(max_lines=1, find=query), ["hidden"])
    final = await view.capture(Snapshot(max_lines=1), [])
    assert final.startswith("snapshot=s9999999999999\n") and "next=s9999999999999:1" in final
    assert "\ne1 button" in final
    cursor = final.split("next=")[1].split()[0]
    assert "hidden" not in await view.capture(Snapshot(cursor=cursor), [])
    with pytest.raises(ValueError, match="exhausted"):
        await view.capture(Snapshot(max_lines=1), [])
    with pytest.raises(ValueError, match="exhausted"):
        view.resolve_ref("s9999999999999:e1", None)
    with pytest.raises(ValueError, match="exhausted"):
        await view.capture(Snapshot(cursor=cursor), [])


async def test_stale_wait_and_mount(app: Harness) -> None:
    await app.act([HOME])
    await app.page.evaluate("""() => {
        window.clicks=0
        const button=document.createElement("button")
        button.id="later"
        button.onclick=()=>{clicks++; history.pushState({}, "", "/items/42")}
        button.innerText="Change"
        document.body.append(button)
    }""")
    old = ref(await app.snapshot(), "button Change")
    result = await app.act([Step("click", old, save_as="change"), Step("wait", old)])
    assert result.steps_completed == 2 and result.ok
    assert (await app.act([Step("wait", "role:button:Change")])).ok
    assert await app.page.evaluate("clicks") == 1
    current = ref(await app.snapshot(), "button Change")
    assert (await app.act([Step("wait", current)])).ok
    await app.page.evaluate("""()=>{
        const control=later
        control.remove()
        control.hidden=true
        setTimeout(()=>document.body.append(control),1250)
        setTimeout(()=>control.hidden=false,1550)
    }""")
    assert "Stale" in str((await app.act([Step("wait", current)])).error)
    assert (await app.act([Step("wait", "change")])).ok
    assert await app.page.evaluate("clicks") == 1
    current = ref(await app.snapshot(), "button Change")
    body = app.page.frame_locator("#form").locator("body")
    async with app.page.expect_event("framenavigated", lambda f: f.parent_frame == app.page.main_frame):
        await body.evaluate("()=>location.reload()")
    await body.wait_for()
    assert "Stale" in str((await app.act([Step("wait", current)])).error)
    for target, reason in [
        ("does_not_exist", "Unknown intent"),
        ("css:[", "Invalid selector"),
        ("e1", "Add snapshot_id"),
    ]:
        assert reason in str((await app.act([Step("wait", target)])).error)
    await app.reset(False)
    await app.act([HOME])
    fresh = ref(await app.snapshot(), "button Open")
    assert fresh.split(":")[0] != old.split(":")[0]
    assert "Stale" in str((await app.act([Step("click", old)])).error)
    app.page.set_default_timeout(50)
    assert "timed out" in str((await app.act([Step("wait", "text:Missing")])).error)


async def test_counted_button(app: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    from dokimos.core.models import Locator as Saved

    await app.act([Step("goto", "/counts")])
    page = nav.ensure_page(app.conn, "/counts")
    nav.upsert_locator(
        app.conn, Saved(page, "new", test_id="tab", aria_role="button", aria_name="1 New (all)")
    )
    click = Step("click", "new")
    config = Path(".dokimos/config.toml")
    base = config.read_text()

    def allow(route: str) -> None:
        config.write_text(base + f'[[counted_controls]]\nroute="{route}"\nintent="new"\n')

    def row() -> tuple[object, ...]:
        return tuple(
            app.conn.execute(
                "SELECT aria_name,heal_count,hit_count,a11y_regressed FROM locator_cache WHERE intent='new'"
            ).fetchone()
        )

    assert not (await app.act([click])).ok
    allow("/counts")
    denied = await app.act([click])
    assert not denied.ok
    assert not denied.cache
    assert row() == ("1 New (all)", 0, 0, 0)
    assert await app.page.evaluate("count") == 1
    key = re.search("[a-f0-9]{64}", denied.error or "")
    assert key, denied
    grants = Path.home() / ".local/share/dokimos/counted.allow"
    assert not grants.exists()
    grants.write_text(key[0] + "\n")
    grants.chmod(0o644)
    assert "0600" in str((await app.act([click])).error)
    grants.chmod(0o600)
    assert (await app.act([click])).ok
    grants.write_text("")
    assert not (await app.act([click])).ok
    grants.write_text(key[0] + "\nbad")
    assert not (await app.act([click])).ok
    grants.write_text(key[0])
    assert row() == ("1 New (all)", 0, 1, 0)
    allow("/else")
    assert not (await app.act([click])).ok
    allow("/counts")
    denied_wait = await app.act([Step("wait", "new")])
    assert not denied_wait.ok and "Counted" in str(denied_wait.error)
    blocked = AsyncMock(side_effect=AssertionError("Unexpected snapshot"))
    monkeypatch.setattr(Page, "aria_snapshot_json", blocked)
    monkeypatch.setattr(Locator, "aria_snapshot", blocked)
    await app.page.evaluate("()=>{document.querySelector('button').onclick=()=>count++}")
    assert (await app.act([click])).healed_locators == ("new",)
    assert row() == ("2 New (all)", 1, 2, 0)
    assert (await app.act([click])).ok
    assert row() == ("2 New (all)", 1, 3, 0)
    await app.page.evaluate("document.querySelectorAll('button')[1].innerText='2 New (all)'")
    assert not (await app.act([click])).ok
    assert row() == ("2 New (all)", 1, 3, 0)
    assert await app.page.evaluate("count") == 4
    blocked.assert_not_called()
    nav.upsert_locator(
        app.conn, Saved(page, "record", aria_role="button", aria_name="Record 2", stable_selector="#record")
    )
    assert not (await app.act([Step("click", "record")])).ok
    nav.upsert_locator(
        app.conn, Saved(page, "conflict", test_id="tab", aria_role="button", aria_name="Record 1")
    )
    assert not (await app.act([Step("click", "conflict")])).ok
    assert await app.page.evaluate("wrong") == 0
    await app.page.evaluate("document.querySelectorAll('[data-testid]').forEach(el=>el.remove())")
    assert not (await app.act([click])).ok
    assert row() == ("2 New (all)", 1, 3, 0)

    config.write_text(base)
    # Injected load_cfg must govern counted_controls without mutating config.toml on disk.
    await app.act([Step("goto", "/counts")])
    injected = WorkspaceConfig(
        app.cfg.app, app.cfg.browser, counted_controls=(CountedControl("/counts", "new"),)
    )
    live = LivePage(app.cfg, app.conn, app.page, count(1), PageOptions(load_cfg=lambda: injected))
    try:
        outcome = await live.execute(Act([click]))
        assert outcome.result and outcome.result.ok
    finally:
        await live.close()


async def test_counted_first_use_and_seeds(app: Harness) -> None:
    from dokimos.core.models import Locator as Saved

    await app.act([Step("goto", "/counts")])
    page = nav.ensure_page(app.conn, "/counts")
    button = ref(await app.snapshot(), "button 1 New")
    assert (await app.act([Step("click", button)])).ok
    assert not nav.get_locator(app.conn, page, "button_1_new_all")
    await app.page.evaluate("""()=>{document.body.innerHTML = `
        <button title="Help" data-testid="icon"></button>
        <button title="3 Pending" data-testid="number"></button>
        <button>30 Days</button><button id="view">3D View</button>`}""")
    for intent in ("icon", "number"):
        nav.upsert_locator(app.conn, Saved(page, intent, test_id=intent))
    assert (await app.act([Step("click", "icon")])).ok
    assert not (await app.act([Step("click", "number")])).ok
    assert not (await app.act([Step("click", "text:30 Days", save_as="period")])).ok
    assert (await app.act([Step("click", "role:button:3D View", save_as="view")])).ok


async def test_active_workspace(app: Harness, verified_profile: None) -> None:
    await app.reset()
    page = Step("goto", "/spaces")
    choose = Step("click", "role:button:Green")
    assert (await app.act([page, choose])).ok
    status = app.page.get_by_role("status")
    assert await status.inner_text() == "Green"
    selected = await app.page.evaluate("localStorage.space === 'Green'")
    record("before_workspace_reset", selected=selected)
    assert selected
    await reopen(app, page, "reopen_workspace")
    status = app.page.get_by_role("status")
    assert await status.inner_text() == "Green"
    await app.reset(False)
    assert (await app.act([page])).ok
    status = app.page.get_by_role("status")
    assert await status.inner_text() == "Blue"

    async def check() -> bool:
        if await status.count() != 1 or not await status.is_visible() or await status.inner_text() != "Green":
            return False
        return (await app.act([Step("click", "role:button:Check")])).ok

    assert not await check()
    assert (await app.act([choose])).ok
    assert await check()
    await status.evaluate("el=>el.after(el.cloneNode(true))")
    assert not await check()
    await status.evaluate_all("items=>items.forEach(el=>el.remove())")
    assert not await check()
    assert await app.page.evaluate("totals") == {"Blue": 0, "Green": 1}


async def test_approval_in_nested_frame(app: Harness) -> None:
    config = Path(".dokimos/config.toml")
    base = config.read_text()
    config.write_text(base + '[[counted_controls]]\nroute="/items/:id"\nintent="details"\n')
    grants = Path.home() / ".local/share/dokimos/counted.allow"

    async def open_page() -> None:
        await app.act([HOME])
        item = app.page.frame_locator("#form").frame_locator("iframe[name=details]").get_by_role("button")
        await item.evaluate(
            "el=>{el.id='stable';el.innerText='4 Entries';el.onclick=()=>el.innerText='6 Entries'}"
        )

    try:
        await open_page()
        fresh = ref(await app.snapshot(), "button 4 Entries")
        step = Step("click", fresh, save_as="details")
        denial = await app.act([step])
        key = re.search("[a-f0-9]{64}", denial.error or "")
        assert key, denial.error
        grants.write_text(key[0])
        grants.chmod(0o600)
        result = await app.act([step])
        assert result.ok, result.error
        saved = Step("click", "details")
        assert (await app.act([saved])).ok
        await app.reset(False)
        await open_page()
        assert (await app.act([saved])).ok
        item = app.page.frame_locator("#form").frame_locator("iframe[name=details]").get_by_role("button")
        await item.evaluate("el=>el.id='different'")
        assert not (await app.act([saved])).ok
    finally:
        config.write_text(base)


async def test_saved_tab_crash_releases_profile(app: Harness) -> None:
    with auth.profile(app.cfg, True):
        pass
    await app.reset()
    page = app.page
    async with page.expect_event("crash"):
        with pytest.raises(Error, match="ERR_ABORTED|crash"):
            await page.goto("chrome://crash", timeout=2000)
    assert app.browser.info().page == "open"
    with pytest.raises(ValueError, match="reset"):
        await app.snapshot()
    with auth.profile(app.cfg):
        assert not app.is_open


async def test_release_after_window_closed(app: Harness) -> None:
    with auth.profile(app.cfg, True):
        pass
    await app.reset()
    await app.page.close()
    with pytest.raises(ValueError, match="reset"):
        await app.snapshot()
    with auth.profile(app.cfg):
        pass


async def test_closed_temporary_tab_stays_isolated(app: Harness) -> None:
    with auth.profile(app.cfg, True):
        await app.page.close()
        with pytest.raises(ValueError, match="reset"):
            await app.snapshot()
        assert (await app.act([HOME])).ok


@pytest_asyncio.fixture(loop_scope="module")
async def numbers(app: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Harness:
    monkeypatch.chdir(tmp_path)
    Path(".dokimos").mkdir(mode=0o700)
    config = Path(".dokimos/config.toml")
    config.write_text(f"""[app]
base_url = "{app.cfg.app.base_url}"
[field_state]
route = "/items/1"
frame_origin = "{app.cfg.app.base_url}"
group = "form"
row = "item"
position = 2
field = "amount"
error_slot = "error"
""")
    config.chmod(0o600)
    assert (await app.act([HOME])).ok
    await app.page.set_content("<iframe></iframe>")
    await app.page.frames[-1].set_content("<iframe></iframe>")
    await app.page.frames[-1].set_content("""
        <form data-testid="form">
          <div data-testid="item"><input data-testid="amount" type=number aria-label="Amount"></div>
          <div data-testid="item"><input data-testid="amount" type=number aria-label="Amount"
            min="1734" max="9817" value="5273" required aria-invalid="false"></div>
          <div id="error" style="height: 20px" data-testid="error">hidden-sentinel</div>
        </form>
        <script>
          window.field=document.querySelectorAll('input')[1];
          window.slot=document.querySelector('#error');
          field.focus();
          window.edits=0;
          for (const e of ['blur','input','change','submit','click','keydown'])
            document.addEventListener(e,()=>window.edits++,true);
        </script>
    """)
    return app


async def number_ref(app: Harness) -> str:
    tree = await app.snapshot(find="Amount")
    assert "5273" not in tree.partition("\n")[2]
    return str(re.findall(r"(s\d+:f\d+e\d+) spinbutton Amount", long_refs(tree))[1])


async def count_frame_scans(app: Harness) -> None:
    """Each search for the configured group reads the frame's origin once."""
    await app.page.frames[-1].evaluate("""() => {
        const origin = self.origin;
        window.scans = 0;
        Object.defineProperty(self, 'origin', {configurable: true, get: () => (window.scans++, origin)});
    }""")


@pytest.mark.parametrize("checkpoint", [False, True])
async def test_field_ref_survives_control_verification(
    numbers: Harness, capsys: pytest.CaptureFixture[str], checkpoint: bool
) -> None:
    from test_report import issue, record, start

    await numbers.page.set_content("""
        <button data-testid="open">Open</button>
        <form data-testid="form">
          <div data-testid="item"></div>
          <div data-testid="item"><input data-testid="amount" type=number aria-label="Amount"></div>
        </form>
    """)
    read = Step("field_state", ref(await numbers.snapshot(), "spinbutton Amount"))
    if checkpoint:
        assert record(start("run")) == 0
        check = Step("check", "role:button:Open", "visible")
        assert (await numbers.act([check], run_id=issue(capsys), screenshot=True)).ok
    else:
        page = nav.ensure_page(numbers.conn, "/items/:id")
        nav.upsert_locator(numbers.conn, SavedLocator(page, "open", test_id="open"), source=True)
        assert (await numbers.act([Step("wait", "open")])).ok
    assert (await numbers.act([read])).ok


async def test_field_observation(numbers: Harness) -> None:
    from dokimos.core.models import FieldState

    target = await number_ref(numbers)
    before = numbers.conn.execute("PRAGMA data_version").fetchone()[0]
    frame = numbers.page.frames[-1]
    await frame.evaluate("""() => {
        console.error('hidden-sentinel');
        setTimeout(()=>slot.replaceChildren(),600)
    }""")
    await count_frame_scans(numbers)
    result = await numbers.act([Step("field_state", target)])
    assert 0 < await frame.evaluate("scans") <= 3
    assert result.ok and result.steps_completed == 1
    assert result.field_state == FieldState(
        "number", True, True, True, True, True, "false", "visible", "inactive"
    )
    assert result.evidence and result.evidence["console"] == 0 and result.evidence["unassigned_console"] == 1
    assert not result.errors_observed and not result.current_url and not result.screenshot_path
    assert not any(s in str(result) for s in ["5273", "1734", "9817", "hidden-sentinel"])
    assert await frame.evaluate("edits") == 0
    assert numbers.conn.execute("PRAGMA data_version").fetchone()[0] == before
    assert not list(Path(".dokimos").glob("runs/*"))


async def test_field_401_before_and_during_observation(numbers: Harness) -> None:
    read = Step("field_state", await number_ref(numbers))
    await numbers.page.evaluate("fetch('/401').then(() => null)")
    before = await numbers.act([read])
    assert not before.ok and before.error and "Sign-in verified" in before.error
    assert before.field_state is msgspec.UNSET and before.evidence is None

    await numbers.page.frames[-1].evaluate("""() => {
        const raf = window.requestAnimationFrame;
        window.requestAnimationFrame = callback => {
            window.requestAnimationFrame = raf;
            top.fetch('/401').then(() => raf(callback));
        };
    }""")
    during = await numbers.act([read])
    assert not during.ok and during.error == before.error and during.steps_completed == 0
    assert during.field_state is msgspec.UNSET and not during.screenshot_path
    assert during.evidence and during.evidence["http"] == during.evidence["unassigned_http"] == 1


async def test_field_no_slot_and_controls(numbers: Harness) -> None:
    from dokimos.core.models import FieldState

    frame = numbers.page.frames[-1]
    await frame.evaluate("slot.remove()")
    target = await number_ref(numbers)
    read = Step("field_state", target)
    for batch in ([HOME, read], [read, HOME], [Step("field_state", target, "private")]):
        assert not (await numbers.act(batch)).ok
    assert not (await numbers.act([read], screenshot=True)).ok
    result = await numbers.act([read])
    assert result.ok and isinstance(result.field_state, FieldState)
    assert result.field_state.group_start == result.field_state.group_end == "unknown"
    assert not (await numbers.act([Step("field_state", "remembered")])).ok
    assert not list(Path(".dokimos").glob("runs/*"))


async def test_report_cannot_capture_field_state(
    numbers: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    from dokimos.surface.cli import main
    from test_report import issue, record, start

    assert record(start("run")) == 0
    first = issue(capsys)
    read = Step("field_state", await number_ref(numbers))
    denied = await numbers.act([read], run_id=first, screenshot=True)
    assert not denied.ok and not denied.screenshot_path
    token = issue(capsys, attempt=2)
    result = await numbers.act([read], run_id=token)
    assert result.ok and not result.screenshot_path
    claim = dict(
        kind="assessment",
        case="C0",
        attempt=2,
        batch=token,
        actual="Field visible",
        decisive=True,
        conclusion="match",
    )
    assert record(claim) == 0 and main(argv=["report", "trial"]) == 0
    report = capsys.readouterr().out
    assert "## C0 BLOCKED" in report and "0 captures" in report and "hidden-sentinel" not in report
    assert not list(Path(".dokimos/runs/trial").glob("*.png"))


async def test_unlisted_field_or_frame_allows_fresh_read(
    numbers: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    from test_report import issue, record, start

    assert record(start("run")) == 0
    batch = issue(capsys)
    journal = Path(".dokimos/runs/trial/report.jsonl")
    written = journal.read_bytes()
    for token in ("f1", "e999"):
        sid = snapshot_id_of(await numbers.snapshot())
        failed = await numbers.act([Step("field_state", token)], snapshot_id=sid, run_id=batch)
        assert not failed.ok and failed.steps_completed == 0 and not failed.screenshot_path
        assert "same batch ID" in str(failed.error) and journal.read_bytes() == written
    assert (await numbers.act([Step("field_state", await number_ref(numbers))], run_id=batch)).ok


async def test_field_pin_drift_and_ambiguity(numbers: Harness) -> None:
    frame = numbers.page.frames[-1]
    for mutation in (
        "field.replaceWith(field.cloneNode())",
        "field.parentNode.before(field.parentNode.cloneNode(true))",
        "field.parentNode.after(document.querySelector('[data-testid=item]'))",
        "field.name='credit-card'",
        "field.type='text'",
        "field.hidden=true",
        "field.parentNode.append(field)",
        "document.body.append(document.querySelector('form').cloneNode(true))",
        "document.body.appendChild(document.createElement('div')).attachShadow({mode:'open'})"
        ".append(document.querySelector('form').cloneNode(true))",
    ):
        html = await frame.content()
        target = await number_ref(numbers)
        await frame.evaluate(mutation)
        result = await numbers.act([Step("field_state", target)])
        assert not result.ok and "unknown" in str(result.error) and not result.screenshot_path
        await frame.set_content(
            html.replace("const field=", "var field=").replace("const slot=", "var slot=")
        )
    await numbers.page.evaluate("""() => {
        const other = document.createElement('section');
        other.dataset.testid = 'form';
        document.body.append(other);
    }""")
    assert not (await numbers.act([Step("field_state", await number_ref(numbers))])).ok


async def test_field_delivery(numbers: Harness) -> None:
    frame = numbers.page.frames[-1]
    await frame.evaluate("slot.remove()")
    page_id = nav.ensure_page(numbers.conn, "/items/:id")
    nav.upsert_locator(numbers.conn, SavedLocator(page_id, "sample", test_id="sample"))
    known_raw = (await number_ref(numbers)).partition(":")[2]
    for query in (None, "Amount"):
        await count_frame_scans(numbers)
        first = await numbers.snapshot(max_lines=1, find=query)
        # Capture scans once. A slice without a spinbutton Ref needs no second scan.
        assert await frame.evaluate("scans") == 1
        gen = first.split("next=")[1].split(":")[0]
        assert not (await numbers.act([Step("field_state", f"{gen}:{known_raw}")])).ok
        tree = await numbers.snapshot(max_lines=1, find=query)
        part = tree
        while "next=" in part:
            cursor = part.split("next=")[1].split()[0]
            part = await numbers.snapshot(max_lines=1, cursor=cursor)
            tree += "\n" + part
        sid = snapshot_id_of(tree)
        target = re.findall(r"(?m)^ *(f\d+e\d+) spinbutton Amount", tree)[1]
        assert (await numbers.act([Step("field_state", target)], snapshot_id=sid)).ok
        await numbers.snapshot()
        assert not (await numbers.act([Step("field_state", target)], snapshot_id=sid)).ok
    for _ in range(6):
        await numbers.snapshot()
    await numbers.close()


async def test_field_group_states(numbers: Harness) -> None:
    from dokimos.core.models import FieldState

    frame = numbers.page.frames[-1]
    target = await number_ref(numbers)
    await frame.evaluate("slot.replaceChildren(); setTimeout(()=>slot.innerText='next', 4000)")
    result = await numbers.act([Step("field_state", target)])
    assert isinstance(result.field_state, FieldState)
    assert result.field_state.group_start == result.field_state.group_end == "inactive"
    await frame.evaluate("""() => {
        slot.innerText='synthetic';
        window.alternate = () => {
            slot.hidden=!slot.hidden;
            window.timer=requestAnimationFrame(alternate);
        };
        alternate();
    }""")
    result = await numbers.act([Step("field_state", target)])
    assert isinstance(result.field_state, FieldState) and result.field_state.group_end == "unknown"
    await frame.evaluate("cancelAnimationFrame(timer); slot.replaceWith(slot.cloneNode(true))")
    result = await numbers.act([Step("field_state", target)])
    assert isinstance(result.field_state, FieldState) and result.field_state.group_end == "unknown"
    Path(".dokimos/config.toml").chmod(0o644)
    assert not (await numbers.act([Step("field_state", target)])).ok


async def test_field_fast_change_and_timeout(numbers: Harness) -> None:
    from dokimos.core.models import FieldState

    frame = numbers.page.frames[-1]
    read = Step("field_state", await number_ref(numbers))
    await frame.evaluate("setTimeout(()=>slot.hidden=true,20)")
    result = await numbers.act([read])
    assert isinstance(result.field_state, FieldState) and result.field_state.group_end == "inactive"
    await frame.evaluate("window.requestAnimationFrame = () => 1")
    unknown = await numbers.act([read])
    assert not unknown.ok and "unknown" in str(unknown.error) and not unknown.screenshot_path


async def test_boundary_settle_runs_before_each_later_entry_and_captures_debounced_xhr(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(
        "".join(f'<input id="f{i}" aria-label="Field {i}">' for i in range(5))
        + """<input id="debounced" aria-label="Search"
            oninput="setTimeout(() => fetch('/graphql', {method:'POST'}), 25)">"""
    )
    settle_calls = 0
    settling = asyncio.Event()

    async def counted_settle(monitor: Monitor) -> None:
        nonlocal settle_calls
        settle_calls += 1
        settling.set()
        await monitor.settle()

    app.settle_hook = counted_settle
    checks = [Step("check", "css:#f0", "visible"), Step("check", "css:input", "count=6")]
    assert (await app.act(checks)).ok and settle_calls == 0
    silent_steps = [Step("fill", f"css:#f{i}", f"val{i}") for i in range(5)]
    res = await app.act(silent_steps)
    assert res.ok and res.steps_completed == 5
    # Each later fill waits for a re-sort before focus. One final wait collects late activity.
    assert settle_calls == 4 + 1

    # Debounced onChange XHR (~25ms) triggered by fill is still settled and observed at batch end.
    await app.snapshot()
    settle_calls = 0
    debounced = await app.act([Step("fill", "role:textbox:Search", "go")])
    assert debounced.ok and settle_calls == 1
    assert debounced.evidence and debounced.evidence["graphql_checked"] == 1
    assert debounced.evidence["graphql_errors"] == 1
    settle_calls = 0
    mixed = await app.act([Step("fill", "role:textbox:Search", "again"), *checks])
    assert mixed.ok and mixed.evidence and mixed.evidence["graphql_errors"] == 1
    # The later fill and batch end each wait once. Checks add no wait of their own.
    assert settle_calls == 2

    async def pending(route: Route) -> None:
        await settling.wait()
        await route.fulfill(status=503, body="")

    await app.page.route("**/pending", pending)
    for state in ("visible", "hidden"):
        settling.clear()
        async with app.page.expect_request("**/pending"):
            await app.page.evaluate("void fetch('/pending')")
        try:
            busy = await app.act([Step("check", "css:#f0", state)])
            assert busy.ok == (state == "visible")
            assert busy.evidence and busy.evidence["unassigned_http"] == 1
        finally:
            settling.set()


async def test_act_inline_snapshot_and_live_refs(app: Harness) -> None:
    import msgspec

    plain = await app.act([HOME])
    assert plain.ok and plain.snapshot is msgspec.UNSET

    inline = await app.act([Step("goto", "/items/1")], snapshot=True)
    assert inline.ok and isinstance(inline.snapshot, str)
    assert "textbox Note" in inline.snapshot and "button Open" in inline.snapshot
    sid = snapshot_id_of(inline.snapshot)
    note_ref = next(line.split()[0] for line in inline.snapshot.splitlines() if "textbox Note" in line)
    steps = [Step("fill", note_ref, "typed"), Step("eval", value="note.value")]
    used = await app.act(steps, snapshot_id=sid)
    assert used.ok and "typed" in used.eval_results[0]

    failed = await app.act([Step("wait", "text:NeverAppears")], snapshot=True)
    assert not failed.ok and isinstance(failed.snapshot, str)
    assert "timed out" in str(failed.error) and "textbox Note" in failed.snapshot


@pytest.mark.parametrize("count", [100, 140])
async def test_default_snapshot_shows_more_controls_and_preserves_its_cursor(
    app: Harness, count: int
) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("".join(f"<button>B{i:03d}</button>" for i in range(count)))
    requests = (Act([Step("check", "role:button:B000", "visible")], snapshot=True), Snapshot())
    for request in requests:
        outcome = await app.browser.execute(request)
        assert not outcome.error
        tree = outcome.result.snapshot if outcome.result else outcome.text
        assert isinstance(tree, str) and "button B099" in tree and len(tree.encode()) <= 5900
        if count == 100:
            assert "next=" not in tree
        else:
            tail = await app.snapshot(cursor=next_cursor(tree), max_lines=200)
            assert snapshot_id_of(tail) == snapshot_id_of(tree) and "next=" not in tail
            assert (await app.act([Step("wait", ref(tail, "button B139"))])).ok


async def test_snapshot_byte_budget_keeps_wide_text_pageable(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    for width in range(120, 132):
        wide = "界" * width
        await app.page.set_content("".join(f"<button>R{i:03d} {wide}</button>" for i in range(30)))
        page = (await app.browser.execute(Snapshot())).text
        assert "next=" in page
        seen = []
        for _ in range(3):
            body = page.split("<untrusted_evidence>\n", 1)[1].split("\n</untrusted_evidence>", 1)[0]
            assert len(body.encode()) <= 5900
            seen.extend(re.findall(r"button R(\d+)", body))
            if "next=" not in body:
                break
            page = await app.snapshot(cursor=next_cursor(page), max_lines=200)
        assert seen == [f"{i:03d}" for i in range(30)]


async def test_removed_panel_interrupts_requested_snapshot(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(
        "<section aria-label='Panel'><button onclick='this.parentElement.remove()'>Close</button></section>"
    )
    tree = await app.snapshot()
    scope = next(line.split()[0] for line in tree.splitlines() if "region Panel" in line)
    result = (
        await app.browser.execute(
            Act(
                [Step("click", "role:button:Close")],
                snapshot=True,
                scope=scope,
                snapshot_id=snapshot_id_of(tree),
            )
        )
    ).result
    assert result and not result.ok and result.steps_completed == 1
    assert result.snapshot is msgspec.UNSET and result.check_failed is msgspec.UNSET
    assert result.error and "fresh snapshot" in result.error and "Never replay" in result.error
    assert not await app.page.get_by_role("region", name="Panel").count()


async def test_short_refs_travel_with_snapshot_id(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(
        "<main><button onclick='hits++'>Count</button><input aria-label='Note'></main>"
        "<script>let hits=0</script>"
    )
    tree = await app.snapshot()
    first, *rows = tree.splitlines()
    snapshot_id = first.removeprefix("snapshot=")
    assert re.fullmatch(r"s\d+", snapshot_id) and not re.search(r"s\d+:", "\n".join(rows))
    short = re.search(r"(e\d+) button Count", tree)
    assert short
    button = short[1]
    assert (await app.act([Step("click", button)], snapshot_id=snapshot_id)).ok
    assert await app.page.evaluate("hits") == 1
    full = f"{snapshot_id}:{button}"
    assert (await app.act([Step("click", full)])).ok
    assert await app.page.evaluate("hits") == 2
    missing = await app.act([Step("click", button)])
    assert not missing.ok and "snapshot_id" in str(missing.error)
    mixed = await app.act([Step("click", "s1:" + button)], snapshot_id=snapshot_id)
    assert not mixed.ok and "snapshot_id" in str(mixed.error)
    main = re.search(r"(?m)^ *(e\d+) main", tree)
    assert main
    scoped = await app.snapshot(scope=main[1], snapshot_id=snapshot_id)
    assert scoped.splitlines()[0] != first and "button Count" in scoped
    with pytest.raises(ValueError, match="Stale reference"):
        await app.snapshot(scope=button, snapshot_id=snapshot_id)
    # A stale snapshot_id stops the whole call, including steps that use no ref.
    stale = await app.act([Step("click", "text:Count"), Step("click", button)], snapshot_id=snapshot_id)
    assert not stale.ok and stale.steps_completed == 0 and "Stale reference (" in str(stale.error)
    assert await app.page.evaluate("hits") == 2
    # snapshot_id is checked only when it gave a short ref its ID, but its format is always checked.
    assert (await app.act([Step("click", "text:Count")], snapshot_id=snapshot_id)).ok
    assert await app.page.evaluate("hits") == 3
    malformed = await app.act([Step("click", "text:Count")], snapshot_id="x")
    assert not malformed.ok and "Copy snapshot_id" in str(malformed.error)
    with pytest.raises(ValueError, match="Copy snapshot_id"):
        await app.snapshot(snapshot_id="x")
    newer = snapshot_id_of(await app.snapshot())
    assert (await app.act([HOME])).ok
    for old in (snapshot_id, newer):
        gone = await app.act([Step("click", "e1")], snapshot_id=old)
        assert not gone.ok and "Stale reference (" in str(gone.error)
    inline = await app.act([HOME], snapshot=True)
    assert isinstance(inline.snapshot, str) and inline.snapshot.startswith("snapshot=s")
    pages = await app.snapshot(max_lines=2)
    cursor = pages.split("next=")[1].split()[0]
    # With a cursor, snapshot_id is ignored and the cursor rules apply.
    with pytest.raises(ValueError, match="Use cursor alone"):
        await app.snapshot(scope="e1", cursor=cursor)
    with pytest.raises(ValueError, match="Use cursor alone"):
        await app.snapshot(scope="e1", cursor=cursor, snapshot_id="x")
    assert (await app.snapshot(cursor=cursor, snapshot_id="x")).splitlines()[0] == pages.splitlines()[0]


async def test_save_role_identity(app: Harness) -> None:
    await app.act([Step("goto", "/counts")])
    await app.page.evaluate("""document.body.innerHTML =
        '<button>Van 12</button><button id="choice">Choice 0</button><button>Leave</button>'""")
    page = nav.ensure_page(app.conn, "/counts")
    for intent, name, stable in (("van", "Van 12", None), ("choice", "Choice 0", "#choice")):
        assert (await app.act([Step("click", f"role:button:{name}", save_as=intent)])).ok
        saved = nav.get_locator(app.conn, page, intent)
        assert saved and (saved.aria_role, saved.aria_name, saved.stable_selector) == ("button", name, stable)
    assert (await app.act([Step("click", "role:button:Leave")])).ok
    assert not nav.get_locator(app.conn, page, "button_leave")


async def test_testid_seed_reuse(app: Harness) -> None:
    await app.act([Step("goto", "/counts")])
    page = nav.ensure_page(app.conn, "/counts")
    seed = SavedLocator(page, "seed_van", test_id="seed_van")
    nav.upsert_locator(app.conn, seed)
    await app.page.evaluate("""document.body.innerHTML =
        '<button data-testid="seed_van" id="van42">Van 12</button>'""")
    result = await app.act([Step("click", "seed_van")])
    assert result.ok and not result.healed_locators
    assert nav.get_locator(app.conn, page, "seed_van") == seed


async def test_slow_mount_seed(app: Harness) -> None:
    await app.act([Step("goto", "/counts")])
    page = nav.ensure_page(app.conn, "/counts")
    nav.upsert_locator(app.conn, SavedLocator(page, "later", test_id="later"))
    await app.page.evaluate("""() => setTimeout(() => {
        document.body.innerHTML = '<button data-testid="later" id="delayed">Later</button>'
    }, 1500)""")
    result = await app.act([Step("click", "later")])
    assert result.ok and not result.healed_locators


async def test_main_frame_ref_shortcuts(app: Harness) -> None:
    from dokimos.browser.snapshot import Snapshot as View

    browser = Mock(spec=Page, frames=[])
    browser.aria_snapshot_json.return_value = [{"ref": "e1", "role": "textbox", "name": "Search"}]
    textbox = browser.get_by_ref.return_value = Mock(spec=Locator)
    textbox.count.return_value = 1
    textbox.evaluate.return_value = [None, ""]
    view = View(browser, count(1))
    search = ref(await view.capture(Snapshot(), []), "textbox Search")
    page = nav.ensure_page(app.conn, "/counts")
    control = await locators.control(view, app.conn, Step("fill", search, "van"), "/counts", page)
    textbox.element_handle.assert_not_called()
    browser.get_by_role.assert_not_called()
    nav.commit_locator(app.conn, control.anchor, control.cached, control.frame)
    assert nav.get_locator(app.conn, page, "textbox_search") == SavedLocator(
        page, "textbox_search", aria_role="textbox", aria_name="Search"
    )


async def test_document_and_frame_lifetime(app: Harness) -> None:
    await app.act([HOME])
    tree = await app.snapshot()
    main = ref(tree, "button Open")
    nested = ref(tree, "button Submit")
    await app.page.evaluate("history.replaceState({}, '', '?filter=blue')")
    await app.page.frame_locator("#form").locator("body").evaluate("() => history.pushState({}, '', '?q=x')")
    assert (await app.act([Step("wait", main), Step("wait", nested)])).ok
    await app.page.locator("#form").evaluate("el => el.remove()")
    assert "Stale reference" in str((await app.act([Step("wait", main)])).error)
    await app.act([Step("goto", "/counts")])
    old = ref(await app.snapshot(), "button 1 New")
    await app.page.reload()
    assert "Stale reference" in str((await app.act([Step("click", old)])).error)
    assert await app.page.evaluate("count") == 1


async def test_source_heading_in_learned_frame(app: Harness, capsys: pytest.CaptureFixture[str]) -> None:
    from dokimos.core.report import load_run
    from test_report import issue, start
    from test_report import record as report

    details = ref(await home_snapshot(app), "button Details")
    assert (await app.act([Step("wait", details)])).ok
    page = nav.ensure_page(app.conn, "/items/:id")
    chain = "#form >> iframe[name=details]"
    assert nav.page_frame(app.conn, page) == chain
    await app.page.frames[-1].set_content("<h1>Open</h1>")
    seed = SavedLocator(page, "heading_open", aria_role="heading", aria_name="Open")
    nav.upsert_locator(app.conn, seed, source=True)
    assert report(start(), "headings") == 0
    for case, method, target, cache in (
        ("C0", "explicit", "role:heading:Open", ()),
        ("C1", "source", "heading_open", ((1, "stored", "heading_open"),)),
        ("C2", "verified", "heading_open", ((1, "reused", "heading_open"),)),
    ):
        token = issue(capsys, case, run="headings")
        result = await app.act([Step("wait", target), Step("check", target, "text=Open")], run_id=token)
        observation = load_run(token).observations(case)[-1]
        record(
            f"heading {method}",
            ms=observation.duration_ms,
            reused=int(result.cache == ((1, "reused", target),)),
        )
        assert result.ok and result.steps_completed == observation.completed == 2, result.error
        assert result.cache == cache and not result.healed_locators
    assert nav.get_locator(app.conn, page, seed.intent) == msgspec.structs.replace(seed, frame_chain=chain)
    assert seed.intent not in nav.control_sources(app.conn, page)[0]


@pytest.mark.parametrize("mount", ["main", "frame", "both", "missing", "pinned"])
async def test_explicit_wait_follows_late_mounts_with_a_saved_frame(app: Harness, mount: str) -> None:
    page = nav.ensure_page(app.conn, "/wait-frame")
    nav.learn_frame(app.conn, page, "#app")
    button = "<button><p>Sample Agency</p></button>"
    main = button if mount == "main" else ""
    frame = button if mount == "frame" else ""
    shell = '<iframe id="app" src="/wait-inner"></iframe>'
    main_json, frame_json = (msgspec.json.encode(content).decode() for content in (main, frame))
    html = (
        shell + "<script>setTimeout(() => "
        f"document.body.insertAdjacentHTML('beforeend', {main_json}), 300)</script>"
    )
    if mount == "both":
        content = msgspec.json.encode(button).decode()
        html = (
            shell + "<script>document.querySelector('#app').addEventListener('load', () => "
            f"setTimeout(() => {{document.querySelector('#app').contentDocument.body.innerHTML={content};"
            f"document.body.insertAdjacentHTML('beforeend', {content});}}, 300))</script>"
        )
    inner = (
        "<body></body>"
        if mount == "both"
        else f"<body><script>setTimeout(() => document.body.innerHTML={frame_json}, 250)</script>"
    )
    await app.page.route("**/wait-frame", lambda route: route.fulfill(content_type="text/html", body=html))
    await app.page.route("**/wait-inner", lambda route: route.fulfill(content_type="text/html", body=inner))
    target = "text:Sample Agency"
    if mount == "pinned":
        target = "agency"
        nav.upsert_locator(
            app.conn, SavedLocator(page, target, "#app", aria_role="button", aria_name="Agency")
        )
    steps = [Step("goto", "/wait-frame"), Step("wait", target), Step("check", target, "visible")]
    async with limited(app, wait_timeout_seconds=0.9) as live:
        outcome = await live.execute(Act(steps, snapshot=True))
    result = outcome.result
    assert result is not None
    if mount in {"main", "frame"}:
        assert result.ok and result.steps_completed == 3, result.error
    elif mount == "both":
        assert not result.ok and "Ambiguous control in page and frame" in str(result.error)
    else:
        root = "stored frame" if mount == "pinned" else "main page and stored frame"
        assert not result.ok and f"timed out in {root}." in str(result.error)
        assert "snapshot=" in str(result.snapshot)


async def test_source_without_frame_rejects_conflicting_page(app: Harness) -> None:
    await home_snapshot(app)
    page = nav.ensure_page(app.conn, "/items/:id")
    nav.learn_frame(app.conn, page, "#form >> iframe[name=details]")
    seed = SavedLocator(page, "details", test_id="deep", aria_role="button", aria_name="Details")
    nav.upsert_locator(app.conn, seed, source=True)
    await app.page.evaluate("""() => {
        window.hits=0
        document.body.insertAdjacentHTML('beforeend',
            '<button data-testid="deep" onclick="hits++">Details</button>')
    }""")
    inner = app.page.frames[-1]
    for content in ("<button data-testid=deep>Details</button>", "<button>Other</button>"):
        await inner.set_content(content + "<script>document.onclick=()=>document.title='clicked'</script>")
        result = await app.act([Step("click", "details")])
        assert not result.ok and not result.cache and "Ambiguous" in str(result.error)
        assert await inner.title() == "" and await app.page.evaluate("hits") == 0
    assert seed.intent in nav.control_sources(app.conn, page)[0]


@pytest.mark.parametrize("role", ["button", None])
async def test_testid_seed_rejects_renamed_button(app: Harness, role: str | None) -> None:
    await home_snapshot(app)
    page = nav.ensure_page(app.conn, "/items/:id")
    nav.learn_frame(app.conn, page, "#form >> iframe[name=details]")
    nav.upsert_locator(app.conn, SavedLocator(page, "read", test_id="deep", aria_role=role), source=True)
    inner = app.page.frames[-1]
    await inner.set_content("<button data-testid=deep onclick=window.hit=true>Read</button>")
    assert (await app.act([Step("wait", "read")])).ok
    await inner.get_by_test_id("deep").evaluate("el => el.innerText = 'Delete'")
    refused = await app.act([Step("click", "read")])
    assert not refused.ok and not refused.cache and not await inner.evaluate("window.hit")


async def test_nested_frame_requires_clear_unique_ancestors(app: Harness) -> None:
    await home_snapshot(app)
    page = nav.ensure_page(app.conn, "/items/:id")
    nav.learn_frame(app.conn, page, "#form >> iframe[name=details]")
    nav.upsert_locator(app.conn, SavedLocator(page, "details", test_id="deep"), source=True)
    outer, inner = app.page.frames[-2:]
    await outer.evaluate("""() => {
        document.body.insertAdjacentHTML('beforeend', '<button data-testid=deep>Details</button>')
    }""")
    click = Step("click", "details")
    for step in (click, Step("click", "role:button:Details")):
        conflict = await app.act([step])
        assert not conflict.ok and not conflict.cache and "Ambiguous" in str(conflict.error)
        assert await inner.get_by_test_id("deep").get_attribute("title") is None
    await outer.get_by_test_id("deep").evaluate("el => el.remove()")
    await app.page.evaluate("""() => {
        document.body.insertAdjacentHTML('beforeend', '<div style="position:fixed;inset:0"></div>')
    }""")
    app.page.set_default_timeout(300)
    blocked = await app.act([click])
    assert not blocked.ok and not blocked.cache
    await app.page.evaluate("""() => {
        document.body.lastElementChild.remove()
        document.body.insertAdjacentHTML('beforeend', '<iframe id=form></iframe>')
    }""")
    duplicate = await app.act([click])
    assert not duplicate.ok and not duplicate.cache
    assert await inner.get_by_test_id("deep").get_attribute("title") is None


async def test_role_is_required_even_when_source_only_knows_the_id(app: Harness) -> None:
    await home_snapshot(app)
    page = nav.ensure_page(app.conn, "/items/:id")
    seed = SavedLocator(page, "form_action", "#form", test_id="v1", aria_role="link")
    nav.upsert_locator(app.conn, seed, source=True)
    app.page.set_default_timeout(300)
    result = await app.act([Step("click", seed.intent)])
    assert not result.ok and not result.cache
    assert await app.page.frame_locator("#form").locator("#save").get_attribute("title") is None


async def test_first_visit_uses_source_label_and_text_in_frame(app: Harness) -> None:
    page = nav.ensure_page(app.conn, "/items/:id")
    for key, selector in (("label_amount", "label:Amount"), ("text_submit", "text:Submit")):
        nav.upsert_locator(app.conn, SavedLocator(page, key, "#form", stable_selector=selector), source=True)
    result = await app.act([HOME, Step("fill", "label_amount", "14"), Step("click", "text_submit")])
    assert result.ok
    panel = app.page.frame_locator("#form")
    assert await panel.locator("#amount").input_value() == "14"
    assert await panel.locator("#save").get_attribute("title") == "sent"


async def test_text_seed_cannot_bypass_approval_on_nested_counted_label(app: Harness) -> None:
    assert (await app.act([Step("goto", "/counts")])).ok
    page = nav.ensure_page(app.conn, "/counts")
    nav.upsert_locator(
        app.conn, SavedLocator(page, "text_alerts", stable_selector="text:Alerts"), source=True
    )
    await app.page.evaluate("""() => {
        document.body.innerHTML='<button onclick="wrong++">3 <span>Alerts</span></button>'
    }""")
    result = await app.act([Step("click", "text_alerts")])
    assert not result.ok and await app.page.evaluate("wrong") == 0


async def test_mapped_record_and_literal_navigation(app: Harness, tmp_path: Path) -> None:
    from dokimos.codemap.sync import sync_repos
    from sample_code import workspace

    cfg = workspace(tmp_path)
    (tmp_path / "web/routes.tsx").write_text("""
        const routes = [{path:"/devices/:deviceId",Component:Device},
                        {path:"/devices/1",Component:New}]
        export function Device() {return <button data-testid="check">Check</button>}
        export function New() {return <input id="note"/>}
    """)
    sync_repos(app.conn, cfg.repos)
    result = await app.act([Step("goto", "/devices/WL-1073"), Step("wait", "check")])
    assert result.ok and result.matched_route == "/devices/:id"
    result = await app.act([Step("goto", "/devices/1"), Step("wait", "note")])
    assert result.ok and result.matched_route == "/devices/1"


async def test_mapped_frame_on_first_visit(app: Harness, tmp_path: Path) -> None:
    from dokimos.codemap.sync import sync_repos
    from sample_code import workspace

    cfg = workspace(tmp_path)
    source = tmp_path / "web/Orders.tsx"
    source.write_text('export const Orders = () => <iframe id="form" />')
    sync_repos(app.conn, cfg.repos)
    visit = Step("goto", "/orders")
    result = await app.act([visit, Step("click", "role:button:Submit")])
    assert result.ok, result.error
    assert await app.page.frame_locator("#form").locator("#save").get_attribute("title") == "sent"
    source.write_text("export const Orders = () => <div/>")
    sync_repos(app.conn, cfg.repos)
    assert (await app.act([visit, Step("wait", "testid:vorders"), Step("wait", "css:#save")])).ok
    await app.page.evaluate("document.body.insertAdjacentHTML('beforeend', '<button>Submit</button>')")
    ambiguous = await app.act([Step("click", "text:Submit")])
    assert not ambiguous.ok and "Ambiguous" in str(ambiguous.error)
    scope = frame_scopes(await app.snapshot())[0]
    assert (await app.act([Step("click", "text:Submit", scope=scope)])).ok


async def test_learn_frame_from_scoped_action_without_save(app: Harness) -> None:
    visit = Step("goto", "/learn-frame")
    assert (await app.act([visit])).ok
    await app.page.frame_locator("#form").frame_locator("iframe").get_by_text("Details").wait_for()
    outer, inner = frame_scopes(await app.snapshot())
    assert (await app.act([Step("click", "text:Submit", scope=outer)])).ok
    assert (await app.act([Step("click", "text:Details", scope=inner)])).ok
    assert (await app.act([visit, Step("wait", "text:Submit"), Step("wait", "text:Open")])).ok


async def test_ui_check_case_evidence_and_partial_batch(app: Harness) -> None:
    passed = await app.act([HOME, Step("check", "role:button:Open", "visible")], screenshot=True)
    assert passed.ok and passed.steps_completed == 2 and passed.snapshot is msgspec.UNSET
    assert passed.screenshot_path and Path(passed.screenshot_path).is_file()
    assert passed.evidence and not any(passed.evidence.values())
    failed = await app.act(
        [Step("click", "testid:check"), Step("check", "css:dialog", "visible"), Step("click", "text:Open")]
    )
    assert not failed.ok and failed.steps_completed == 1
    assert failed.check_failed is True
    assert failed.error and "visible" in failed.error and "check" in failed.error
    assert failed.evidence and failed.evidence["console"] == 1 and failed.evidence["http"] == 2
    assert failed.screenshot_path and Path(failed.screenshot_path).is_file()
    assert not await app.page.locator("dialog").is_visible()


async def test_ui_check_states_and_count(app: Harness) -> None:
    await app.act([HOME])
    await app.page.set_content("""
        <button id="toggle" aria-pressed="true" aria-expanded="true">More</button>
        <input type="checkbox" aria-label="Accept" checked disabled>
        <input type="radio"><div hidden>Hidden</div>
        <ul><li data-row>a</li><li data-row>b</li></ul>
    """)
    toggle = ref(await app.snapshot(), "button More")
    steps = [
        Step("check", toggle, "pressed"),
        Step("check", "role:checkbox:Accept", "checked"),
        Step("check", "text:More", "expanded"),
        Step("check", toggle, "enabled"),
        Step("check", "css:input", "count=2"),
        Step("check", "css:ul > [data-row]", "count=2"),
        Step("check", "css:input[type=checkbox]", "disabled"),
        Step("check", "css:input[type=checkbox]", "checked"),
        Step("check", "css:input[type=radio]", "unchecked"),
        Step("check", "css:div", "hidden"),
    ]
    result = await app.act(steps)
    assert result.ok and result.steps_completed == len(steps) and not result.cache
    for value in ("hidden", "disabled", "unchecked", "count=0", "count=-1", "not-real"):
        result = await app.act([Step("check", toggle, value)])
        assert not result.ok and not result.steps_completed and "not-real" not in str(result.error)


async def test_ui_check_framed_refs_and_missing_cached_control(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.frame_locator("#form").frame_locator("iframe").get_by_text("Details").wait_for()
    tree = await app.snapshot()
    assert "Cached (effects unknown):" not in tree
    scope, submit = frame_scopes(tree)[0], ref(tree, "button Submit")
    assert (await app.act([Step("click", submit, save_as="verify_submit")])).ok
    framed = await app.act(
        [
            Step("check", submit, "enabled"),
            Step("check", "verify_submit", "visible"),
            Step("check", "text:Submit", "text=Submit", scope=scope),
            Step("check", "role:button:Submit", "visible"),
        ]
    )
    assert framed.ok and not framed.cache
    await app.page.frame_locator("#form").locator("#save").evaluate("el => el.remove()")
    steps = [
        Step("check", "verify_submit", "hidden"),
        Step("check", "verify_submit", "count=0"),
        Step("check", submit, "hidden"),
        Step("check", submit, "count=00"),
        Step("check", "testid:v1", "count=0", scope=scope),
        Step("check", "css:#save", "hidden"),
    ]
    async with asyncio.timeout(2):
        outcome = await app.act(steps)
        assert outcome.ok and outcome.steps_completed == len(steps)
        unavailable = await app.act([Step("check", "never_cached", "hidden")])
        assert not unavailable.ok and unavailable.check_failed is msgspec.UNSET
    assert not app.conn.execute(
        "SELECT 1 FROM locator_cache WHERE intent='verify_submit' AND hit_count"
    ).fetchone()


async def test_ui_check_private_values_and_expected_text(app: Harness) -> None:
    await app.act([HOME])
    await app.page.set_content("""
      <h1>On <span>track</span></h1><p>password=buried</p>
      <section><input type="password" value="buried"><textarea>buried</textarea></section>
      <div contenteditable><h2 id="draft">buried</h2><div role="checkbox">buried</div></div>
    """)
    passed = await app.act([Step("check", "css:h1", "text=On track")])
    assert passed.ok and "track" not in str(passed)
    for target, value in (
        ("css:h1", "text=track"),
        ("css:p", "text=password=buried"),
        ("css:input", "text=buried"),
        ("css:textarea", "text=buried"),
        ("css:#draft", "text=buried"),
        ("css:section", "text=buried"),
        ("css:input[value^=b]", "visible"),
        ("css:input:valid", "visible"),
        ("css://input[@value='buried']", "count=1"),
        ("text:buried", "visible"),
        ("text:buried", "count=1"),
        ("role:heading:buried", "visible"),
        ("role:checkbox:buried", "visible"),
        ("text:password=buried", "visible"),
        ("css:div:has-text('buried')", "visible"),
    ):
        failed = await app.act([Step("check", target, value)])
        assert not failed.ok and "buried" not in str(failed) and "track" not in str(failed)
        if value == "text=buried":
            assert failed.check_failed is msgspec.UNSET
    assert not (await app.act([Step("check", "css:h1", "visible", save_as="alias")])).ok


async def test_ui_check_private_seeds_and_absence(app: Harness) -> None:
    await app.act([Step("goto", "/check-draft")])
    await app.page.set_content("""
        <form aria-label="Order"><input><input type="submit" value="Send"></form>
        <div contenteditable><h2>Draft</h2></div>
    """)
    page = nav.ensure_page(app.conn, "/check-draft")
    nav.upsert_locator(app.conn, SavedLocator(page, "draft", stable_selector="text:Draft"))
    for target, value in (
        ("draft", "visible"),
        ("draft", "count=1"),
        ("role:form:Order", "hidden"),
        ("role:button:Send", "count=0"),
        ("role:button:Other", "count=0"),
    ):
        assert not (await app.act([Step("check", target, value)])).ok
    assert (await app.act([Step("check", "role:form:Order", "visible")])).ok


async def test_ui_check_requires_the_whole_framed_identity(app: Harness) -> None:
    details = ref(await home_snapshot(app), "button Details")
    assert (await app.act([Step("wait", details, save_as="details")])).ok
    button = app.page.frames[-1].get_by_test_id("deep")
    await button.evaluate("el => el.removeAttribute('data-testid')")
    for value in ("visible", "count=1", "enabled"):
        mismatch = await app.act([Step("check", "details", value)])
        assert mismatch.check_failed is True and not mismatch.cache
    assert not (await app.act([Step("check", "details", "hidden")])).ok
    await app.page.frames[-1].set_content("<p>Loaded</p>")
    assert (await app.act([Step("check", "details", "visible")])).check_failed is True
    assert (await app.act([Step("check", "details", "hidden")])).ok
    for change in ("el.hidden=true", "el.remove()"):
        await app.page.locator("#form").evaluate("el=>" + change)
        for target in ("details", "testid:deep"):
            result = await app.act([Step("check", target, "count=0")])
            assert not result.ok and result.check_failed is msgspec.UNSET


async def test_ui_check_rejects_replaced_and_conflicting_identity(app: Harness) -> None:
    await app.act([Step("goto", "/check-button")])
    page = nav.ensure_page(app.conn, "/check-button")
    nav.upsert_locator(
        app.conn, SavedLocator(page, "save", test_id="save", aria_role="button", aria_name="Save")
    )
    await app.page.set_content('<button data-testid="save">Delete</button>')
    assert not (await app.act([Step("check", "save", "visible")])).ok
    await app.page.set_content('<button data-testid="save">Delete</button><button>Save</button>')
    for value in ("hidden", "count=0"):
        assert not (await app.act([Step("check", "save", value)])).ok


async def test_ambiguous_frame_is_never_learned(app: Harness) -> None:
    await app.act([Step("goto", "/ambiguous-frames")])
    await app.page.set_content("""
      <iframe srcdoc="<button>First</button>"></iframe>
      <iframe srcdoc="<button>Second</button>"></iframe>
    """)
    await app.page.frame_locator("iframe").first.get_by_text("First").wait_for()
    result = await app.act([Step("click", ref(await app.snapshot(), "button First"))])
    assert result.ok and not result.cache
    page = nav.ensure_page(app.conn, "/ambiguous-frames")
    assert not nav.page_frame(app.conn, page) and not nav.list_locators(app.conn, page)


async def test_reserved_ref_names_cannot_be_saved(app: Harness) -> None:
    await app.act([Step("goto", "/save-control")])
    await app.page.set_content('<button data-testid="e24" onclick="this.remove()">Save</button>')
    result = await app.act([Step("click", "testid:e24", save_as="f1")])
    assert not result.ok and await app.page.locator("button").count() == 1


async def test_live_page_updates_after_source_sync(app: Harness, tmp_path: Path) -> None:
    from dokimos.codemap.sync import sync_repos
    from sample_code import workspace

    cfg = workspace(tmp_path)
    routes = tmp_path / "web/routes.tsx"
    routes.write_text(
        'const routes = [{path:"/devices/:deviceId",Component:Device}]; export function Device() {}'
    )
    sync_repos(app.conn, cfg.repos)
    assert (await app.act([Step("goto", "/devices/new")])).matched_route == "/devices/:id"
    routes.write_text(routes.read_text().replace(":deviceId", "new"))
    sync_repos(app.conn, cfg.repos)
    assert (await app.act([Step("wait", "testid:check")])).matched_route == "/devices/new"


async def test_ui_check_counts_all_matches_of_saved_selector(app: Harness) -> None:
    await app.act([Step("goto", "/count-matches")])
    await app.page.set_content("<button>Buy</button><button>Buy</button>")
    page = nav.ensure_page(app.conn, "/count-matches")
    nav.upsert_locator(app.conn, SavedLocator(page, "buy", aria_role="button", aria_name="Buy"))
    result = await app.act([Step("check", "buy", "count=2")])
    assert result.ok and not result.cache


@pytest.mark.parametrize("path", ["/login", "/login/return"])
async def test_same_host_login_stops_batch(app: Harness, path: str) -> None:
    result = await app.act([HOME, Step("goto", path), HOME], screenshot=True)
    assert result.auth_expired and result.steps_completed == 1
    assert not app.is_open and not result.screenshot_path
    assert result.error and "step 2" in result.error and "login" in result.error


async def test_idle_login_interrupts_snapshot(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.evaluate("history.replaceState({}, '', '/sign-in?private')")
    with pytest.raises(ValueError, match="login.*idle") as caught:
        await app.snapshot()
    assert "private" not in str(caught.value) and not app.is_open
    assert re.search(r"\d{2}:\d{2}:\d{2} UTC", str(caught.value))


STATUS_TABLES = """
    <table aria-label="History"><tr><td>Pending</td></tr></table>
    <table aria-label="Current"><tr aria-label="Open"><td>Open</td></tr></table>"""


@pytest.mark.parametrize("position", [1, 2])
async def test_ambiguous_table_check_stops_before_the_first_step(
    app: Harness, capsys: pytest.CaptureFixture[str], position: int
) -> None:
    from test_report import issue, record, start

    await home_snapshot(app)
    await app.page.frames[-1].set_content(STATUS_TABLES)
    tree = await app.snapshot()
    scope = frame_scopes(tree)[-1]
    first = Step("check", ref(tree, "cell Open"), "visible")
    broad = Step("check", "css:table[aria-label] tbody tr", "visible", scope)
    run = f"ambiguous-tables-{position}"
    assert record(start(), run) == 0
    steps = [first, broad] if position == 2 else [broad]
    token = issue(capsys, run=run)
    failed = await app.act(steps, run_id=token, screenshot=True)
    assert not failed.ok and failed.steps_completed == 0, failed
    assert f"Step {position}" in str(failed.error) and not failed.screenshot_path
    assert "same batch ID" in str(failed.error)
    row = ref(await app.snapshot(), "row Open")
    result = await app.act([Step("check", row, "visible")], run_id=token, screenshot=True)
    assert result.ok and result.screenshot_path


async def test_explicit_counts_and_unique_checks_in_the_same_frame(app: Harness) -> None:
    await home_snapshot(app)
    await app.page.frames[-1].set_content(STATUS_TABLES)
    scope = frame_scopes(await app.snapshot())[-1]
    count = Step("check", "css:table[aria-label] tbody tr", "count=2", scope)
    current = Step("check", "css:table[aria-label=Current] tbody tr", "visible", scope)
    result = await app.act([count, current])
    assert result.ok and result.steps_completed == 2


async def test_duplicate_rows_in_one_frame_need_the_intended_table(app: Harness) -> None:
    await home_snapshot(app)
    frame = app.page.frames[-1]
    await frame.set_content("""
        <table aria-label="History"><tr aria-label="Status"><td>Open</td></tr></table>
        <table aria-label="Current"><tr aria-label="Status"><td>Open</td></tr></table>""")
    scope = frame_scopes(await app.snapshot())[-1]
    broad = await app.act([Step("check", "css:table tbody tr", "visible", scope)])
    assert not broad.ok and "UI check unavailable" in str(broad.error)
    tree = await app.snapshot()
    rows = re.findall(r"(s\d+:f\d+e\d+) row Status", long_refs(tree))
    assert len(rows) == 2 and tree.index("table History") < tree.index("table Current")
    await frame.locator("table[aria-label=History] td").evaluate("el => el.textContent = 'Closed'")
    stale = await app.act([Step("check", rows[0], "visible")])
    assert not stale.ok and "Stale reference" in str(stale.error)
    proof = await app.act([Step("check", rows[1], "visible")], screenshot=True)
    assert proof.ok and proof.screenshot_path


@pytest.mark.parametrize("check", ["hidden", "count=0"])
async def test_checking_a_vanished_ref_requires_the_snapshot_that_listed_it(app: Harness, check: str) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <button>Row A</button><button id="row-b">Row B</button>
        <button onclick="document.querySelector('#row-b').remove()">Remove</button>
    """)
    previous = ref(await app.snapshot(), "button Row B")
    assert (await app.act([Step("click", "role:button:Remove")])).ok
    assert (await app.act([Step("check", previous, check)])).ok

    current = snapshot_id_of(await app.snapshot())
    for token, snapshot_id in ((previous, None), (previous, current), (previous.split(":")[1], current)):
        refused = await app.act([Step("check", token, check)], snapshot_id=snapshot_id)
        assert not refused.ok and refused.steps_completed == 0
        assert "stable selector" in str(refused.error) and "verified scope" in str(refused.error)
    assert (await app.act([Step("check", "testid:row-b", check)])).ok


async def test_batch_rejects_stale_and_recycled_refs_before_click(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
      <button onclick="hits++">First</button>
      <table><tr aria-label="Order"><td id="record">Alpha</td>
        <td><button onclick="hits++">Edit</button></td></tr></table>
      <script>let hits=0</script>""")
    old = ref(await app.snapshot(), "button Edit")
    partial = await app.snapshot(max_lines=1)
    unlisted = snapshot_id_of(partial) + ":" + old.split(":")[1]
    assert "Unlisted" in str((await app.act([Step("click", unlisted)])).error)
    tree = await app.snapshot()
    current = ref(tree, "button Edit")
    for bad in (Step("click", old), Step("wait", "text:First", scope=old)):
        result = await app.act([Step("click", "text:First"), bad])
        assert result.steps_completed == 0 and snapshot_id_of(tree) in str(result.error)
    assert (await app.act([Step("wait", current)])).ok
    scoped = await app.snapshot(scope=ref(tree, "cell\n"))
    current = ref(scoped, "button Edit")
    assert (await app.act([Step("wait", current)])).ok
    await app.page.evaluate("document.querySelector('#record').textContent='Beta'")
    for last in (Step("click", current), Step("check", current, "hidden"), Step("check", current, "count=0")):
        recycled = await app.act([Step("click", "text:First"), last])
        assert recycled.steps_completed == 0 and "Stale reference" in str(recycled.error)
    assert await app.page.evaluate("hits") == 0
    fresh = ref(await app.snapshot(), "button Edit")
    changed = await app.act(
        [Step("eval", value="document.querySelector('td button').textContent='New'; 0"), Step("click", fresh)]
    )
    assert changed.steps_completed == 1 and "Stale reference" in str(changed.error)
    assert await app.page.evaluate("hits") == 0


ENTRY = """<input aria-label="Start" value="{start}">
    <input aria-label="End"><select aria-label="Kind"><option>Late</option><option>Early</option></select>
    <button onclick="hits++">Save</button>"""
ENTRY_FORMS = dict(
    plain="<div>{}</div>",
    listitem="<ul><li>Order {}</li></ul>",
    row="<table><tr><td>Order {}</td></tr></table>",
    cells="<table><tr><td>Order</td><td>{}</td></tr></table>",
    nested="<table><tr><td><ul><li>{}</li></ul></td></tr></table>",
)


async def entry_form(app: Harness, form: str, start: str = "") -> dict[str, str]:
    """Show one entry form in a frame and return the Refs of its controls by name."""
    assert (await app.act([HOME])).ok
    await app.page.set_content("<iframe srcdoc='<p>Form</p>'></iframe>")
    html = ENTRY_FORMS[form].format(ENTRY.format(start=start))
    await app.page.frames[-1].set_content("<script>var hits = 0</script>" + html)
    tree = await app.snapshot()
    labels = dict(Start="textbox Start", End="textbox End", Kind="combobox Kind", Save="button Save")
    return {name: ref(tree, label) for name, label in labels.items()}


async def test_several_entries_in_a_plain_form_run_in_one_batch(app: Harness) -> None:
    refs = await entry_form(app, "plain", "8")
    entries = [Step("fill", refs["Start"], "9"), Step("fill", refs["End"], "17")]
    choice = Step("select", refs["Kind"], "Early")
    result = await app.act([*entries, Step("wait", refs["Start"]), choice, Step("click", refs["Save"])])
    assert result.ok, result
    assert await app.page.frames[-1].evaluate("hits") == 1


@pytest.mark.parametrize(
    ("form", "start"),
    [("listitem", ""), ("row", "8"), ("cells", ""), ("cells", "8"), ("nested", "")],
)
async def test_a_row_takes_one_entry_for_each_snapshot(app: Harness, form: str, start: str) -> None:
    refs = await entry_form(app, form, start)
    frame = app.page.frames[-1]
    fill, choose = Step("fill", refs["Start"], "9"), Step("select", refs["Kind"], "Early")
    actions = [Step(op, refs["Save"]) for op in ("click", "hover")]
    actions += [Step("fill", refs["End"], "17"), choose, Step("press", refs["Start"], "Enter")]
    for action in actions:
        whole = await app.act([fill, action])
        assert whole.steps_completed == 0 and "fresh Snapshot" in str(whole.error)
    assert await frame.get_by_label("Start").input_value() == start
    written = await app.act([fill, Step("wait", refs["Start"]), Step("check", refs["Save"], "visible")])
    assert written.ok, written
    for action in actions:
        later = await app.act([action])
        assert later.steps_completed == 0 and "fresh Snapshot" in str(later.error)
    choose = Step("select", ref(await app.snapshot(), "combobox Kind"), "Early")
    chosen = await app.act([choose, Step("wait", str(choose.target))])
    assert chosen.ok, chosen
    assert (await app.act([Step("click", ref(await app.snapshot(), "button Save"))])).ok
    assert await frame.evaluate("hits") == 1 and await frame.get_by_label("End").input_value() == ""


async def test_an_entry_covers_every_row(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""<ul><li><input aria-label="Order"><button>Send</button>
        <ul><li><input aria-label="Item"></li><li><button>Other</button></li></ul></li></ul>""")
    tree = await app.snapshot()
    order, item = ref(tree, "textbox Order"), ref(tree, "textbox Item")
    send, other = ref(tree, "button Send"), ref(tree, "button Other")
    for entry, target in ((item, send), (order, other), (item, other)):
        refused = await app.act([Step("fill", entry, "x"), Step("click", target)])
        assert refused.steps_completed == 0 and "fresh Snapshot" in str(refused.error)


async def test_an_entry_through_a_selector_leaves_its_row_stale(app: Harness) -> None:
    await entry_form(app, "cells")
    tree = await app.snapshot()
    fill = Step("fill", "role:textbox:Start", "9", scope=frame_scopes(tree)[0])
    result = await app.act([fill, Step("click", ref(tree, "button Save"))])
    assert result.steps_completed == 0 and "fresh Snapshot" in str(result.error)


RECYCLED = dict(
    unfilled="document.querySelector('[aria-label=End]').value = 'Other'",
    selected="document.querySelector('select').value = 'Early'",
    filled="document.querySelector('[aria-label=Start]').value = 'Other'",
    text="document.querySelector('td').textContent = 'Other'",
    replaced="const old = document.querySelector('[aria-label=Start]'); old.replaceWith(old.cloneNode())",
)


@pytest.mark.parametrize("own_fill", [False, True])
@pytest.mark.parametrize("change", RECYCLED)
async def test_a_recycled_row_is_refused_even_when_only_a_field_differs(
    app: Harness, change: str, own_fill: bool
) -> None:
    refs = await entry_form(app, "cells", "8")
    if own_fill:
        assert (await app.act([Step("fill", refs["Start"], "9")])).ok
    frame = app.page.frames[-1]
    await frame.evaluate(RECYCLED[change])
    for target in dict(filled=("Save", "Start"), replaced=("Start",)).get(change, ("Save",)):
        for op in ("wait",) if own_fill else ("click", "wait"):
            stale = await app.act([msgspec.convert(dict(op=op, target=refs[target]), Step)])
            assert "Stale reference (changed)" in str(stale.error) and stale.steps_completed == 0
    assert await frame.evaluate("hits") == 0


async def test_a_cancelled_entry_keeps_the_record_locked(
    app: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    """The page stalls right after the fill, so the read that follows it is still waiting."""
    from test_report import issue, record, start

    run = "cancelled-entry"
    assert record(start(), run) == 0
    refs = await entry_form(app, "cells")
    entry = app.page.frames[-1].get_by_label("Start")
    await entry.evaluate("""el => { el.oninput = () => setTimeout(() => {
        console.info('stalled');
        for (const end = performance.now() + 1500; performance.now() < end;);
    }); }""")
    # Fill checks skip a value over 1,000 characters.
    value = "9" * 1001
    async with app.page.expect_console_message(lambda message: message.text == "stalled"):
        fill = Step("fill", refs["Start"], value)
        call = asyncio.create_task(app.act([fill], run_id=issue(capsys, run=run)))
    await asyncio.sleep(0.2)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    assert await entry.input_value() == value
    assert record(dict(kind="batch", case="C0", attempt=1, revision="abc", record="item1"), run) == 1
    assert "Record locked by an uncertain action" in capsys.readouterr().err


async def test_a_new_snapshot_ends_the_allowance_for_an_earlier_entry(app: Harness) -> None:
    refs = await entry_form(app, "cells")
    assert (await app.act([Step("fill", refs["Start"], "9")])).ok
    tree = await app.snapshot()
    save, scope = ref(tree, "button Save"), frame_scopes(tree)[0]
    frame = app.page.frames[-1]
    await frame.evaluate(RECYCLED["filled"])
    assert (await app.act([Step("fill", "role:textbox:End", "17", scope=scope)])).ok
    stale = await app.act([Step("click", save)])
    assert "Stale reference" in str(stale.error) and stale.steps_completed == 0
    assert await frame.evaluate("hits") == 0


MOVED = "resh Snapshot|new snapshot|snapshot=true"
RECORDS = """<input aria-label="Search" type="search"><table><tbody></tbody></table><script>
    var sent = [], order = {records}, resort = {resort}, typed = {typed};
    const body = document.querySelector('tbody');
    const show = () => order.forEach((record, i) => {{
        const row = body.rows[i], entry = row.querySelector('input,select');
        if (record.label) row.setAttribute('aria-label', record.label);
        row.cells[0].textContent = record.hidden || '';
        if (!typed) entry.value = record.name;
    }});
    order.forEach((_, i) => {{
        const row = body.insertRow();
        row.innerHTML = '<td hidden></td><td>{entry}</td><td><button>Send</button></td>';
        row.querySelector('button').onclick = () => sent.push(order[i].id);
        const entry = row.querySelector('input,select');
        entry.value = order[i].name;
        entry.oninput = () => {{ order[i].name = entry.value; resort(show); }};
    }});
    show();
</script>"""
NAME_FIELD = '<input aria-label="Name">'
NAME_SELECT = """<select aria-label="Name"><option>Alpha</option><option>Bravo</option>
    <option>Zulu</option></select>""".replace("\n", "")
NOW = "show => { order.reverse(); show(); }"
LATER = "show => setTimeout(() => { order.reverse(); show(); }, 150)"
SOON = "show => setTimeout(() => {{ order.reverse(); show(); }}, {})"
HIDDEN = [dict(id=n, name=n, hidden="Hidden " + n) for n in ("Alpha", "Bravo")]
PLAIN = [dict(id=n, name=n) for n in ("Alpha", "Bravo")]
LABELS = [dict(id=n, name=n, label="Record " + n) for n in ("Alpha", "Bravo")]


ENTRY_CASES = [
    pytest.param(PLAIN, NOW, "Zulu", {}, id="same-rows"),
    pytest.param([dict(r, name="Same") for r in LABELS], NOW, "Zulu", {}, id="labelled-rows"),
    pytest.param(PLAIN, LATER, "Zulu", dict(search=True), id="later-then-search"),
    pytest.param(PLAIN, NOW, "Bravo", {}, id="equal-values"),
    pytest.param(PLAIN, NOW, "Zulu", dict(entry=NAME_SELECT), id="select"),
    pytest.param(HIDDEN, NOW, "Zulu", dict(typed=True), id="hidden-text"),
]


async def row_actions(
    app: Harness,
    records: list[dict[str, str]],
    resort: str,
    value: str,
    options: dict[str, Any],
) -> tuple[list[Step], tuple[Step, Step]]:
    assert (await app.act([HOME])).ok
    entry = str(options.get("entry", NAME_FIELD))
    await app.page.set_content(
        RECORDS.format(
            records=msgspec.json.encode(records).decode(),
            resort=resort,
            typed=str("typed" in options).lower(),
            entry=" ".join(entry.split()),
        )
    )
    tree = await app.snapshot()
    names = re.findall(r"(s\d+:e\d+) (?:textbox|combobox) Name", long_refs(tree))
    sends = re.findall(r"(s\d+:e\d+) button Send", long_refs(tree))
    steps = [Step("select" if entry == NAME_SELECT else "fill", names[0], value)]
    if resort == LATER:
        steps.append(Step("eval", value="new Promise(done => setTimeout(() => done(0), 300))"))
    if "search" in options:
        steps.append(Step("fill", ref(tree, "searchbox Search"), "x"))
    again = msgspec.structs.replace(steps[0], value="Alpha")
    return steps, (Step("click", sends[0]), again)


@pytest.mark.parametrize(("records", "resort", "value", "options"), ENTRY_CASES)
async def test_a_batch_is_refused_before_the_row_is_edited(
    app: Harness,
    records: list[dict[str, str]],
    resort: str,
    value: str,
    options: dict[str, Any],
) -> None:
    steps, actions = await row_actions(app, records, resort, value, options)
    for action in actions:
        result = await app.act([*steps, action])
        assert result.steps_completed == 0 and re.search(MOVED, str(result.error))
        assert await app.page.evaluate("[order, sent]") == [records, []]


@pytest.mark.parametrize(
    ("records", "resort", "value", "options"),
    ENTRY_CASES
    + [
        pytest.param(PLAIN, LATER, "Zulu", {}, id="later"),
        *(pytest.param(PLAIN, SOON.format(ms), "Zulu", {}, id=f"after-{ms}-ms") for ms in (10, 20, 40)),
        pytest.param(PLAIN, LATER, "Bravo", {}, id="equal-values-later"),
        pytest.param(LABELS, NOW, "Bravo", {}, id="label-repeats-the-value"),
        pytest.param(PLAIN, NOW, "Bravo", dict(entry=NAME_SELECT), id="select-equal-values"),
        pytest.param(LABELS, NOW, "Bravo", dict(entry=NAME_SELECT), id="select-label-repeats-the-value"),
        pytest.param(HIDDEN, LATER, "Zulu", dict(typed=True), id="hidden-text-later"),
    ],
)
async def test_a_row_re_sorted_by_its_own_entry_never_sends_another_record(
    app: Harness,
    records: list[dict[str, str]],
    resort: str,
    value: str,
    options: dict[str, Any],
) -> None:
    steps, actions = await row_actions(app, records, resort, value, options)
    assert (await app.act(steps)).ok
    for action in actions:
        result = await app.act([action])
        assert result.steps_completed == 0 and re.search(MOVED, str(result.error))
    await app.page.wait_for_function("order[0].id === 'Bravo'", timeout=2000)
    assert await app.page.evaluate("order") == [records[1], records[0] | dict(name=value)]
    assert await app.page.evaluate("sent") == []


MOVING = """<div id="list"></div><aside id="pane"></aside><script>{{
    var sent = [], order = ['Pump A', 'Pump B'], stored = {{}};
    const shape = {shape}, list = document.querySelector('#list'), slots = [];
    list.innerHTML = shape.map(([open, close]) => open + '<h3></h3><input aria-label="Note">' +
        ({pinned} ? '' : '<button>Start</button>') + close).join('');
    if ({pinned}) document.querySelector('#pane').innerHTML = '<button>Start</button>'.repeat(2);
    const heads = document.querySelectorAll('h3'), starts = document.querySelectorAll('button');
    const show = () => heads.forEach((head, i) => {{
        head.textContent = order[i];
        if ({named}) list.querySelectorAll('input')[i].setAttribute('aria-label', 'Note for ' + order[i]);
    }});
    const send = i => sent.push(order[i]);
    starts.forEach((start, i) => start.onclick = () => send(i));
    document.querySelectorAll('input').forEach((entry, i) => {{
        entry.onkeydown = event => event.key === 'Enter' && send(i);
        entry.oninput = () => {{
            stored[order[i]] = entry.value;
            setTimeout(() => {{ order.reverse(); show(); }}, {delay});
        }};
    }});
    show();
}}</script>"""
SHAPES = dict(
    rows=["<table><tr><td>", "</td></tr></table>"],
    items=["<ul><li>", "</li></ul>"],
    cards=["<article>", "</article>"],
    boxes=["<div>", "</div>"],
    pinned=["<div>", "</div>"],
)


def frame_text(html: str) -> str:
    return "<iframe srcdoc='" + html.replace("&", "&amp;").replace("'", "&#39;") + "'></iframe>"


ALL_ACTIONS = ("enter", "field", "first", "second", "css")


@pytest.mark.parametrize("one_batch", [True, False], ids=["one-batch", "two-calls"])
@pytest.mark.parametrize(
    ("shape", "delay", "framed", "actions"),
    [
        ("rows", 1, False, ALL_ACTIONS),
        ("items", 40, False, ("enter",)),
        ("cards", 1, False, ("field",)),
        ("cards", 40, True, ALL_ACTIONS),
        ("boxes", 20, False, ("first",)),
        ("pinned", 10, False, ("second",)),
        ("pinned", 40, True, ("css",)),
    ],
)
async def test_nothing_reaches_a_record_that_an_entry_moved(
    app: Harness, shape: str, delay: int, framed: bool, actions: tuple[str, ...], one_batch: bool
) -> None:
    """The page keeps each element in place and shows another record in it."""
    html = MOVING.format(
        shape=msgspec.json.encode([SHAPES[shape]] * 2).decode(),
        pinned=str(shape == "pinned").lower(),
        named="false",
        delay=delay,
    )
    assert (await app.act([HOME])).ok
    for by_ref in (True, False):
        for name in actions:
            await app.page.set_content(frame_text(html) if framed else html)
            frame = app.page.frames[-1]
            await frame.locator("button").first.wait_for()
            tree = await app.snapshot()
            notes = re.findall(r"(s\d+:\w+) textbox Note", long_refs(tree))
            starts = re.findall(r"(s\d+:\w+) button Start", long_refs(tree))
            scope = frame_scopes(tree)[0] if framed else None
            action = {
                "enter": Step("press", value="Enter"),
                "field": Step("press", notes[0], "Enter"),
                "first": Step("click", starts[0]),
                "second": Step("click", starts[1]),
                "css": Step("click", "css:button >> nth=0", scope=scope),
            }[name]
            entry = Step("fill", notes[0], "9")
            if not by_ref:
                entry = Step("fill", "css:input >> nth=0", "9", scope=scope)
            if not one_batch:
                assert (await app.act([entry])).ok
            refused = await app.act([entry, action] if one_batch else [action])
            assert refused.steps_completed == 0, (by_ref, action)
            assert re.search(MOVED, str(refused.error))
            if not one_batch:
                await frame.wait_for_function("order[0] === 'Pump B'", timeout=2000)
            assert await frame.evaluate("sent") == []
            assert await frame.evaluate("stored") == ({} if one_batch else {"Pump A": "9"})


@pytest.mark.parametrize("burst", [False, True], ids=["settled", "burst"])
@pytest.mark.parametrize("shape", ["cards", "boxes", "pinned"])
async def test_a_second_entry_never_reaches_a_moved_record(app: Harness, shape: str, burst: bool) -> None:
    """A repeated card makes the batch ambiguous even when each field has its own name."""
    assert (await app.act([HOME])).ok
    html = MOVING.format(
        shape=msgspec.json.encode([SHAPES[shape]] * 2).decode(),
        pinned=str(shape == "pinned").lower(),
        named="true",
        delay=1,
    )
    await app.page.set_content(html)
    tree = await app.snapshot()
    first, second = (ref(tree, f"textbox Note for Pump {name}") for name in "AB")
    steps = [Step("fill", first, "9"), Step("fill", second, "7")]
    stopped = (await app.browser.execute(Act(steps, burst=burst))).result
    assert await app.page.evaluate("stored") == {}
    assert stopped and stopped.error and stopped.steps_completed == 0
    assert re.search(MOVED, stopped.error), stopped.error


async def test_tab_in_another_section_is_not_a_key_on_the_entered_field(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <section aria-label="Pump A"><input aria-label="Note" onkeydown="keys.push('A')"></section>
        <section aria-label="Pump B"><input aria-label="Note" onkeydown="keys.push('B')"></section>
        <script>var keys = []</script>""")
    tree = await app.snapshot()
    note = "role:textbox:Note"
    entry = Step("fill", note, "pump", scope=ref(tree, "region Pump A"))
    tab = Step("press", note, "Tab", scope=ref(tree, "region Pump B"))
    refused = await app.act([entry, tab])
    assert refused.steps_completed == 0 and "fresh Snapshot" in str(refused.error)
    assert await app.page.evaluate("keys") == []


@pytest.mark.parametrize("op", ["fill", "press"])
@pytest.mark.parametrize("by", ["ref", "css"])
async def test_a_stale_field_is_refused_before_focus_can_lock_its_record(
    app: Harness, op: Literal["fill", "press"], by: str
) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <input aria-label="Search" oninput="note.ariaLabel='Note for Pump B'">
        <input id="note" aria-label="Note for Pump A" onfocus="locked.push(this.ariaLabel)">
        <script>var locked = []</script>""")
    tree = await app.snapshot()
    note = ref(tree, "textbox Note for Pump A") if by == "ref" else "css:#note"
    stopped = await app.act([Step("fill", ref(tree, "textbox Search"), "pump"), Step(op, note, "7")])
    assert stopped.error and stopped.steps_completed == int(op == "fill")
    assert await app.page.evaluate("[locked, document.activeElement.ariaLabel, note.value]") == [
        [],
        "Search" if op == "fill" else None,
        "",
    ]


@pytest.mark.parametrize("delay", [0, 1, 20])
async def test_a_picker_opens_and_saves_the_requested_value_once(app: Harness, delay: int) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(f"""
        <input aria-label="Name">
        <input aria-label="Date" onfocus="opens++; calendar.hidden=false; setTimeout(()=>day.focus(),{delay})"
            onblur="saves.push(this.value)">
        <div id="calendar" hidden><button id="day">Today</button></div>
        <script>var saves = [], opens = 0</script>""")
    tree = await app.snapshot()
    value = "2026-12-22"
    result = await app.act(
        [Step("fill", ref(tree, "textbox Name"), "Builder"), Step("fill", ref(tree, "textbox Date"), value)]
    )
    await app.page.wait_for_function("() => document.activeElement === day")
    assert await app.page.evaluate("[opens, saves]") == [1, [value]]
    assert result.ok and result.steps_completed == 2


@pytest.mark.parametrize(
    ("first", "last"),
    [
        ('onchange="end.value=this.value"', 'onfocus="this.select()"'),
        ("", """value="$26.13" onfocus="this.value=this.value.replace('$','');this.select()" """),
        ("", """value="0" onfocus="if(this.value==='0') this.value=''" """),
    ],
    ids=["default", "currency", "clear"],
)
async def test_a_form_that_formats_on_focus_keeps_its_record_usable(
    app: Harness, capsys: pytest.CaptureFixture[str], first: str, last: str
) -> None:
    from test_report import issue, record, start

    run = "defaults"
    assert record(start(), run) == 0
    assert (await app.act([HOME])).ok
    await app.page.set_content(f"""
        <input id="first" aria-label="Start" {first}><input id="end" aria-label="End" {last}>
        <button onclick="saves.push([first.value,end.value])">Submit</button><script>var saves=[]</script>""")
    tree = await app.snapshot()
    end = ref(tree, "textbox End")
    steps = [
        Step("fill", ref(tree, "textbox Start"), "9"),
        Step("fill", end, "17"),
        Step("check", end, "retained"),
        Step("click", ref(tree, "button Submit")),
    ]
    result = await app.act(steps, run_id=issue(capsys, run=run))
    assert result.ok and result.steps_completed == len(steps), result.error
    assert await app.page.evaluate("saves") == [["9", "17"]]
    assert record(dict(kind="batch", case="C0", attempt=1, revision="abc", record="item1"), run) == 0


@pytest.mark.parametrize("op", ["fill", "press"])
@pytest.mark.parametrize(
    "change",
    [
        "end.ariaLabel='Other'",
        "end.outerHTML=end.outerHTML",
        "other.focus()",
        "other.after(end)",
        "heading.textContent='Order B'",
        "queueMicrotask(()=>other.focus())",
    ],
    ids=["renamed", "replaced", "redirected", "moved", "heading", "queued"],
)
async def test_a_field_that_changes_on_focus_receives_no_entry(
    app: Harness, op: Literal["fill", "press"], change: str
) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(f"""
        <h2 id="heading">Order A</h2>
        <input aria-label="Start"><input id="end" aria-label="End" onfocus="opens++; {change}">
        <input id="other" aria-label="Other">
        <script>var opens=0, sent=[];
        document.onkeydown = document.oninput = e => sent.push(e.target.ariaLabel)</script>""")
    tree = await app.snapshot()
    result = await app.act([Step("fill", ref(tree, "textbox Start"), "9"), Step(op, "css:#end", "7")])
    expected = [1, ["Start"]] if op == "fill" else [0, []]
    assert await app.page.evaluate("[opens,sent]") == expected
    assert result.steps_completed == int(op == "fill") and re.search(MOVED, str(result.error))


@pytest.mark.parametrize(
    ("field", "enabled"),
    [
        ('<div role="textbox" contenteditable>Old</div>', ""),
        ("<input readonly>", "setTimeout(()=>detail.readOnly=false,350)"),
        ("<input disabled>", "setTimeout(()=>detail.disabled=false,350)"),
        ("<textarea>Old</textarea>", ""),
    ],
    ids=["rich-text", "readonly", "disabled", "textarea"],
)
async def test_a_form_waits_for_the_next_editor_before_moving_focus(
    app: Harness, field: str, enabled: str
) -> None:
    assert (await app.act([HOME])).ok
    detail = field.replace(">", ' id="detail" aria-label="Detail">', 1)
    await app.page.set_content(f"""
        <input aria-label="Name" oninput="{enabled}">{detail}
        <button onclick="sent.push(detail.value ?? detail.innerText)">Save</button>
        <script>var sent=[]</script>""")
    tree = await app.snapshot()
    steps = [
        Step("fill", ref(tree, "textbox Name"), "Alex"),
        Step("fill", ref(tree, "textbox Detail"), "Hi"),
        Step("click", ref(tree, "button Save")),
    ]
    result = await app.act(steps)
    assert result.ok and await app.page.evaluate("sent") == ["Hi"], result.error


async def test_separate_fieldsets_can_share_one_submit(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <fieldset><legend>Personal</legend><input aria-label="Name" id="who"></fieldset>
        <fieldset><legend>Location</legend><input aria-label="Address" id="street"></fieldset>
        <button onclick="sent.push([who.value,street.value])">Submit</button>
        <script>var sent=[]</script>""")
    tree = await app.snapshot()
    steps = [
        Step("fill", ref(tree, "textbox Name"), "Alex"),
        Step("fill", ref(tree, "textbox Address"), "Oak"),
        Step("click", ref(tree, "button Submit")),
    ]
    result = await app.act(steps)
    assert result.ok and await app.page.evaluate("sent") == [["Alex", "Oak"]], result.error


async def test_a_combobox_does_not_excuse_a_visible_duplicate_option(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <input aria-label="Note"><button role="combobox" aria-label="Color">Choose</button>
        <ul role="listbox"><li role="option">Red</li><li role="option">Red</li></ul>""")
    tree = await app.snapshot()
    steps = [
        Step("fill", ref(tree, "textbox Note"), "Example"),
        Step("click", ref(tree, "combobox Color")),
        Step("click", ref(tree, "option Red")),
    ]
    result = await app.act(steps)
    assert result.steps_completed == 0 and "fresh Snapshot" in str(result.error)
    assert await app.page.get_by_label("Note").input_value() == ""


@pytest.mark.parametrize("key", ["Tab", "Shift+Tab"])
async def test_tab_cannot_save_a_sorted_row(app: Harness, key: str) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <table><tr><td id="order">A</td><td><input aria-label="Quantity" value="5"
            oninput="order.textContent='B'" onchange="saves.push([order.textContent,this.value])"></td></tr>
        <tr><td>B</td><td><input aria-label="Quantity" value="7"></td></tr></table>
        <script>var saves=[]</script>""")
    quantity = ref(await app.snapshot(), "textbox Quantity")
    result = await app.act([Step("fill", quantity, "9"), Step("press", quantity, key)], snapshot=True)
    assert await app.page.evaluate("[order.textContent,saves]") == ["A", []]
    assert result.steps_completed == 0 and "fresh Snapshot" in str(result.error)


@pytest.mark.parametrize("action", ["fill", "Tab", "Enter", "untargeted"])
async def test_a_reused_editor_cannot_act_under_a_different_heading(app: Harness, action: str) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <h2 id="heading">Order A</h2><input aria-label="Quantity" value="5"
            oninput="log.push(heading.textContent); heading.textContent='Order B'"
            onkeydown="log.push(event.key)" onchange="log.push('saved')">
        <script>var log=[]</script>""")
    quantity = ref(await app.snapshot(), "textbox Quantity")
    last = Step("press", quantity, action)
    if action == "fill":
        last = Step("fill", quantity, "11")
    if action == "untargeted":
        last = Step("press", value="Enter")
    result = await app.act([Step("fill", quantity, "9"), last])
    expected = ["Order A"] if action == "untargeted" else []
    assert await app.page.evaluate("log") == expected
    assert result.steps_completed == len(expected) and "fresh Snapshot" in str(result.error)


@pytest.mark.parametrize("handler", ["inline", "end", "document"])
async def test_a_field_that_checks_each_input_needs_its_own_batch(
    app: Harness, capsys: pytest.CaptureFixture[str], handler: str
) -> None:
    from test_report import issue, record, start

    run = "validated"
    assert record(start(), run) == 0
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <input id="first" aria-label="Start"><input id="end" aria-label="End"
            onbeforeinput="if(!event.isTrusted)event.preventDefault()">""")
    if handler != "inline":
        await app.page.evaluate(
            """target=>{
            end.removeAttribute('onbeforeinput');
            window[target].addEventListener('beforeinput',e=>{ if (!e.isTrusted) e.preventDefault() });
        }""",
            handler,
        )
    tree = await app.snapshot()
    first = Step("fill", ref(tree, "textbox Start"), "9")
    result = await app.act(
        [first, Step("fill", ref(tree, "textbox End"), "17")], run_id=issue(capsys, run=run)
    )
    assert result.steps_completed == 0 and "fresh Snapshot" in str(result.error)
    assert await app.page.evaluate("[first.value,end.value]") == ["", ""]
    fresh = issue(capsys, attempt=2, run=run)
    entered = await app.act([first], run_id=fresh, snapshot=True)
    assert record(dict(kind="batch", case="C0", attempt=2, revision="abc", record="item1"), run) == 0
    token = capsys.readouterr().out.strip()
    assert (await app.act([Step("fill", ref(str(entered.snapshot), "textbox End"), "17")], run_id=token)).ok
    assert await app.page.evaluate("[first.value,end.value]") == ["9", "17"]


async def test_a_late_change_of_record_cannot_use_a_newly_enabled_field(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <input aria-label="Name" oninput="setTimeout(()=>{
            end.ariaLabel='Other';end.disabled=false},350)">
        <input id="end" aria-label="End" disabled onfocus="seen++"><script>var seen=0</script>""")
    tree = await app.snapshot()
    result = await app.act(
        [Step("fill", ref(tree, "textbox Name"), "Alex"), Step("fill", ref(tree, "textbox End"), "Hi")]
    )
    assert await app.page.evaluate("[seen,end.value]") == [0, ""]
    assert result.error and result.steps_completed == 1


async def test_a_form_cannot_submit_a_value_the_browser_replaced(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <input aria-label="Name"><input id="amount" type="range" aria-label="Quantity" max="10"
        value="3" oninput="sent.push(this.value)"><button onclick="sent.push('save')">Submit</button>
        <script>var sent=[]</script>""")
    tree = await app.snapshot()
    result = await app.act(
        [
            Step("fill", ref(tree, "textbox Name"), "Alex"),
            Step("fill", ref(tree, "slider Quantity"), "99"),
            Step("click", ref(tree, "button Submit")),
        ]
    )
    assert await app.page.evaluate("[sent,amount.value]") == [[], "3"]
    assert result.error and "accept" in result.error and result.steps_completed == 0


async def test_a_form_can_cancel_the_second_edit(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <input aria-label="Start"><input id="end" aria-label="End" value="15"
            oninput="seen.push('edited')">
        <script>var seen=[];
        end.onfocus=()=>end.addEventListener('beforeinput',e=>{seen.push(e.data);e.preventDefault()})</script>""")
    tree = await app.snapshot()
    result = await app.act(
        [Step("fill", ref(tree, "textbox Start"), "9"), Step("fill", ref(tree, "textbox End"), "17")]
    )
    assert await app.page.evaluate("[seen,end.value]") == [["17"], "15"]
    assert result.error and "accept" in result.error and result.steps_completed == 1


@pytest.mark.parametrize("by", ["ref", "role", "css"])
async def test_a_form_with_distinct_names_runs_in_one_batch_beside_a_list(app: Harness, by: str) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""<ul><li>Pump A <button>Start</button></li></ul><input type="search"
        aria-label="Search" onkeydown="if (event.key === 'Enter') sent.push(this.value)">
        <input aria-label="From"><input aria-label="Until"><button onclick="sent.push('form')">Submit</button>
        <script>var sent = []</script>""")
    tree = await app.snapshot()
    css = dict(
        Search="input >> nth=0", From="input >> nth=1", Until="input >> nth=2", Submit="button >> nth=1"
    )
    roles = dict(Search="searchbox", From="textbox", Until="textbox", Submit="button")
    targets = {name: f"role:{role}:{name}" for name, role in roles.items()}
    if by == "ref":
        targets = {name: ref(tree, f"{role} {name}") for name, role in roles.items()}
    if by == "css":
        targets = {name: "css:" + value for name, value in css.items()}
    form = [Step("fill", targets["From"], "9"), Step("fill", targets["Until"], "17")]
    assert (await app.act([*form, Step("click", targets["Submit"])], snapshot=True)).ok
    for targeted in (False, True):
        tree = await app.snapshot()
        search = ref(tree, "searchbox Search") if by == "ref" else targets["Search"]
        enter = Step("press", search if targeted else None, "Enter")
        found = await app.act([Step("fill", search, "pump"), enter])
        assert found.ok, found
    assert await app.page.evaluate("sent") == ["form", "pump", "pump"]


async def test_a_snapshot_with_the_entry_allows_the_next_action(app: Harness) -> None:
    refs = await entry_form(app, "cells")
    entered = await app.act([Step("fill", refs["Start"], "9")], snapshot=True)
    assert (await app.act([Step("click", ref(str(entered.snapshot), "button Save"))])).ok
    assert await app.page.frames[-1].evaluate("hits") == 1


ONE_EACH = """<input aria-label="Note for Pump A"><button>Start Pump A</button>
    <input aria-label="Note for Pump B"><button>Start Pump B</button>
    <input aria-label="Search"><script>{
    var sent = [];
    const notes = document.querySelectorAll('input'), starts = document.querySelectorAll('button');
    const names = ['Pump A', 'Pump B'], show = () => names.forEach((name, i) => {
        notes[i].setAttribute('aria-label', 'Note for ' + name);
        starts[i].textContent = 'Start ' + name;
    });
    starts.forEach((start, i) => start.onclick = () => sent.push(names[i]));
    document.querySelectorAll('input').forEach(entry => entry.oninput = () =>
        setTimeout(() => { names.reverse(); show(); BODY }, DELAY));
}</script>"""


@pytest.mark.parametrize("delay", [1, 20, 40])
@pytest.mark.parametrize("target", ["ref", "css", "focus"])
async def test_a_named_control_that_changes_its_record_is_not_used(
    app: Harness, target: str, delay: int
) -> None:
    """The names are unique, so only a check right before the action can see the change."""
    assert (await app.act([HOME])).ok
    body = "starts[0].focus()" if target == "focus" else ""
    await app.page.set_content(ONE_EACH.replace("BODY", body).replace("DELAY", str(delay)))
    tree = await app.snapshot()
    action = dict(
        ref=Step("click", ref(tree, "button Start Pump A")),
        css=Step("click", "css:button >> nth=0"),
        focus=Step("press", value="Enter"),
    )[target]
    stopped = await app.act([Step("fill", ref(tree, "textbox Search"), "x"), action])
    assert stopped.steps_completed == 1 and re.search(MOVED, str(stopped.error)), (delay, stopped.error)
    assert await app.page.evaluate("sent") == []


async def test_typed_keys_and_scripts_count_like_an_entry_and_an_action(app: Harness) -> None:
    refs = await entry_form(app, "cells")
    typed = [Step("press", refs["Start"], "9"), Step("click", refs["Save"])]
    script = [Step("fill", refs["Start"], "9"), Step("eval", value="el => el.click()", scope=refs["Save"])]
    for steps in (typed, script):
        refused = await app.act(steps)
        assert refused.steps_completed == 0 and "fresh Snapshot" in str(refused.error)
    assert await app.page.frames[-1].evaluate("hits") == 0


ON_LEAVE = """<input aria-label="Search"><div id="list"></div><script>{
    var sent = [], stored = [], names = ['Pump A', 'Pump B'];
    list.innerHTML = '<OPEN><h3></h3><input><button></button><CLOSE>'.repeat(2);
    const all = query => [...document.querySelectorAll(query)];
    const show = () => names.forEach((name, i) => {
        all('h3')[i].textContent = name;
        all('#list input')[i].setAttribute('aria-label', NOTE);
        all('button')[i].textContent = START;
    });
    all('button').forEach((start, i) => start.onclick = () => sent.push(names[i]));
    let typed = false;
    all('input').forEach((entry, i) => {
        entry.addEventListener('input', () => { typed = true; if (i) stored.push(names[i - 1]); });
        entry.addEventListener('EVENT', () => { if (typed) { typed = false; names.reverse(); show(); } });
    });
    show();
}</script>"""


def on_leave(event: str, *, row: bool = False) -> str:
    """Show two records that swap places when a changed field is left."""
    parts = dict(OPEN="li" if row else "article", CLOSE="/li" if row else "/article", EVENT=event)
    parts |= dict(
        NOTE="'Note'" if row else "'Note for ' + name", START="'Start'" if row else "'Start ' + name"
    )
    return re.sub("|".join(parts), lambda found: parts[found[0]], ON_LEAVE)


@pytest.mark.parametrize("event", ["change", "blur"])
async def test_a_fill_that_leaves_a_field_never_reaches_a_moved_record(app: Harness, event: str) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(on_leave(event))
    tree = await app.snapshot()
    entry = Step("fill", ref(tree, "textbox Search"), "x")
    stopped = await app.act([entry, Step("fill", ref(tree, "textbox Note for Pump A"), "7")])
    assert await app.page.evaluate("[sent, stored]") == [[], []]
    assert stopped.steps_completed == 0 and re.search(MOVED, str(stopped.error)), stopped.error
    assert await app.page.get_by_label("Search").input_value() == ""


@pytest.mark.parametrize("event", ["change", "blur"])
async def test_a_click_that_leaves_a_field_can_reach_a_moved_record(app: Harness, event: str) -> None:
    """A known gap: the click itself leaves the field. Tab with a Snapshot first avoids it."""
    assert (await app.act([HOME])).ok
    for tab in (False, True):
        await app.page.set_content(on_leave(event, row=True))
        search = ref(await app.snapshot(), "textbox Search")
        steps = [Step("fill", search, "x")] + [Step("press", search, "Tab")] * tab
        tree = str((await app.act(steps, snapshot=True)).snapshot)
        wanted = re.search(r"heading (Pump .)", tree)
        assert wanted and (await app.act([Step("click", ref(tree, "button Start"))])).ok
        assert (await app.page.evaluate("sent") == [wanted[1]]) == tab


@pytest.mark.parametrize("one_batch", [True, False], ids=["one-batch", "two-calls"])
async def test_a_field_can_be_left_for_another_document(app: Harness, one_batch: bool) -> None:
    """Playwright cannot compare a field inside a frame of another origin with a control outside it."""
    assert (await app.act([HOME])).ok
    search = "<input aria-label=Search>"
    await app.page.route("https://frame.test/", lambda it: it.fulfill(body=search, content_type="text/html"))
    for wanted in ("link Menu", "textbox Outer"):
        await app.page.set_content("""<a href="#menu">Menu</a><input aria-label="Outer">
            <iframe src="https://frame.test/"></iframe>""")
        tree = await app.snapshot()
        entry = Step("fill", ref(tree, "textbox Search"), "x")
        if not one_batch:
            assert (await app.act([entry])).ok
            tree = await app.snapshot()
        at = ref(tree, wanted)
        last = Step("click", at) if wanted == "link Menu" else Step("fill", at, "7")
        done = await app.act([entry, last] if one_batch else [last])
        assert done.ok, (wanted, done.error)


async def test_a_control_that_a_page_rebuilds_on_input_can_be_used(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    for target in ("role:button:Submit", "css:button"):
        await app.page.set_content("""<input aria-label="Name" oninput="form.innerHTML = form.innerHTML">
            <p id="form"><button onclick="hits++">Submit</button></p><script>var hits = 0</script>""")
        await app.snapshot()
        done = await app.act([Step("fill", "role:textbox:Name", "x"), Step("click", target)])
        assert done.ok and await app.page.evaluate("hits") == 1, (target, done.error)


async def test_a_key_that_may_not_reach_its_field_is_refused_before_any_step(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""<input aria-label="Digit 1" oninput="this.nextSibling.focus()"><input
        aria-label="Digit 2"><button onclick="hits++">Go</button><script>var hits = 0</script>""")
    tree = await app.snapshot()
    first, second = ref(tree, "textbox Digit 1"), ref(tree, "textbox Digit 2")
    code = [Step("fill", first, "1"), Step("press", value="2")]
    enter = Step("press", value="Enter")
    leaves = [Step("fill", second, "22"), Step("press", second, "Tab"), enter]
    for steps in (code, leaves):
        refused = await app.act(steps)
        assert refused.steps_completed == 0 and "Give the key a target" in str(refused.error)
    target = Step("press", second, "2")
    refused = await app.act([code[0], target])
    assert refused.steps_completed == 0 and "fresh Snapshot" in str(refused.error)
    assert await app.page.get_by_label("Digit 1").input_value() == ""
    entered = await app.act([code[0]], snapshot=True)
    typed = await app.act([Step("press", ref(str(entered.snapshot), "textbox Digit 2"), "2")])
    assert typed.ok and await app.page.get_by_label("Digit 2").input_value() == "2", typed.error
    second = ref(await app.snapshot(), "textbox Digit 2")
    left = [Step("fill", second, "22"), Step("press", second, "Tab")]
    assert (await app.act(left, snapshot=True)).ok
    assert (await app.act([enter])).ok and await app.page.evaluate("hits") == 1


DRAFT = """<input aria-label="Draft" onblur="seen.push('blur')" onchange="seen.push('change')">
    <input aria-label="Other"><script>var seen = [];
    document.onkeydown = event => { if (event.target === document.body) seen.push(event.key); };</script>"""


HOLD = """<input aria-label="Search"><p id="pane"><button>Start Pump A</button></p><button>Stop</button>
    <script>var running = false, seen = 0;
    const start = document.querySelector('p button');
    pane.onpointerdown = () => { running = true; seen++; CHANGE };
    window.addEventListener('pointerup', () => { running = false; });
    </script>"""


@pytest.mark.parametrize("change", ["start.textContent = 'Hold Pump A'", "pane.innerHTML = pane.innerHTML"])
async def test_a_button_that_runs_while_held_is_released(app: Harness, change: str) -> None:
    """The press itself changes the button, and its release must still reach the page."""
    assert (await app.act([HOME])).ok
    await app.page.set_content(HOLD.replace("CHANGE", change))
    entry = Step("fill", ref(await app.snapshot(), "textbox Search"), "x")
    tree = str((await app.act([entry], snapshot=True)).snapshot)
    pressed = await app.act([Step("click", ref(tree, "button Start Pump A"))])
    assert await app.page.evaluate("[seen, running]") == [1, False] and pressed.ok, pressed.error


async def test_a_person_can_click_while_an_agent_click_waits(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""<input aria-label="Search" onblur="start.textContent = 'Start Pump B'">
        <button id="start" disabled>Start Pump A</button>
        <button onclick="stops++">Emergency stop</button><script>var stops = 0</script>""")
    entry = Step("fill", ref(await app.snapshot(), "textbox Search"), "x")
    tree = str((await app.act([entry], snapshot=True)).snapshot)
    waiting = asyncio.create_task(app.act([Step("click", ref(tree, "button Start Pump A"))]))
    await asyncio.sleep(0.5)
    assert not waiting.done()
    await app.page.get_by_role("button", name="Emergency stop").click()
    assert await app.page.evaluate("stops") == 1
    await app.page.evaluate("start.disabled = false")
    await waiting


async def test_only_an_acting_step_leaves_a_field(app: Harness) -> None:
    """Somebody else may have typed the draft, so reading, refusing and stopping must not save it."""
    assert (await app.act([HOME])).ok
    app.page.set_default_timeout(300)
    try:
        await app.page.set_content(DRAFT)
        draft = app.page.get_by_label("Draft")
        await app.snapshot()
        await draft.press_sequentially("mine")
        missing = Step("fill", "role:textbox:Missing", "x")
        for steps in ([missing], [Step("check", "role:textbox:Draft", "text=none")]):
            assert not (await app.act(steps)).ok
            await app.snapshot()
        entered = await app.act([Step("fill", "role:textbox:Draft", "ours")], snapshot=True)
        assert entered.ok
        stopped = await app.act([Step("fill", "role:textbox:Draft", "ours"), Step("press", value="Tab x")])
        assert not stopped.ok
        await app.snapshot()
        assert await app.page.evaluate("seen") == []
    finally:
        app.page.set_default_timeout(4000)


async def test_a_key_without_a_target_reaches_only_the_entered_field(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(DRAFT)
    await app.snapshot()
    assert (await app.act([Step("fill", "role:textbox:Draft", "x")], snapshot=True)).ok
    assert (await app.act([Step("press", value="y")], snapshot=True)).ok
    assert await app.page.get_by_label("Draft").input_value() == "xy"
    await app.page.evaluate("document.activeElement.remove()")
    refused = await app.act([Step("press", value="d")])
    assert refused.steps_completed == 0 and "target" in str(refused.error)
    assert "d" not in await app.page.evaluate("seen")
    assert (await app.act([Step("press", "role:textbox:Other", "d")])).ok


EDITOR = """<ul><li>Pump A <span id="edit"><input aria-label="Quantity"><button>Save</button>
    <button>Cancel</button></span> <i id="total">1</i></li><li>Pump B <button>Save</button> <i>7</i></li></ul>
    <script>var log = [];
    edit.addEventListener('focusout', event => {
        total.textContent = '7';
        if (!edit.contains(event.relatedTarget)) { log.push('KIND'); edit.remove(); }
    });
    for (const it of document.querySelectorAll('button')) it.onclick = () => log.push(it.textContent);
    </script>"""


@pytest.mark.parametrize("kind", ["autosave", "discard"])
async def test_an_editor_that_closes_when_left_keeps_its_buttons(app: Harness, kind: str) -> None:
    assert (await app.act([HOME])).ok
    for name in ("Save", "Cancel"):
        await app.page.set_content(EDITOR.replace("KIND", kind))
        entry = Step("fill", ref(await app.snapshot(), "textbox Quantity"), "7")
        tree = str((await app.act([entry], snapshot=True)).snapshot)
        done = await app.act([Step("click", ref(tree, f"button {name}"))])
        assert done.ok and await app.page.evaluate("log") == [name], done.error


PICKERS = dict(
    loading=(
        """<input role="combobox" aria-expanded="false" aria-label="Pump" oninput="setTimeout(() => {
        out.hidden = false; this.setAttribute('aria-expanded', true); }, 60)" onblur="out.hidden = true">
        <ul id="out" role="listbox" hidden><li role="option">Pump A</li></ul>""",
        "option Pump A",
    ),
    results=(
        """<input aria-label="Pump" oninput="out.hidden = false" onblur="out.hidden = true">
        <ul id="out" hidden><li><button>Pump A</button></li></ul>""",
        "button Pump A",
    ),
    delayed=(
        """<input aria-label="Pump" oninput="out.hidden = false"
        onblur="setTimeout(() => out.hidden = true, 20)">
        <ul id="out" hidden><li><button>Pump A</button></li></ul>""",
        "button Pump A",
    ),
    panel=(
        """<div id="out"><input aria-label="Filter"><ul><li><button>Pump A</button></li></ul></div><script>
        out.addEventListener('focusout', event => {
        out.hidden = !out.contains(event.relatedTarget); });</script>""",
        "button Pump A",
    ),
    grid=(
        """<input role="combobox" aria-expanded="true" aria-label="Date" onblur="out.hidden = true">
        <table id="out" role="grid"><tr><td><button>30</button></td><td><button>1</button></td></tr>
        <tr><td><button>29</button></td><td><button>1</button></td></tr></table>""",
        "button 1",
    ),
)


@pytest.mark.parametrize("flow", PICKERS)
async def test_a_choice_can_be_made_while_its_field_has_the_focus(app: Harness, flow: str) -> None:
    html, choice = PICKERS[flow]
    if flow in ("loading", "results", "grid"):
        html += "<script>out.onmousedown = event => event.preventDefault()</script>"
    assert (await app.act([HOME])).ok
    await app.page.set_content(html + "<script>var hits = 0; out.onclick = () => hits++</script>")
    field = re.search(r"(s\d+:e\d+) (textbox|combobox)", long_refs(await app.snapshot()))
    assert field and (await app.act([Step("fill", field[1], "x")])).ok
    await asyncio.sleep(0.1)
    done = await app.act([Step("click", ref(await app.snapshot(), choice))])
    assert done.ok and await app.page.evaluate("hits") == 1, done.error


CUSTOM = dict(
    combobox='<div role="combobox" tabindex="0" contenteditable aria-label="Search"></div>',
    switch='<input role="switch" type="text" aria-label="Search">',
    closed='<div id="host"></div>',
)


@pytest.mark.parametrize("widget", CUSTOM)
async def test_tab_leaves_a_custom_field_before_an_action(app: Harness, widget: str) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(
        CUSTOM[widget]
        + """<article><h3>Pump A</h3><button>Start Pump A</button></article>
        <article><h3>Pump B</h3><button>Start Pump B</button></article><script>{
        var sent = [];
        const names = ['Pump A', 'Pump B'], all = tag => [...document.querySelectorAll(tag)];
        const closed = {mode: 'closed', delegatesFocus: true};
        if (window.host) host.attachShadow(closed).innerHTML = '<input aria-label="Search">';
        all('button').forEach((it, i) => it.onclick = () => sent.push(names[i]));
        document.body.firstElementChild.addEventListener('focusout', () => {
            names.reverse();
            names.forEach((name, i) => {
                all('h3')[i].textContent = name; all('button')[i].textContent = 'Start ' + name;
            });
        });
        }</script>"""
    )
    tree = await app.snapshot()
    field = re.search(r"(s\d+:e\d+) \w+ Search", long_refs(tree))
    target = field[1] if field else "css:#host"
    left = await app.act([Step("press", target, "x"), Step("press", target, "Tab")], snapshot=True)
    assert left.ok and str(left.snapshot).index("Start Pump B") < str(left.snapshot).index("Start Pump A")
    assert (await app.act([Step("click", ref(str(left.snapshot), "button Start Pump A"))])).ok
    assert await app.page.evaluate("sent") == ["Pump A"]


async def test_enter_counts_as_an_entry_for_the_steps_after_it(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""<input aria-label="Search"><article>Pump A <button>Start</button></article>
        <article>Pump B <button>Start</button></article>""")
    tree = await app.snapshot()
    search, start = ref(tree, "textbox Search"), ref(tree, "button Start")
    for key in ("Enter", "NumpadEnter", "Tab"):
        refused = await app.act([Step("press", search, key), Step("click", start)])
        assert refused.steps_completed == 0 and re.search(MOVED, str(refused.error)), key


@pytest.mark.parametrize("target", ["role:button:Start", "css:button:not([hidden] *)"])
@pytest.mark.parametrize("one_batch", [True, False])
@pytest.mark.parametrize("swap", ["a.hidden=true", "a.remove()"])
async def test_a_selector_does_not_follow_a_swapped_duplicate(
    app: Harness, target: str, one_batch: bool, swap: str
) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(f"""<input aria-label="Search" oninput="{swap}; b.hidden = false">
        <article id="a">Pump A <button onclick="sent.push('A')">Start</button></article>
        <article id="b" hidden>Pump B <button onclick="sent.push('B')">Start</button></article>
        <script>var sent = []</script>""")
    await app.snapshot()
    first = Step("fill", "role:textbox:Search", "x")
    if not one_batch:
        assert (await app.act([first])).ok
    click = Step("click", target)
    stopped = await app.act([first, click] if one_batch else [click])
    assert await app.page.evaluate("sent") == []
    assert stopped.steps_completed == int(one_batch) and re.search(MOVED, str(stopped.error)), stopped.error


async def test_a_selector_does_not_follow_a_name_to_another_button(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <input aria-label="Search" oninput="a.textContent='Other'; b.textContent='Start'">
        <button id="a" onclick="sent.push('a')">Start</button>
        <button id="b" onclick="sent.push('b')">Other</button><script>var sent = []</script>""")
    fill = Step("fill", ref(await app.snapshot(), "textbox Search"), "x")
    stopped = await app.act([fill, Step("click", "role:button:Start")])
    assert await app.page.evaluate("sent") == []
    assert stopped.steps_completed == 1 and re.search(MOVED, str(stopped.error)), stopped.error


class InterruptedPage(Page):
    """A page where `event` happens during the first read of its controls after a hover."""

    def __init__(self, page: Page, event: Literal["popup", "response"]) -> None:
        super().__init__(page._impl_obj)
        self.pending: Literal["popup", "response"] | None = event

    async def aria_snapshot_json(self, **options: Any) -> list[Any]:
        tree: list[Any] = await super().aria_snapshot_json(**options)
        if self.pending and await self.evaluate("hovered"):
            event, self.pending = self.pending, None
            async with (
                self.context.expect_event("page") if event == "popup" else self.expect_response("**/401")
            ):
                await self.evaluate(
                    "event => { event === 'popup' ? open('/items/1') : fetch('/401'); }", event
                )
        return tree


@pytest.mark.parametrize(("event", "reason"), [("response", "HTTP 401"), ("popup", "Popup request")])
async def test_a_script_does_not_run_after_a_stop_during_its_ref_check(
    app: Harness, event: Literal["popup", "response"], reason: str
) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""<button onmouseenter="hovered = true">First</button>
        <div role="group" aria-label="Box"><p>Text</p></div><script>var hovered = false, ran = 0</script>""")
    live = LivePage(app.cfg, app.conn, InterruptedPage(app.page, event), count(1))
    try:
        tree = (await live.execute(Snapshot())).text
        script = Step("eval", value="() => { ran++; }", scope=ref(tree, "group Box"))
        outcome = await live.execute(Act([Step("hover", ref(tree, "button First")), script]))
        assert await app.page.evaluate("[hovered, ran]") == [True, 0]
    finally:
        await live.close()
    assert outcome.result and outcome.result.steps_completed == 1
    assert reason in str(outcome.result.error)


async def test_names_that_differ_only_in_their_spaces_stay_apart(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""<input aria-label="Search" oninput="go.textContent = 'Pump 11 1'">
        <button id="go" onclick="hits = 1">Pump 1 11</button><script>var hits = 0</script>""")
    tree = await app.snapshot()
    stopped = await app.act([Step("fill", ref(tree, "textbox Search"), "x"), Step("click", "css:#go")])
    assert stopped.steps_completed == 1 and await app.page.evaluate("hits") == 0, stopped.error


async def test_enter_after_a_search_keeps_the_field_and_changes_it_once(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    for host in ("", "form.attachShadow({mode: 'open'})"):
        await app.page.set_content(
            """<div id="form"></div><script>{ var seen = [];
            const root = HOST; root.innerHTML = '<input aria-label="Search">';
            const field = root.firstChild;
            for (const kind of ['change', 'blur']) field.addEventListener(kind, () => seen.push(kind));
            field.onkeydown = event => { if (event.key === 'Enter') seen.push('Enter ' + field.value); };
            }</script>""".replace("HOST", host or "form")
        )
        for target in (None, "role:textbox:Search"):
            await app.snapshot()
            await app.page.evaluate("seen.length = 0")
            value = "Tablet" if target is None else "pump"
            found = await app.act(
                [Step("fill", "role:textbox:Search", value), Step("press", target, "Enter")]
            )
            assert found.ok, (host, target, found.error)
            assert await app.page.evaluate("seen") == ["Enter " + value, "change"]


OPEN_LIST = """<input aria-label="Pump" role="combobox" aria-expanded="false" aria-controls="options">
    <ul id="options" role="listbox" hidden><li role="option">Pump A</li><li role="option">Pump B</li></ul>
    <button>Save</button><script>{
    var sent = [];
    const field = document.querySelector('input'), list = document.querySelector('#options');
    const open = shown => { list.hidden = !shown; field.setAttribute('aria-expanded', shown); };
    field.oninput = () => open(true); field.onclick = () => open(true); field.onblur = () => open(false);
    list.onmousedown = event => event.preventDefault();
    list.onclick = event => { sent.push(event.target.textContent); open(false); };
    document.querySelector('button').onclick = () => sent.push('Save');
    }</script>"""


async def test_an_open_list_stays_open_until_its_option_is_chosen(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(OPEN_LIST)
    entered = await app.act([Step("fill", "role:combobox:Pump", "Pump")], snapshot=True)
    option = ref(str(entered.snapshot), "option Pump B")
    chosen = await app.act([Step("click", option), Step("click", "role:button:Save")])
    assert chosen.ok and await app.page.evaluate("sent") == ["Pump B", "Save"], chosen.error


async def test_a_list_opened_after_an_entry_can_be_used_in_the_same_batch(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(
        '<input aria-label="Note">' + OPEN_LIST.replace("'input'", "'[role=combobox]'")
    )
    await app.snapshot()
    steps = [Step("fill", "role:textbox:Note", "x"), Step("click", "role:combobox:Pump")]
    chosen = await app.act([*steps, Step("click", "role:option:Pump B")])
    assert chosen.ok and await app.page.evaluate("sent") == ["Pump B"], chosen.error


RICH = dict(
    strong="<strong>Start</strong>",
    heading="<h3>Start</h3>",
    icon='<svg role="img" aria-label="Start"></svg>',
    split="St<b>art</b>",
)


@pytest.mark.parametrize("markup", RICH)
async def test_markup_inside_a_button_does_not_hide_its_name(app: Harness, markup: str) -> None:
    assert (await app.act([HOME])).ok
    rich = f"<button onclick=\"sent.push('rich')\">{RICH[markup]}</button>"
    page = '<input aria-label="Search">{}<script>var sent = []</script>'
    await app.page.set_content(page.format("<button>Start</button>" + rich))
    tree = await app.snapshot()
    search = Step("fill", ref(tree, "textbox Search"), "x")
    for target in ("role:button:Start", ref(tree, "button Start"), "css:button >> nth=1"):
        refused = await app.act([search, Step("click", target)])
        assert refused.steps_completed == 0 and re.search(MOVED, str(refused.error))
    for by_ref in (True, False):
        await app.page.set_content(page.format(rich))
        tree = await app.snapshot()
        only = ref(tree, "button") if by_ref else "role:button:Start"
        done = await app.act([Step("fill", ref(tree, "textbox Search"), "x"), Step("click", only)])
        assert done.ok and await app.page.evaluate("sent") == ["rich"], (by_ref, done.error)


@pytest.mark.parametrize(
    "key", ["9", "KeyA", "Digit7", "Minus", "Shift+KeyA", "Control+KeyV", "Space", "ArrowUp", "Home", "F2"]
)
async def test_every_key_that_can_change_a_value_counts_as_an_entry(app: Harness, key: str) -> None:
    refs = await entry_form(app, "cells")
    refused = await app.act([Step("press", refs["Start"], key), Step("click", refs["Save"])])
    assert refused.steps_completed == 0 and re.search(MOVED, str(refused.error))


async def test_escape_can_precede_a_hover_in_a_row(app: Harness) -> None:
    refs = await entry_form(app, "cells")
    assert (await app.act([Step("press", refs["Start"], "Escape"), Step("hover", refs["Save"])])).ok


async def test_a_script_on_one_element_is_remembered_as_an_entry(app: Harness) -> None:
    refs = await entry_form(app, "cells")
    script = Step("eval", value="el => el.dataset.seen = 1", scope=refs["Start"])
    assert (await app.act([script])).ok
    refused = await app.act([Step("click", refs["Save"])])
    assert refused.steps_completed == 0 and re.search(MOVED, str(refused.error))


LATE = dict(
    result=("fill", """<input aria-label="Search" oninput="out.hidden = false">
        <ul id="out" hidden><li><a href="#x">Pump A</a></li></ul>""", "role:link:Pump A"),
    dropdown=("click", """<input aria-label="Search"><button onclick="out.hidden = false">Kind</button>
        <ul id="out" hidden><li><button>Pump A</button></li></ul>""", "role:button:Pump A"),
    picker=("click", """<input aria-label="Search"><button onclick="out.hidden = false">Kind</button>
        <table id="out" hidden><tr><td><button>17</button></td></tr></table>""", "role:button:17"),
)  # fmt: skip


@pytest.mark.parametrize("flow", LATE)
async def test_a_control_that_appears_after_the_entry_is_refused_before_any_step(
    app: Harness, flow: str
) -> None:
    kind, html, target = LATE[flow]
    assert (await app.act([HOME])).ok
    await app.page.set_content(html)
    await app.snapshot()
    steps = [Step("fill", "role:textbox:Search", "x")]
    if kind == "click":
        steps.append(Step("click", "role:button:Kind"))
    refused = await app.act([*steps, Step("click", target)])
    assert refused.steps_completed == 0 and "snapshot=true" in str(refused.error), refused.error
    assert await app.page.get_by_label("Search").input_value() == ""
    shown = await app.act(steps, snapshot=True)
    label = target.removeprefix("role:").replace(":", " ")
    assert (await app.act([Step("click", ref(str(shown.snapshot), label))])).ok


async def test_a_batch_that_shows_the_problem_is_refused_before_any_step(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""<button>Edit</button><input aria-label="Name"><button>Help</button>
        <select aria-label="Kind"><option>A</option></select>
        <article><button>Save</button></article><article><button>Save</button></article>""")
    await app.snapshot()
    edit, fill = Step("click", "role:button:Edit"), Step("fill", "role:textbox:Name", "x")
    save, enter = Step("click", "css:article:first-of-type button"), Step("press", value="Enter")
    choose, hover = Step("select", "role:combobox:Kind", "A"), Step("hover", "role:button:Help")
    for steps in ([edit, fill, save], [fill, choose, enter], [fill, edit, enter]):
        refused = await app.act(steps)
        assert refused.steps_completed == 0 and re.search(MOVED, str(refused.error)), (steps, refused.error)
    assert (await app.act([fill, hover, enter])).ok


async def test_a_name_too_long_to_save_does_not_stop_its_ref(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    name = "Go" + " long" * 80
    await app.page.set_content(f'<input aria-label="Note"><button onclick="hits = 1">{name}</button>')
    tree = await app.snapshot()
    steps = [Step("fill", ref(tree, "textbox Note"), "x"), Step("click", ref(tree, "button Go"))]
    done = await app.act(steps)
    assert done.ok and await app.page.evaluate("hits") == 1, done.error


async def test_planning_leaves_a_saved_control_unchanged(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content('<input aria-label="Search"><button data-testid="go">Renamed</button>')
    page = nav.ensure_page(app.conn, "/items/:id")
    saved = SavedLocator(page, "go", "", test_id="go", aria_role="button", aria_name="Go")
    nav.upsert_locator(app.conn, saved)
    refused = await app.act([Step("fill", "role:textbox:Search", "x"), Step("click", "go")])
    assert refused.steps_completed == 0
    assert nav.can_repair(app.conn, saved)


async def test_a_cancelled_entry_still_needs_a_snapshot(app: Harness) -> None:
    refs = await entry_form(app, "cells")
    entry = app.page.frames[-1].get_by_label("Start")
    await entry.evaluate("""el => { el.oninput = () => {
        console.info('stalled');
        for (const end = performance.now() + 500; performance.now() < end;);
    }; }""")
    async with app.page.expect_console_message(lambda message: message.text == "stalled"):
        call = asyncio.create_task(app.act([Step("fill", refs["Start"], "9")]))
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    refused = await app.act([Step("press", value="Enter")])
    assert refused.steps_completed == 0 and "fresh Snapshot" in str(refused.error)


async def test_a_visit_does_not_replace_the_snapshot_after_an_entry(app: Harness) -> None:
    fill = Step("fill", "css:#note", "x")
    assert (await app.act([HOME, fill])).ok
    refused = await app.act([HOME, fill])
    assert refused.steps_completed == 0
    assert "Take a fresh Snapshot first, even after a goto" in str(refused.error)
    await app.snapshot()
    assert (await app.act([HOME, fill])).ok


async def test_an_entry_after_a_visit_checks_the_page_it_reached(app: Harness) -> None:
    fill, choose = Step("fill", "css:#note", "x"), Step("select", "css:#region", "B")
    assert (await app.act([HOME, fill, choose])).ok
    await app.snapshot()
    refused = await app.act([HOME, fill, Step("click", "css:body")])
    assert refused.steps_completed == 1 and "fresh Snapshot" in str(refused.error)
    assert await app.page.locator("#note").input_value() == ""


async def test_recycled_nested_row_cannot_reuse_an_unscoped_intent(app: Harness) -> None:
    await home_snapshot(app)
    frame = app.page.frames[-1]
    await frame.set_content("""
        <table><tr><td>Order A</td><td><button id="slot" onclick="hits++">Edit</button></td></tr></table>
        <script>let hits=0</script>""")
    edit = ref(await app.snapshot(), "button Edit")
    selected = await app.act([Step("click", edit)])
    assert selected.ok and not selected.cache
    page = nav.ensure_page(app.conn, "/items/:id")
    nav.upsert_locator(
        app.conn,
        SavedLocator(
            page,
            "edit",
            "#form >> iframe[name=details]",
            aria_role="button",
            aria_name="Edit",
            stable_selector="#slot",
        ),
    )
    await frame.evaluate("document.querySelector('td').textContent='Order B'")
    for step in (Step("click", "edit"), Step("click", edit), Step("check", "edit", "visible")):
        result = await app.act([step])
        assert not result.ok and result.steps_completed == 0
    assert await frame.evaluate("hits") == 1


async def test_bounded_scroll_replaces_refs_and_finds_deferred_rows(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
      <section aria-label="Orders" style="overflow:auto;height:80px"
        onscroll="this.querySelector('button').textContent='Next item'">
        <button>First item</button><div style="height:1000px"></div><button>Mounted</button>
      </section>""")
    assert "Mounted" in await app.snapshot(find="Mounted")
    tree = await app.snapshot()
    old = ref(tree, "button First item")
    for i in range(5):
        move = Step("scroll", scope=ref(tree, "region Orders"))
        result = await app.act([move], screenshot=i == 0)
        assert result.ok and result.steps_completed == 1 and isinstance(result.snapshot, str)
        assert "Next item" in result.snapshot and snapshot_id_of(tree) != snapshot_id_of(result.snapshot)
        tree = result.snapshot
        if i == 0:
            assert result.screenshot_path and not (await app.act([Step("click", old)])).ok
    limit = await app.act([Step("scroll", scope=ref(tree, "region Orders"))])
    assert not limit.ok and "limit" in str(limit.error)
    auto = await app.act([Step("check", "text:Mounted", "visible")], screenshot=True)
    assert not auto.ok and "limit" in str(auto.error) and auto.check_failed is msgspec.UNSET
    assert await app.page.evaluate("document.querySelector('section').scrollTop") == 400


async def test_scroll_needs_one_verified_region(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.frame_locator("#form").frame_locator("iframe").get_by_text("Details").wait_for()
    frame = app.page.frames[-1]
    await frame.set_content('<div style="height:2000px">Top</div><button>Bottom</button>')
    tree = await app.snapshot()
    inner = frame_scopes(tree)[-1]
    move = Step("scroll", scope=inner)
    for steps in ([Step("scroll")], [HOME, move], [Step("scroll", scope=ref(tree, "button Open"))]):
        rejected = await app.act(steps)
        assert not rejected.ok and rejected.steps_completed == 0
    result = await app.act([move])
    assert result.ok and isinstance(result.snapshot, str) and "Bottom" in result.snapshot
    assert await frame.evaluate("scrollY > 0") and await app.page.evaluate("scrollY === 0")
    Path(".dokimos/runs").mkdir(exist_ok=True)
    Path(".dokimos/runs/unwritable").touch()
    failed = await app.act(
        [Step("scroll", scope=frame_scopes(result.snapshot)[-1])], run_id="unwritable", screenshot=True
    )
    assert not failed.ok and failed.steps_completed == 1 and not failed.screenshot_path
    assert isinstance(failed.snapshot, str) and snapshot_id_of(failed.snapshot) != snapshot_id_of(
        result.snapshot
    )


async def test_fill_checks_follow_the_exact_control(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <input id="limit" aria-label="Limit" type="number" min="0" max="10"
            onblur="if (+this.value > 10) this.value = '10'">
        <input id="fixed" readonly aria-invalid="true">
        <input id="password" aria-label="Password" type="password">
        <button>Blur</button>
    """)
    assert "[invalid=True]" in await app.snapshot()

    def check(target: str, state: str) -> Step:
        return Step("check", "css:#" + target, state)

    untouched = await app.act([check("limit", "valid")])
    assert untouched.error and "unavailable" in untouched.error
    assert (await app.act([check("fixed", "readonly"), check("limit", "editable")])).ok

    run = "test-fill"
    result = await app.act(
        [
            Step("fill", "css:#limit", "15"),
            check("limit", "invalid"),
            Step("click", "role:button:Blur"),
            check("limit", "valid"),
            check("limit", "retained"),
        ],
        run_id=run,
    )
    assert result.check_failed and result.error == "UI check failed (retained)."
    assert (await app.act([check("limit", "valid")], run_id=run)).ok
    unavailable = await app.act([check("limit", "valid")], run_id="new-run")
    assert unavailable.error and "unavailable" in unavailable.error

    await app.act([Step("fill", "role:spinbutton:Limit", "7")], run_id=run)
    await app.page.locator("#limit").evaluate("el => el.replaceWith(el.cloneNode())")
    remounted = await app.act([check("limit", "retained")], run_id=run)
    assert remounted.error and "unavailable" in remounted.error
    sensitive = await app.act(
        [Step("fill", "role:textbox:Password", "example"), check("password", "retained")]
    )
    assert sensitive.error and "unavailable" in sensitive.error and "example" not in str(sensitive)


def fill_tracker(app: Harness) -> FieldTracker:
    return FieldTracker(app.page, lambda: None, watch_frame=AsyncMock())


@pytest.mark.parametrize("stale", [False, True])
async def test_fill_checks_keep_latest_result_across_frames(app: Harness, stale: bool) -> None:
    main = app.page.locator("#note")
    nested = app.page.frame_locator("iframe").locator("#note")
    fields = fill_tracker(app)
    try:
        if stale:
            await app.page.set_content('<input id="note">')
            await fields.fill(main, "old")
            await app.page.reload()
        await app.page.set_content('<input id="note"><iframe srcdoc="<input id=note>"></iframe>')
        await fields.fill(main, "first")
        await fields.fill(nested, "other")
        await fields.fill(main, "second")
        await main.fill("first")
        assert not await fields.check(main, "retained")
        await fields.fill(nested, "another")
        assert await fields.check(nested, "retained")
        assert not await fields.check(main, "retained")
        await main.evaluate("""el => Object.defineProperty(el, 'value', {
            configurable: true, get() { delete this.value; throw Error(); }
        })""")
        assert await fields.check(main, "retained")
        await main.evaluate("el => el.setAttribute('data-private', '')")
        with pytest.raises(ValueError, match="unavailable"):
            await fields.check(main, "valid")
    finally:
        await fields.close()


async def test_fill_and_check_survive_disposal_error(app: Harness) -> None:
    await app.page.set_content('<input id="note">')
    fields = fill_tracker(app)
    element = await app.page.locator("#note").element_handle()
    target = Mock(spec=Locator)
    target.element_handle.return_value = Mock(wraps=element, dispose=AsyncMock(side_effect=Error("unloaded")))
    try:
        await fields.fill(target, "value")
        assert await fields.check(target, "retained")
    finally:
        await element.dispose()
        await fields.close()


async def test_missing_fill_check_resolves_once(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content('<input id="note">')
    fields = fill_tracker(app)
    target = app.page.locator("#note")
    try:
        async with asyncio.timeout(0.2):
            with pytest.raises(ValueError, match="unavailable"):
                await fields.check(app.page.locator("#absent"), "retained")
        for _ in range(20):
            await fields.fill(target, "value")
        await target.evaluate("el => el.remove()")
        missing = Mock(spec=Locator)
        missing.element_handle = AsyncMock(wraps=target.element_handle)
        with pytest.raises(ValueError, match="unavailable"):
            await fields.check(missing, "retained")
        missing.element_handle.assert_awaited_once_with(timeout=500)
    finally:
        await fields.close()


async def test_fragment_navigation_preserves_query(app: Harness) -> None:
    assert (await app.act([Step("goto", "/items/1?filter=hidden-value")])).ok
    result = await app.act([Step("goto", "#private-fragment")])
    assert result.ok and result.query_keys == ("filter",)
    assert app.page.url.endswith("?filter=hidden-value#private-fragment")
    assert "hidden-value" not in str(result) and "private-fragment" not in str(result)


async def test_history_navigation_and_query_names(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    result = await app.act([Step("goto", "/items/1?z=private&token=secret&a=&z=other")])
    assert result.ok and result.query_keys == ("a", "z")
    assert "?" not in result.current_url and "secret" not in str(result)
    assert (await app.act([Step("reload")])).query_keys == ("a", "z")
    assert (await app.act([Step("back")])).ok
    denied = await app.act([Step("back")])
    assert denied.error and "Destination" in denied.error
    invalid = await app.act([Step("reload", "/items/1")])
    assert invalid.error and "without target" in invalid.error


async def test_burst_hover_waits_for_final_request(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
      <button onmouseenter="fetch('/delayed').then(() => {
        document.body.insertAdjacentHTML('beforeend', '<p>Ready result</p>');
      })">Search</button>
    """)

    async def delayed(route: Route) -> None:
        await asyncio.sleep(0.2)
        await route.fulfill(status=200, body="ready")

    await app.page.route("**/delayed", delayed)
    result = (
        await app.browser.execute(Act([Step("hover", "role:button:Search")], snapshot=True, burst=True))
    ).result
    assert result and result.ok and "Ready result" in str(result.snapshot)
    for step in (Step("eval", value="42"), Step("press", value="Enter")):
        rejected = (await app.browser.execute(Act([step], burst=True))).result
        assert rejected and rejected.error and "Burst" in rejected.error


async def test_burst_401_overrides_check_failure_after_final_settle(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <button onclick="fetch('/delayed')">Search</button>
        <p>Old results</p>
    """)

    async def delayed(route: Route) -> None:
        await asyncio.sleep(0.2)
        await route.fulfill(status=401, body="synthetic")

    await app.page.route("**/delayed", delayed)
    steps = [Step("click", "role:button:Search"), Step("check", "css:p", "text=New results")]
    result = (await app.browser.execute(Act(steps, burst=True))).result
    assert result and result.error and "Sign-in verified" in result.error
    assert result.check_failed is msgspec.UNSET and result.steps_completed == 1
    assert result.screenshot_path


@pytest.mark.parametrize(
    "scenario", ["repeated", "disabled", "different", "unexpected", "failed", "missing", "setup"]
)
async def test_repeated_check_keeps_both_endpoints(
    app: Harness, capsys: pytest.CaptureFixture[str], scenario: str
) -> None:
    from dokimos.surface.cli import main
    from test_report import issue, record, start

    run = scenario
    repeat = scenario == "repeated"
    last = 29 if repeat else 2
    assert (await app.act([HOME])).ok
    assert record(start("run") | dict(selected=["C0"]), run) == 0
    checkpoints = {}
    token = issue(capsys, run=run)
    for i in range(last + 1):
        if i == 0:
            if scenario == "setup":
                assert (await app.act([HOME, Step("wait", "text:Open")], run_id=token)).ok
                continue
        else:
            assert record(dict(kind="batch", case="C0", attempt=1, revision="abc", record="item1"), run) == 0
            token = capsys.readouterr().out.strip()
        step = Step("check", "role:button:Open", "visible")
        if i == 1:
            if scenario == "disabled":
                await app.page.get_by_role("button", name="Open").evaluate("el => el.disabled=true")
            if scenario == "different":
                step = Step("check", "text:Sample", "visible")
            if scenario == "unexpected":
                await app.page.evaluate("console.error('private-sentinel')")
            if scenario == "failed":
                step = Step("check", "role:button:Missing", "visible")
        result = await app.act(
            [step], run_id=token, screenshot=i == last or (i == 0 and scenario != "missing")
        )
        assert result.ok != (i == 1 and scenario == "failed")
        if result.screenshot_path:
            checkpoints[i] = Path(result.screenshot_path)
    claim = dict(
        kind="assessment",
        case="C0",
        attempt=1,
        batch=token,
        actual="Open visible",
        decisive=True,
        conclusion="match",
    )
    assert record(claim, run) == 0
    assert main(argv=["report", run]) == 0
    report = capsys.readouterr().out
    images = list(Path(".dokimos/runs", run).glob("*.png"))
    if scenario in ("missing", "setup"):
        assert list(checkpoints) == [last] and "## C0 BLOCKED" in report
        return
    assert list(checkpoints) == ([0, last] if repeat else [0, 1, last])
    assert len(images) == report.count(".png") == len(checkpoints)
    assert report.count('"kind":"observation"') == last + 1
    assert f"{len(images)} captures · {sum(p.stat().st_size for p in images)} bytes" in report
    assert "private-sentinel" not in report
    if scenario == "failed":
        assert "check_failed" in report and "PASS 0 · FAIL 0 · BLOCKED 1" in report
    elif scenario == "unexpected":
        assert "unassigned_console" in report and "Execution Scope PASS" in report
    else:
        assert "PASS 1 · FAIL 0 · BLOCKED 0" in report
    if scenario == "disabled":
        checkpoints[1].chmod(0o400)
        assert main(argv=["report", run]) == 0
        assert "## C0 BLOCKED" in capsys.readouterr().out


@pytest.mark.parametrize(
    "before", ["other-case", "earlier-attempt", "other-record", "after-click", "missing-end", "same-case"]
)
async def test_transition_needs_its_own_start(
    app: Harness, capsys: pytest.CaptureFixture[str], before: str
) -> None:
    from dokimos.surface.cli import main
    from test_report import issue, record, start

    scope = start("run")
    cases = scope["cases"]
    assert isinstance(cases, list)
    cases[1]["transition"] = True
    assert record(scope, before) == 0
    assert (await app.act([HOME])).ok
    await app.page.set_content("""<button onclick="this.textContent='Open'">Closed</button>""")
    source = "C0" if before == "other-case" else "C1"
    token = issue(capsys, source, run=before)
    click = Step("click", "role:button:Closed")
    closed = Step("check", "role:button:Closed", "visible")
    opened = Step("check", "role:button:Open", "visible")
    first, last = ([click, opened], [opened]) if before == "after-click" else ([closed], [click, opened])
    initial = await app.act(first, run_id=token, screenshot=True)
    assert initial.ok and initial.screenshot_path
    attempt = 2 if before == "earlier-attempt" else 1
    key = dict(case="C1", attempt=attempt)
    if source == "C0" or attempt == 2:
        token = issue(capsys, "C1", run=before, attempt=attempt)
    else:
        alias = "item2" if before == "other-record" else "item1"
        if before == "other-record":
            assert record(dict(kind="batch", **key, revision="abc", record=alias), before) == 1
            assert "Record alias" in capsys.readouterr().err
            legacy = Path(".dokimos/runs", before, "report.jsonl")
            legacy.write_text(legacy.read_text().replace(',"scoped":true', ""))
        assert record(dict(kind="batch", **key, revision="abc", record=alias), before) == 0
        token = capsys.readouterr().out.strip()
    final = await app.act(last, run_id=token, screenshot=before != "missing-end")
    assert final.ok and (final.screenshot_path is None) == (before == "missing-end")
    assert final.screenshot_path != initial.screenshot_path
    claim = dict(
        kind="assessment", **key, batch=token, actual="Closed to Open", decisive=True, conclusion="match"
    )
    assert record(claim, before) == 0
    assert main(argv=["report", before]) == 0
    assert ("## C1 PASS" if before == "same-case" else "## C1 BLOCKED") in capsys.readouterr().out


async def test_batch_recovery(app: Harness, capsys: pytest.CaptureFixture[str]) -> None:
    from dokimos.surface.cli import main
    from test_report import issue, record, start

    assert record(start()) == 0
    token = issue(capsys)
    original = app.page.url
    with pytest.raises(ValueError, match="No journal found"):
        await app.act([HOME], run_id=token + "wrong")
    with pytest.raises(ValueError, match="No journal found"):
        await app.act([HOME], run_id="b.invalid.trial")
    journal = Path(".dokimos/runs/trial/report.jsonl")
    journal.chmod(0o644)
    with pytest.raises(ValueError, match="evidence"):
        await app.act([HOME], run_id=token)
    assert app.page.url == original
    journal.chmod(0o600)
    steps = [HOME, Step("eval", value="'private answer'"), Step("check", "role:button:Open", "hidden")]
    await app.act(steps, run_id=token)
    with pytest.raises(ValueError, match="already started"):
        await app.act(steps, run_id=token)
    assert record(dict(kind="batch", case="C0", attempt=1, revision="abc", record="item1")) == 0
    second = capsys.readouterr().out.strip()
    assert second != token
    assert not (await app.act([HOME, steps[-1], Step("click", "role:button:Open")], run_id=second)).ok
    assert record(dict(kind="batch", case="C0", attempt=1, revision="abc", record="item1")) == 1
    assert main(argv=["report", "trial"]) == 0
    report = capsys.readouterr().out
    assert "private answer" not in report
    assert "check_failed" in report and ".dokimos/runs/trial/fail-" in report


async def test_reconnect_starts_unverified_without_old_refs(app: Harness) -> None:
    await app.act([HOME])
    await app.page.set_content("<button>Save</button>")
    old = ref(await app.snapshot(), "button Save")
    assert app.browser.info().page == "open"
    context = MagicMock(spec=BrowserContext)
    context.pages = [MagicMock(spec=Page, url="about:blank", context=context)]
    context.pages[0].is_closed.return_value = False

    @asynccontextmanager
    async def open_context(*_: object) -> AsyncIterator[BrowserContext]:
        yield context

    again = Browser(app.browser.database, driver=auth.BrowserDriver(open_context=open_context))
    try:
        info = again.info()
        assert info.page == "none" and not info.owned
        assert "Verify sign-in and Agency selection" in (await again.execute(Reset(False))).text
        assert again.info().page == "blank"
        result = (await again.execute(Act([Step("click", old)]))).result
        assert result and result.steps_completed == 0 and "Current snapshot=none" in str(result.error)
    finally:
        await again.close()


@pytest.mark.parametrize("shared", [False, True])
async def test_cold_rejection_preserves_batch_without_launch(
    browser: Harness, shared: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    from test_report import issue, record, start

    run = "cold-shared" if shared else "cold-local"
    cfg = msgspec.structs.replace(
        browser.cfg, browser=msgspec.structs.replace(browser.cfg.browser, shared=shared)
    )
    transport = Mock(lost=False, call=AsyncMock(side_effect=AssertionError("Unexpected owner call")))
    driver = auth.BrowserDriver(open_context=Mock(side_effect=AssertionError("Unexpected launch")))
    cold = Browser(
        browser.browser.database, load_cfg=lambda: cfg, make_shared=lambda _c, _b: transport, driver=driver
    )
    try:
        assert record(start(), run) == 0
        token = issue(capsys, run=run)
        malformed = Act([Step("wait")], run_id=token)
        journal = Path(f".dokimos/runs/{run}/report.jsonl")
        written = journal.read_bytes()
        for _ in range(2):
            result = (await cold.execute(malformed)).result
            assert result and not result.ok and result.steps_completed == 0
            assert "wait" in str(result.error) and "same batch ID" in str(result.error)
            assert journal.read_bytes() == written
    finally:
        await cold.close()


@pytest.mark.parametrize(
    ("run", "steps", "reason"),
    [
        ("preflight-ref", [HOME, Step("wait", "e1")], "snapshot_id"),
        ("preflight-field", [Step("field_state", "remembered")], "target ref"),
        (
            "preflight-unpressed",
            [HOME, Step("check", "text:Open", "visible"), Step("check", "text:Open", "unpressed")],
            "pressed",
        ),
        ("preflight-status", [HOME, Step("check", "role:status", "visible")], "accessible name"),
        ("preflight-row", [HOME, Step("check", "role:rowheader", "count=6")], "accessible name"),
        ("preflight-blank", [HOME, Step("check", "role:button:  ", "visible")], "accessible name"),
        (
            "preflight-css",
            [
                HOME,
                Step("wait", "text:Open"),
                Step("check", "css:table[aria-label='Minutes by interval'] tbody tr", "count=3"),
            ],
            "simple CSS",
        ),
    ],
)
async def test_rejected_read_can_reuse_its_batch(
    app: Harness, capsys: pytest.CaptureFixture[str], run: str, steps: list[Step], reason: str
) -> None:
    from dokimos.surface.cli import main
    from test_report import issue, record, start

    assert record(start(), run) == 0
    token = issue(capsys, run=run)
    invalid = await app.act(steps, run_id=token)
    assert reason in str(invalid.error) and invalid.steps_completed == 0
    if run == "preflight-unpressed":
        assert "Step 3" in str(invalid.error) and "unpressed" not in str(invalid.error)
    assert app.page.url == "about:blank"
    assert "same batch ID" in str(invalid.error)
    assert (await app.act([HOME], run_id=token, screenshot=True)).ok
    assert record(dict(kind="batch", case="C0", attempt=1, revision="abc", record="item1"), run) == 0
    recovery = capsys.readouterr().out.strip()
    assert (await app.act([Step("wait", "text:Open")], run_id=recovery)).ok
    assert main(argv=["report", run]) == 0
    report = capsys.readouterr().out
    assert '"error":"preflight"' not in report and "Uncertain action" not in report


async def test_fresh_scoped_wait_after_wrong_frame_timeout(
    app: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    from dokimos.surface.cli import main
    from test_report import issue, record, start

    run = "wrong-frame"
    assert record(start(), run) == 0
    token = issue(capsys, run=run)
    app.page.set_default_timeout(750)
    failed = await app.act([HOME, Step("wait", "testid:v1")], run_id=token)
    app.page.set_default_timeout(4000)
    assert "timed out" in str(failed.error) and failed.steps_completed == 1
    claim = dict(kind="assessment", case="C0", actual="Submit visible", conclusion="match", decisive=True)
    assert record(claim | dict(attempt=1, batch=token), run) == 0
    assert main(argv=["report", run]) == 0
    assert "## C0 BLOCKED" in capsys.readouterr().out
    fresh = issue(capsys, attempt=2, run=run)
    frame = frame_scopes(await app.snapshot())[0]
    assert (await app.act([Step("wait", "testid:v1", scope=frame)], run_id=fresh, screenshot=True)).ok
    assert record(claim | dict(attempt=2, batch=fresh), run) == 0
    assert main(argv=["report", run]) == 0
    report = capsys.readouterr().out
    assert "wait_timeout" in report and "## C0 PASS" in report and "Uncertain action" not in report
    independent = issue(capsys, "C1", run=run)
    assert (await app.act([Step("fill", "css:#note", "new")], run_id=independent)).ok


async def test_wait_for_the_agency_name_outlasts_a_temporary_no_access_label(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""<p data-testid=agency>No Access</p><script>
        window.load = () => setTimeout(() => {
            document.querySelector('p').textContent = 'Sample Agency'
        }, 400)</script>""")
    assert "No Access" in await app.snapshot()
    named = Step("check", "testid:agency", "text=Sample Agency")
    assert (await app.act([named])).check_failed is True
    await app.page.evaluate("load()")
    ready = await app.act(
        [Step("wait", "text:Sample Agency"), named, Step("check", "text:No Access", "count=0")]
    )
    assert ready.ok and ready.steps_completed == 3


HEADING = "<div role=dialog aria-label=Panel><h2>Edit private item</h2></div>"


@pytest.mark.parametrize(
    ("html", "scoped", "expected", "suggested"),
    [
        (f"<div aria-hidden=true>{HEADING}</div>", False, "hidden from role selectors", "e"),
        (f"<iframe srcdoc='{HEADING}'></iframe>", False, "last Snapshot listed a match", "fe"),
        (f"<iframe srcdoc='<p>Ready</p>'></iframe>{HEADING}", True, "last Snapshot listed a match", "e"),
        (HEADING.replace("item", "item 5 of 9"), False, "listed a longer name", "e"),
        ("<h2 hidden>Edit private item</h2>", False, "Check frame, readiness", ""),
        ("<button>Edit private item</button>", False, "Check frame, readiness", ""),
        (HEADING * 2, False, "Several elements (2) match in main page", "e e"),
    ],
    ids=["hidden", "in-frame", "on-main-page", "longer", "not-shown", "other-role", "duplicate"],
)
async def test_failed_role_wait_explains_the_mismatch(
    app: Harness, html: str, scoped: bool, expected: str, suggested: str
) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(html)
    if "iframe" in html:
        await app.page.frame_locator("iframe").locator("h2,p").wait_for()
    tree = await app.snapshot()
    scope = frame_scopes(tree)[0] if scoped else None
    app.page.set_default_timeout(400)
    try:
        result = await app.act([Step("wait", "role:heading:Edit private item", scope=scope)])
    finally:
        app.page.set_default_timeout(4000)
    error = str(result.error)
    assert not result.ok and expected in error and "private" not in error
    listed = re.findall(r"\b((?:f\d+)?e\d+)\b", error)
    assert " ".join(re.sub(r"\d+", "", name) for name in listed) == suggested
    if not listed:
        return
    assert re.search(rf"\b{listed[0]} heading Edit", tree) and snapshot_id_of(tree) in error
    assert (await app.act([Step("wait", listed[0])], snapshot_id=snapshot_id_of(tree))).ok


@pytest.mark.parametrize(
    ("selector", "root"),
    [
        ("text:Private order label", "main page"),
        ("text:Private order label", "frame"),
        ("text:Private order label", "subtree"),
        ("role:button:Private order label", "main page"),
        ("css:.private-order", "main page"),
        ("testid:private-order", "main page"),
    ],
)
async def test_ambiguous_wait_counts_matches_without_revealing_the_selector(
    app: Harness, selector: str, root: str
) -> None:
    assert (await app.act([HOME])).ok
    button = '<button class="private-order" data-testid="private-order">Private order label</button>'
    body = "<section aria-label='Panel'>" + button * 2 + "</section>"
    if root == "frame":
        await app.page.set_content("<iframe></iframe>")
        await app.page.frames[-1].set_content(body)
    else:
        await app.page.set_content(body)
    tree = await app.snapshot()
    scope = {"frame": frame_scopes(tree), "subtree": re.findall(r"(s\d+:e\d+) region Panel", long_refs(tree))}
    result = await app.act([Step("wait", selector, scope=scope[root][0] if root in scope else None)])
    error = str(result.error)
    assert not result.ok and result.steps_completed == 0
    assert f"Several elements (2) match in {root}" in error
    assert "private" not in error.lower()
    if selector.startswith(("text:", "role:")):
        hints = re.findall(r"\b((?:f\d+)?e\d+)\b", error)
        assert hints == re.findall(r"\b((?:f\d+)?e\d+) button Private order label", tree)
        assert len(hints) == 2 and snapshot_id_of(tree) in error
        assert (await app.act([Step("wait", hints[0])], snapshot_id=snapshot_id_of(tree))).ok


@pytest.mark.parametrize(
    "snapshot, target",
    [(True, "Private order label"), (False, "Private order label"), (True, "Private order")],
)
async def test_opening_wait_recovery_uses_only_delivered_refs(
    app: Harness, capsys: pytest.CaptureFixture[str], snapshot: bool, target: str
) -> None:
    from dokimos.surface.cli import main
    from test_report import issue, record, start

    run = "opening-wait"
    assert record(start(), run) == 0
    token = issue(capsys, run=run)
    assert (await app.act([HOME])).ok
    await app.page.set_content("<button>Private order label</button>")
    prior = snapshot_id_of(await app.snapshot())
    await app.page.route(
        "**/opening-wait",
        lambda route: route.fulfill(
            content_type="text/html", body="<button>Private order label</button>" * 2
        ),
    )
    app.page.set_default_timeout(250)
    steps = [
        Step("goto", "/opening-wait"),
        Step("wait", "text:" + target),
        Step("check", "css:h1", "visible"),
    ]
    result = await app.act(steps, run_id=token, snapshot=snapshot)
    error = str(result.error)
    assert not result.ok and result.steps_completed == 1 and result.screenshot_path
    assert "private" not in error.lower() and f"snapshot_id={prior}" not in error
    assert ("Several elements (2) match in main page" if target.endswith("label") else "timed out") in error
    assert main(argv=["report", run]) == 0
    assert '"error":"wait_timeout"' in capsys.readouterr().out
    hinted = re.findall(r"\b(?:f\d+)?e\d+\b", error)
    if snapshot:
        assert isinstance(result.snapshot, str)
        tree = result.snapshot
        assert hinted == re.findall(r"\b((?:f\d+)?e\d+) button Private order label", tree)
        assert len(hinted) == 2 and f"snapshot_id={snapshot_id_of(tree)}" in error
        chosen = hinted[0]
    else:
        assert result.snapshot is msgspec.UNSET
        assert not hinted and "No Snapshot is active for this page" in error and "browser_snapshot" in error
        tree = await app.snapshot()
        chosen = ref(tree, "button Private order label").split(":")[1]
    fresh = issue(capsys, attempt=2, run=run)
    recovered = await app.act([Step("wait", chosen)], run_id=fresh, snapshot_id=snapshot_id_of(tree))
    assert recovered.ok and recovered.steps_completed == 1


async def test_wait_snapshot_is_withheld_when_evidence_outlives_the_document(
    app: Harness, capture_hook: Capture, capsys: pytest.CaptureFixture[str]
) -> None:
    from dokimos.surface.cli import main
    from test_report import issue, record, start

    run = "opening-replaced"
    assert record(start(), run) == 0
    page, (capture, screenshot) = app.page, capture_hook
    await page.route(
        "**/opening-replaced",
        lambda route: route.fulfill(
            content_type="text/html", body="<button>Private order label</button>" * 2
        ),
    )

    async def replace_document(**kwargs: Any) -> bytes:
        png = await screenshot(**kwargs)
        await page.goto(app.cfg.app.base_url + "/items/2")
        return png

    capture.side_effect = replace_document
    steps = [Step("goto", "/opening-replaced"), Step("wait", "text:Private order label")]
    failed = await app.act(steps, run_id=issue(capsys, run=run), snapshot=True)
    error = str(failed.error)
    assert not failed.ok and failed.steps_completed == 1 and failed.screenshot_path
    assert "Several elements (2)" in error and "browser_snapshot" in error
    assert failed.snapshot is msgspec.UNSET and "snapshot_id=" not in error
    assert not re.findall(r"\b(?:f\d+)?e\d+\b", error)
    assert main(argv=["report", run]) == 0
    assert '"error":"wait_timeout"' in capsys.readouterr().out


async def test_missing_exact_text_wait_suggests_the_delivered_longer_name(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("<button>Private order label continued</button>")
    listed = ref(await app.snapshot(), "button Private order label continued")
    app.page.set_default_timeout(180)
    result = await app.act([Step("wait", "text:Private order label")])
    error = str(result.error)
    assert not result.ok and "timed out" in error
    snapshot_id, token = listed.split(":")
    assert token in error and f"snapshot_id={snapshot_id}" in error and "Private order label" not in error


async def test_duplicate_match_on_a_wait_allows_a_corrected_read(
    app: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    from dokimos.surface.cli import main
    from test_report import issue, record, start

    assert record(start(), "twice") == 0
    token = issue(capsys, run="twice")
    assert (await app.act([HOME])).ok
    await app.page.set_content("<h2>Panel</h2><h2>Panel</h2><button>Save</button>")
    failed = await app.act([Step("wait", "role:button:Save"), Step("wait", "role:heading:Panel")], token)
    assert failed.error and failed.steps_completed == 1 and failed.screenshot_path
    fresh = issue(capsys, attempt=2, run="twice")
    assert (await app.act([Step("wait", "role:button:Save")], run_id=fresh, screenshot=True)).ok
    assert main(argv=["report", "twice"]) == 0
    report = capsys.readouterr().out
    assert '"error":"wait_timeout"' in report and "Uncertain action" not in report


@pytest.mark.parametrize(
    ("run", "steps"),
    [
        ("skipped-write", [Step("wait", "text:Missing"), Step("click", "text:Open")]),
        ("check-before-write", [Step("check", "text:Missing", "visible"), Step("click", "text:Open")]),
        ("completed-write", [Step("click", "text:Open"), Step("wait", "text:Missing")]),
        ("unknown-wait-after-click", [Step("click", "text:Open"), Step("wait", "unknown-intent")]),
        ("select-after-write", [Step("click", "text:Open"), Step("select", "text:Open", "A")]),
        ("auth-before-write", [Step("goto", "/session"), Step("click", "text:Missing")]),
    ],
)
async def test_unsafe_batch_stays_locked(
    app: Harness, capsys: pytest.CaptureFixture[str], run: str, steps: list[Step]
) -> None:
    from test_report import issue, record, start

    assert record(start(), run) == 0
    token = issue(capsys, run=run)
    assert (await app.act([Step("goto", "/shell")])).ok
    app.page.set_default_timeout(200)
    failed = await app.act(steps, run_id=token, snapshot=True)
    assert not failed.ok and failed.snapshot is msgspec.UNSET
    assert record(dict(kind="batch", case="C0", attempt=1, revision="abc", record="item1"), run) == 1
    assert "Record locked by an uncertain action. Never replay." in capsys.readouterr().err


CUSTOM_SELECT = """<p>Other</p><button>Go</button><input aria-label="Name">
    <button role="combobox" aria-label="Pattern" aria-expanded="false" onclick="
        this.setAttribute('aria-expanded', true); list.hidden = false">No Change</button>
    <ul id="list" role="listbox" hidden><li role="option">P-A</li></ul>
    <select aria-label="Region"><option value="n">North</option></select>
    <table><tr><td><input aria-label="Quantity"></td><td><button>Add</button></td></tr></table>
    <script>let events = 0;
        for (const kind of ['input', 'change', 'click']) addEventListener(kind, () => events++);
    </script>"""


@pytest.mark.parametrize(
    ("run", "steps", "reason"),
    [
        ("unnamed-snapshot", [Step("click", "e1")], "snapshot_id"),
        ("scoped-ref", [Step("fill", "{Name}", "v", scope="{Name}"), Step("wait", "text:Other")], "alone"),
        ("invalid-later", [Step("click", "text:Go"), Step("check", "text:Go", "unpressed")], "pressed"),
        ("unlisted-later", [Step("click", "text:Go"), Step("click", "s1:e999")], "Stale reference"),
        ("custom-select", [Step("select", "{Pattern}", "Private"), Step("wait", "text:Go")], "option's ref"),
        ("filled-row", [Step("fill", "{Quantity}", "2"), Step("click", "{Add}")], "fresh Snapshot"),
        ("missing-option", [Step("select", "{Region}", "Private")], "no such option"),
    ],
)
async def test_refused_write_allows_a_corrected_request(
    app: Harness, capsys: pytest.CaptureFixture[str], run: str, steps: list[Step], reason: str
) -> None:
    from dokimos.surface.cli import main
    from test_report import issue, record, start

    assert record(start(), run) == 0
    assert (await app.act([Step("goto", "/shell")])).ok
    await app.page.set_content(CUSTOM_SELECT)
    tree = await app.snapshot()
    names = dict(Name="textbox Name", Pattern="combobox Pattern", Region="combobox Region")
    names |= dict(Quantity="textbox Quantity", Add="button Add")
    refs = {f"{{{key}}}": ref(tree, label) for key, label in names.items()}
    sent = [
        msgspec.structs.replace(
            step, target=refs.get(step.target or "", step.target), scope=refs.get(str(step.scope), step.scope)
        )
        for step in steps
    ]
    token = issue(capsys, run=run)
    refused = await app.act(sent, run_id=token)
    assert not refused.ok and refused.steps_completed == 0
    assert reason in str(refused.error) and "Private" not in str(refused.error)
    assert await app.page.evaluate("events") == 0
    assert main(argv=["report", run]) == 0
    report = capsys.readouterr().out
    after_admission = run in {"custom-select", "missing-option"}
    assert ('"error":"preflight"' in report) == after_admission and "Uncertain action" not in report
    next_token = issue(capsys, attempt=2, run=run) if after_admission else token
    if run == "custom-select":
        opened = await app.act([Step("click", refs["{Pattern}"])], run_id=next_token, snapshot=True)
        assert opened.ok and opened.snapshot and "option P-A" in opened.snapshot
    else:
        assert (await app.act([Step("wait", "text:Other")], run_id=next_token)).ok


@pytest.mark.parametrize("prior_entry", [False, True])
async def test_refused_select_preserves_the_previous_entry_state(app: Harness, prior_entry: bool) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(CUSTOM_SELECT)
    tree = await app.snapshot()
    if prior_entry:
        assert (await app.act([Step("fill", ref(tree, "textbox Name"), "Lee")])).ok
    refused = await app.act([Step("select", ref(tree, "combobox Pattern"), "P-A")])
    assert refused.steps_completed == 0 and "option's ref" in str(refused.error)
    add = await app.act([Step("click", ref(tree, "button Add"))])
    assert add.ok is not prior_entry
    if prior_entry:
        assert "fresh Snapshot" in str(add.error)
    assert await app.page.evaluate("events") == 1


async def test_an_open_custom_select_is_refused_and_its_option_can_be_clicked(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(CUSTOM_SELECT)
    opened = await app.act([Step("click", "role:combobox:Pattern")], snapshot=True)
    refused = await app.act([Step("select", ref(str(opened.snapshot), "combobox Pattern"), "P-A")])
    assert refused.steps_completed == 0 and "option's ref" in str(refused.error)
    assert (await app.act([Step("click", ref(str(opened.snapshot), "option P-A"))])).ok


async def test_select_waits_for_a_late_option_through_its_label(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(
        """<label id="label">Region <select></select></label><script>setTimeout(() => {
            document.querySelector('select').innerHTML = '<option value="n">North   East</option>';
        }, 300)</script>"""
    )
    assert (await app.act([Step("select", "css:#label", "North   East")])).ok


async def test_partial_table_check_needs_new_read_only_proof(
    app: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    from dokimos.surface.cli import main
    from test_report import issue, record, start

    run = "partial-table"
    assert record(start(), run) == 0
    assert (await app.act([HOME])).ok
    await app.page.set_content("<table><tr><td>North</td><td>11</td></tr></table>")
    row = Step("check", "css:tr", "visible")
    cell = Step("check", "role:cell:11", "visible")
    steps = [Step("wait", "css:table"), Step("check", "css:tr", "text=North11"), cell]
    failed = await app.act(steps, run_id=issue(capsys, run=run, expected="North 11"), screenshot=True)
    assert failed.check_failed and failed.steps_completed == 1 and failed.screenshot_path
    batch = dict(kind="batch", case="C0", attempt=1, revision="abc", record="item1")
    assert record(batch, run) == 1
    assert "new read-only Attempt" in capsys.readouterr().err
    assert main(argv=["report", run]) == 0
    report = capsys.readouterr().out
    assert "partial_check_failed" in report and "## C0 BLOCKED" in report
    fresh = issue(capsys, attempt=2, run=run, expected="North 11")
    with pytest.raises(ValueError, match="read-only Attempt"):
        await app.act([Step("click", "css:tr")], run_id=fresh)
    assert (await app.act([cell, row], run_id=fresh, screenshot=True)).ok
    claim = dict(kind="assessment", case="C0", attempt=2, batch=fresh, actual="North 11")
    assert record(claim | dict(decisive=True, conclusion="match"), run) == 0
    assert main(argv=["report", run]) == 0
    report = capsys.readouterr().out
    assert failed.screenshot_path in report and "## C0 PASS" in report


async def test_interrupted_batch(app: Harness, capsys: pytest.CaptureFixture[str]) -> None:
    from dokimos.surface.cli import main
    from test_report import record, start

    assert record(start(), "interrupt") == 0
    assert (
        record(
            dict(
                kind="decision",
                case="C0",
                attempt=1,
                note="Confirmed",
                authorized=True,
                verified=True,
                source="User",
                rule="Current",
                expected="Open visible",
            ),
            "interrupt",
        )
        == 0
    )
    batch = dict(kind="batch", case="C0", attempt=1, revision="abc", record="item1")
    capsys.readouterr()
    assert record(batch, "interrupt") == 0
    token = capsys.readouterr().out.strip()
    await app.act([HOME])
    task = asyncio.create_task(
        app.act([Step("eval", value="() => {window.saved=true;return new Promise(()=>{})}")], run_id=token)
    )
    await app.page.wait_for_function("window.saved===true", timeout=2000)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert record(batch, "interrupt") == 1
    assert "Record locked" in capsys.readouterr().err
    assert record(batch | {"record": "other"}, "interrupt") == 1
    assert "Record alias" in capsys.readouterr().err
    assert main(argv=["report", "interrupt"]) == 0
    assert "Uncertain action" in capsys.readouterr().out


@pytest.mark.parametrize("intent", ["VERIFY FIX", "UNCONFIRMED"])
async def test_grade_fix_evidence_and_preserve_older_reports(
    app: Harness, capsys: pytest.CaptureFixture[str], intent: str
) -> None:
    from dokimos.surface.cli import main
    from test_report import record, start

    run = "verify-" + intent.split()[0]
    case = dict(id="C0", intent=intent, criteria=["AC1"], pages=["/items"], prerequisites=[])
    assert record(start() | dict(cases=[case], selected=["C0"]), run) == 0
    proof = dict(
        source="visible",
        observed_ms=db.now_ms(),
        environment=app.cfg.app.base_url,
        component="web",
        revision="abc",
        correction="TEST-1",
    )
    key = dict(case="C0", attempt=1)
    decision = dict(
        kind="decision",
        **key,
        note="Verified in release panel",
        source="User",
        rule="Current",
        confirmed_intent="VERIFY FIX" if intent == "UNCONFIRMED" else None,
        authorized=True,
        verified=True,
        expected="Open visible",
        deployment_fix="TEST-1",
        deployment=proof,
    )
    assert record(decision, run) == 0
    capsys.readouterr()
    assert record(dict(kind="batch", **key, revision="abc", record="item1"), run) == 0
    token = capsys.readouterr().out.strip()
    config = Path(".dokimos/config.toml")
    original = config.read_text()
    try:
        config.write_text(original.replace(app.cfg.app.base_url, app.cfg.app.base_url + "/other"))
        with pytest.raises(ValueError, match="Invalid batch"):
            await app.act([HOME], token)
    finally:
        config.write_text(original)
    assert (await app.act([HOME, Step("check", "role:button:Open", "visible")], token, True)).ok
    assert (
        record(
            dict(
                kind="assessment",
                **key,
                batch=token,
                actual="Open visible",
                conclusion="match",
                decisive=True,
            ),
            run,
        )
        == 0
    )
    assert main(argv=["report", run]) == 0
    assert "Ticket verdict PASS" in capsys.readouterr().out

    journal = Path(".dokimos/runs", run, "report.jsonl")
    without_proof = re.sub(r',"deployment":\{[^}]+\}', "", journal.read_text())
    without_proof = re.sub(r',"environment":"[^"]+"', "", without_proof)
    journal.write_text(without_proof)
    assert main(argv=["report", run]) == 0
    assert "Ticket verdict BLOCKED" in capsys.readouterr().out
    journal.write_text(re.sub(r',"started_ms":\d+', "", without_proof))
    for _ in range(2):
        assert main(argv=["report", run]) == 0
        assert "Ticket verdict PASS" in capsys.readouterr().out


@pytest.mark.parametrize("command", ["run", "test", "bug-hunt"])
async def test_graded_scope(app: Harness, capsys: pytest.CaptureFixture[str], command: str) -> None:
    from dokimos.surface.cli import main
    from test_report import record, start

    assert record(start(command), command) == 0

    revision, fix = "abc", ""
    deployment: dict[str, object] | None = None

    async def check(case: str, attempt: int, contradiction: bool = False) -> None:
        key = dict(case=case, attempt=attempt)
        assert (
            record(
                dict(
                    kind="decision",
                    **key,
                    note="Visit home",
                    deployment_fix=fix,
                    deployment=deployment,
                    conditions="Viewer in Sample Agency",
                    checkpoint="Items",
                    expected="Open visible",
                    source="AC1",
                    rule="Current",
                    authorized=True,
                    verified=True,
                ),
                command,
            )
            == 0
        )
        capsys.readouterr()
        assert record(dict(kind="batch", **key, revision=revision, record="item"), command) == 0
        token = capsys.readouterr().out.strip()
        assert (await app.act([HOME])).ok
        if contradiction:
            await app.page.add_style_tag(content="button {display:none}")
        result = await app.act(
            [Step("check", "role:button:Open", "visible")],
            run_id=token,
            screenshot=True,
        )
        assert result.ok != contradiction
        assert (
            record(
                dict(
                    kind="assessment",
                    **key,
                    batch=token,
                    actual="Open missing" if contradiction else "Open visible",
                    conclusion="contradiction" if contradiction else "match",
                    decisive=True,
                ),
                command,
            )
            == 0
        )

    await check("C0", 1)
    await check("C1", 1)
    assert main(argv=["report", command]) == 0
    text = capsys.readouterr().out
    if command == "test":
        assert "Ticket verdict BLOCKED" in text and "PASS 2 · FAIL 0 · BLOCKED 18" in text
    elif command == "run":
        assert "Not reassessed" in text and text.count("Not rerun") == 18 and "Execution Scope PASS" in text
    else:
        assert "No confirmed defects found" in text
    await check("C1", 2, True)
    await check("C1", 3)
    capsys.readouterr()
    assert main(argv=["report", command]) == 0
    report = capsys.readouterr().out
    assert "PASS 1 · FAIL 1" in report
    assert {
        "test": "Ticket verdict FAIL",
        "run": "Execution Scope FAIL",
        "bug-hunt": "Confirmed defects found",
    }[command] in report
    assert main(argv=["report", command]) == 0
    assert capsys.readouterr().out == report
    revision = "next"
    await check("C1", 4)
    assert main(argv=["report", command]) == 0
    text = capsys.readouterr().out
    assert "PASS 0" in text
    fix = "Release linked to corrected control"
    await check("C1", 5)
    assert main(argv=["report", command]) == 0
    note_only = capsys.readouterr().out
    journal = Path(".dokimos/runs", command, "report.jsonl")
    original = journal.read_text()
    journal.write_text(re.sub(r',"started_ms":\d+', "", original))
    assert main(argv=["report", command]) == 0
    assert "PASS 1 · FAIL 0" in capsys.readouterr().out
    journal.write_text(original)
    fix = "TEST-1"
    deployment = dict(
        source="user",
        observed_ms=db.now_ms(),
        environment=app.cfg.app.base_url,
        component="web",
        revision=revision,
        correction=fix,
    )
    await check("C1", 6)
    assert main(argv=["report", command]) == 0
    assert "PASS 1 · FAIL 0" in capsys.readouterr().out
    assert "PASS 0" in note_only


@pytest.mark.parametrize("revision,decisive", [("unknown", True), ("abc", False)])
async def test_inconclusive_proof(
    app: Harness, capsys: pytest.CaptureFixture[str], revision: str, decisive: bool
) -> None:
    from dokimos.surface.cli import main
    from test_report import record, start

    run = "proof-" + revision
    assert record(start(), run) == 0
    key = dict(case="C0", attempt=1)
    assert (
        record(
            dict(
                kind="decision",
                **key,
                note="Visit home",
                expected="Open visible",
                source="AC1",
                rule="Current",
                authorized=True,
                verified=True,
            ),
            run,
        )
        == 0
    )
    capsys.readouterr()
    assert record(dict(kind="batch", **key, revision=revision, record="item"), run) == 0
    token = capsys.readouterr().out.strip()
    assert (await app.act([HOME], run_id=token, screenshot=True)).ok
    claim = dict(
        kind="assessment", **key, batch=token, actual="Open visible", conclusion="match", decisive=decisive
    )
    assert record(claim | dict(case="C1"), run) == 1
    assert record(claim, run) == 0
    assert main(argv=["report", run]) == 0
    assert "## C0 BLOCKED" in capsys.readouterr().out


async def test_shared_finding(app: Harness, capsys: pytest.CaptureFixture[str]) -> None:
    from dokimos.surface.cli import main
    from test_report import record, start

    ids = [f"C{i}" for i in range(7)]
    assert record(start("run") | {"selected": ids}, "shared") == 0
    for case in ids:
        key = dict(case=case, attempt=1)
        assert (
            record(
                dict(
                    kind="decision",
                    **key,
                    note=f"Visit {case}",
                    rule="Current",
                    expected="Open hidden" if case in ids[:5] else "Open visible",
                    source="AC1",
                    authorized=True,
                    verified=True,
                ),
                "shared",
            )
            == 0
        )
        capsys.readouterr()
        assert record(dict(kind="batch", **key, revision="abc", record=case), "shared") == 0
        token = capsys.readouterr().out.strip()
        assert (await app.act([HOME], run_id=token, screenshot=True)).ok
        claim = dict(
            kind="assessment",
            **key,
            batch=token,
            actual="Open visible",
            conclusion="contradiction",
            decisive=True,
            finding="1234567890abcdef",
        )
        assert record(claim, "shared") == 1
        claim.update(match_basis="Same control, same rule")
        assert record(claim | dict(cause="Invoice change"), "shared") == 1
        if case == "C5":
            claim.update(conclusion="match", relevance="unrelated", exclusion="Alerts outside AC1")
        elif case == "C6":
            claim.update(conclusion="match", relevance="unknown")
        assert record(claim, "shared") == 0
    assert main(argv=["report", "shared"]) == 0
    report = capsys.readouterr().out
    assert "FAIL 5" in report
    assert report.count("Finding 1234567890abcdef · C0, C1, C2, C3, C4") == 1
    assert report.count(".png") == 7
    assert "Exclusion C5 1234567890abcdef · Alerts outside AC1" in report
    assert "## C5 PASS" in report and "## C6 BLOCKED" in report


@pytest.mark.parametrize("changed", ["", "revision", "checkpoint", "conditions", "expected"])
async def test_later_confirmation(app: Harness, capsys: pytest.CaptureFixture[str], changed: str) -> None:
    from dokimos.surface.cli import main
    from test_report import record, start

    run = "suggest" + changed
    assert record(start("run"), run) == 0
    key = dict(case="C0", attempt=1)
    context = dict(revision="abc", checkpoint="Items", conditions="Viewer", expected="Open visible")
    decision = dict(
        kind="decision",
        **key,
        note="Open Items",
        rule="Suggestion",
        source="Design example",
        authorized=True,
        verified=True,
        **context,
    )
    assert record(decision, run) == 0
    capsys.readouterr()
    assert record(dict(kind="batch", **key, revision="abc", record="item"), run) == 0
    token = capsys.readouterr().out.strip()
    with pytest.raises(ValueError, match="read-only Attempt"):
        await app.act([Step("eval", value="() => window.saved=true")], run_id=token)
    assert (await app.act([HOME], run_id=token, screenshot=True)).ok
    assert record(dict(kind="decision", case="C1", attempt=1, note="Waiting"), run) == 0
    if changed:
        context[changed] = "different"
    claim = dict(
        kind="assessment",
        **key,
        batch=token,
        actual="Open visible",
        conclusion="match",
        decisive=True,
        confirmation=context,
    )
    assert record(claim, run) == 0
    assert main(argv=["report", run]) == 0
    assert ("## C0 BLOCKED" if changed else "## C0 PASS") in capsys.readouterr().out


@pytest.mark.parametrize("extra_page", [True, False])
@pytest.mark.parametrize(
    "command,passed,blocked",
    [
        ("test", "Ticket verdict PASS", "Ticket verdict BLOCKED"),
        ("run", "Execution Scope PASS", "Execution Scope BLOCKED"),
        ("bug-hunt", "No confirmed defects found", "Exploration blocked"),
    ],
)
async def test_resolution(
    app: Harness,
    capsys: pytest.CaptureFixture[str],
    extra_page: bool,
    command: str,
    passed: str,
    blocked: str,
) -> None:
    from dokimos.surface.cli import main
    from test_report import record as append
    from test_report import start

    run = "resolved" + command + str(extra_page)

    def record(event: object) -> int:
        return append(event, run)

    case = dict(id="C0", intent="UNCONFIRMED", criteria=["AC1"], pages=["/items"], prerequisites=[])
    scope = start(command) | dict(cases=[case], selected=["C0"], questions=["Goal?"], gaps=["Which?"])
    if extra_page:
        scope.update(pages=["/items", "AC1"])
    assert record(scope) == 0
    key = dict(case="C0", attempt=1)
    assert (
        record(
            dict(
                kind="decision",
                **key,
                note="Confirmed goal",
                confirmed_intent="CHECK BEHAVIOR",
                authorized=True,
                verified=True,
                rule="Current",
                source="AC1",
                expected="Open",
            )
        )
        == 0
    )
    capsys.readouterr()
    assert record(dict(kind="batch", **key, record="items", revision="abc")) == 0
    token = capsys.readouterr().out.strip()
    assert (await app.act([HOME], run_id=token, screenshot=True)).ok
    assert (
        record(
            dict(
                kind="assessment",
                **key,
                batch=token,
                actual="Open",
                decisive=True,
                conclusion="match",
                incidentals=["Alert unrelated per AC1"],
            )
        )
        == 0
    )
    assert main(argv=["report", run]) == 0
    text = capsys.readouterr().out
    assert blocked in text and "## C0 PASS" in text and "Alert unrelated" in text
    answer = dict(
        kind="review", source="user", reference="Check Open under AC1", evidence="User confirmed AC1"
    )
    assert record(answer | dict(item="q1", resolved=["Goal?"])) == 0
    assert record(answer | dict(item="g1", resolved=["Which?"])) == 0
    assert main(argv=["report", run]) == 0
    text = capsys.readouterr().out
    assert (passed in text) != (extra_page and command == "test")
    entry = re.findall(r"Entry (\d+)", text)[-1]
    assert (
        record(
            dict(
                kind="review",
                source="correction",
                reference=f"{run}:{entry}",
                item="g1",
                evidence="Wrong answer",
            )
        )
        == 0
    )
    assert main(argv=["report", run]) == 0
    assert blocked in capsys.readouterr().out
    assert record(answer | dict(item="g1", resolved=["Which?"], after=int(entry) + 1)) == 0
    assert record(dict(kind="review", reset_id="1234567890abcdef", counts={"unassigned_http": 1})) == 0
    assert main(argv=["report", run]) == 0
    text = capsys.readouterr().out
    assert blocked in text and "## C0 PASS" in text


async def test_read_only_prerequisite(app: Harness, capsys: pytest.CaptureFixture[str]) -> None:
    from dokimos.surface.cli import main
    from test_report import record, start

    run = "prereq"
    assert record(start(), run) == 0
    key = dict(case="C0", attempt=1)
    decision = dict(
        kind="decision",
        **key,
        note="Check role",
        rule="Prerequisite",
        source="Plan",
        expected="Viewer",
        verified=False,
    )
    assert record(decision, run) == 0
    batch = dict(kind="batch", **key, revision="abc", record="session")
    assert record(batch, run) == 1
    assert record(decision | dict(attempt=2, authorized=True), run) == 0
    capsys.readouterr()
    assert record(batch | dict(attempt=2), run) == 0
    token = capsys.readouterr().out.strip()
    with pytest.raises(ValueError, match="read-only Attempt"):
        await app.act([Step("click", "role:button:Open")], run_id=token)
    assert (await app.act([HOME], run_id=token, screenshot=True)).ok
    assert (
        record(
            dict(
                kind="assessment",
                case="C0",
                attempt=2,
                batch=token,
                actual="Viewer",
                conclusion="match",
                decisive=True,
            ),
            run,
        )
        == 0
    )
    assert main(argv=["report", run]) == 0
    assert "## C0 BLOCKED" in capsys.readouterr().out
    assert record(decision | dict(attempt=3, rule="Current", authorized=True, verified=True), run) == 0
    assert record(batch | dict(attempt=3), run) == 0


async def test_recovered_transition(app: Harness, capsys: pytest.CaptureFixture[str]) -> None:
    from test_report import recovered_transition

    await recovered_transition(app.browser.execute, capsys)
    assert await app.page.evaluate("window.visits") == 1


async def test_child_filter_keeps_its_query(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.route("**/graphql/filter", lambda route: route.fulfill(json={"data": {"items": []}}))
    update = """() => {
        const child = document.querySelector('iframe').contentWindow;
        child.history.pushState({}, '', '?filter=Open');
        return child.fetch('/graphql/filter').then(r => r.status);
    }"""
    result = await app.act([Step("eval", value=update)])
    assert result.ok and result.evidence and result.evidence["graphql_checked"] == 1
    assert "graphql_during_load" not in result.evidence


async def test_frame_starts_during_capture(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    entered, release = asyncio.Event(), asyncio.Event()

    async def hold(route: Route) -> None:
        entered.set()
        await release.wait()
        await route.fulfill(content_type="text/html", body="Ready")

    await app.page.route("**/slow-child", hold)
    monitor = Monitor(app.page, app.cfg.app, testing=True)

    async def capture() -> bytes:
        await app.page.evaluate(
            "document.body.appendChild(document.createElement('iframe')).src='/slow-child'"
        )
        await asyncio.wait_for(entered.wait(), 3)
        return await app.page.screenshot()

    try:
        _, (_, counts, _) = await monitor.run(capture)
        assert counts["frame_load_incomplete"] == 1
        assert "frame_load_incomplete" not in monitor.checkpoint().counts
    finally:
        release.set()
        monitor.close()


@pytest.mark.parametrize("kind,action", [("console", "console.error"), ("dialog", "alert")])
async def test_quartz_retry(app: Harness, capsys: pytest.CaptureFixture[str], kind: str, action: str) -> None:
    from dokimos.surface.cli import main
    from test_report import issue, record, start

    assert record(start("run") | dict(selected=["C0"]), "quartz") == 0
    assert (await app.act([HOME])).ok
    await app.page.set_content(f"<button onclick=\"{action}('Selection failed')\">Flint</button>")
    note = None
    for n in (1, 2):
        token = issue(capsys, attempt=n, run="quartz")
        steps = [Step("click", "text:Flint")] if n == 1 else [Step("check", "text:Flint", "visible")]
        assert (await app.act(steps, run_id=token, screenshot=True)).ok
        assert (
            record(
                dict(
                    kind="assessment",
                    case="C0",
                    attempt=n,
                    batch=token,
                    actual="Flint present",
                    decisive=True,
                    conclusion="match",
                ),
                "quartz",
            )
            == 0
        )
        assert main(argv=["report", "quartz"]) == 0
        text = capsys.readouterr().out
        assert ("## C0 BLOCKED" if n == 1 else "Execution Scope PASS") in text
        assert f"{kind} in " in text
        if n == 1:
            note = dict(kind="review", acknowledged=[f"{kind} in {token}"], evidence="Known background")
            assert record(note, "quartz") == 0
            assert main(argv=["report", "quartz"]) == 0
            assert "## C0 BLOCKED" in capsys.readouterr().out
        else:
            assert note is not None
            assert record(note, "quartz") == 0
    if kind == "console":
        saved = Path(".dokimos/runs/quartz/report.jsonl").read_text()
        assert '"message":"[withheld] failed"' in saved and "Selection failed" not in saved


async def test_quartz_guard(app: Harness, capsys: pytest.CaptureFixture[str]) -> None:
    from dokimos.surface.cli import main
    from test_report import issue, record, start

    assert record(start("run")) == 0
    assert (await app.act([HOME])).ok
    await app.page.set_content('<button onclick="this.remove()">Frost</button>')
    old = ref(await app.snapshot(), "button Frost")
    await app.snapshot()
    token = issue(capsys)
    refused = await app.act([Step("click", old)], run_id=token)
    assert not refused.ok and "same batch ID" in str(refused.error)
    assert main(argv=["report", "trial"]) == 0
    text = capsys.readouterr().out
    assert "preflight" not in text and "Uncertain action" not in text
    result = await app.browser.execute(Act([Step("click", "text:Frost")]))
    assert result.error and "batch" in result.error
    assert await app.page.get_by_text("Frost").count() == 1
    assert main(argv=["report", "trial", "--finish"]) == 0
    assert (await app.act([Step("click", "text:Frost")])).ok


async def test_spool_scan(app: Harness, capsys: pytest.CaptureFixture[str]) -> None:
    from test_report import issue, record, start

    assert record(start("run"), "spool") == 0
    assert (await app.act([HOME])).ok
    await app.page.set_content(
        "<aside><h2>Spool</h2>"
        + "<button>Shard</button>" * 85
        + """
        <footer style="position:fixed;bottom:0">
        <button onclick="sheet.show()">Forge</button></footer></aside>
        <dialog id="sheet" aria-label="Cradle">
        <button aria-controls="ribbon" onclick="ribbon.hidden=false">Unfurl</button>
        <section id="threads"><input type="search" aria-label="Thread"></section>
        <button onclick="threads.append(threads.firstChild.cloneNode())">Weave</button>
        <button disabled>Fuse</button>
        <button onclick="hint.hidden=false">Bind</button>
        <span role="alert" id="hint" hidden>Check the spindle</span></dialog>
        <div id="ribbon" role="listbox" hidden><span role="option">Floe</span></div>
        <button aria-controls="deck" onclick="deck.hidden=false">Twist</button>
        <div role="menu" id="deck" hidden><button>Hold</button>
        <button hidden id="melt" onclick="ice.showModal()">Dissolve</button></div>
        <dialog id="ice" aria-label="Thaw"></dialog>"""
    )

    miss = await app.snapshot(find="button Forge")
    assert "never proves absence" in miss
    tree = await app.snapshot()
    while "next=" in tree:
        tree = await app.snapshot(cursor=tree.split("next=")[1].split()[0])
    assert "button Forge" in tree and "Scan complete" in tree
    for n, name in enumerate(["Forge", "Unfurl", "Weave", "Bind", "Twist", "Dissolve"], 1):
        if name == "Dissolve":
            assert "button Dissolve" not in tree
            await app.page.evaluate("melt.hidden=false")
        token = issue(capsys, run="spool", attempt=n)
        assert (await app.act([Step("click", "text:" + name)], run_id=token)).ok
        tree = await app.snapshot(find="Cradle")
        assert "Unfiltered" in tree
        page = tree
        while "next=" in page:
            page = await app.snapshot(cursor=page.split("next=")[1].split()[0])
            tree += page
        if n == 2:
            assert "option Floe" in tree and "listbox" in tree
        if n == 3:
            assert "Additional searchbox Thread" in tree and "screenshot" in tree
        if n == 4:
            assert "Check the spindle" in tree
        if n == 6:
            assert "dialog Thaw" in tree


async def test_dropped_and_replaced_diagnostics_free_space(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    monitor = Monitor(app.page, app.cfg.app, testing=True)

    async def events() -> None:
        with monitor.phase("x" * 16200):
            await app.page.evaluate("console.error('first')")
        with monitor.phase("x" * 17000):
            await app.page.evaluate("console.error('oversized')")
        await app.page.evaluate("fetch('/500').then(r => r.text())")
        await monitor.settle()
        await app.page.evaluate("console.error('timeout')")

    try:
        _, (_, _, seen) = await monitor.run(events)
        assert [row["kind"] for row in seen.rows] == ["http", "console"]
        assert seen.rows[-1]["message"] == "timeout" and seen.dropped == 2
        network, console = seen.rows
        earlier = network | {"phase": ""}
        padding = "x" * (16383 - len(msgspec.json.encode([earlier, network])))
        earlier["phase"] = padding
        for prior in ((), (console,)):
            kept, _ = seen.after((earlier, *prior), 0)
            assert kept == (earlier, network) and len(msgspec.json.encode(kept)) == 16383
            overflow, _ = seen.after((earlier | {"phase": padding + "x"}, *prior), 0)
            assert network not in overflow
    finally:
        monitor.close()


async def test_flint_private_diagnostics(app: Harness, capsys: pytest.CaptureFixture[str]) -> None:
    from test_report import issue, record, start

    assert (await app.act([HOME])).ok
    await app.page.route(
        "**/graphql*",
        lambda route: route.fulfill(
            json={
                "errors": [{"message": "Selection failed for thread@frost.invalid"}],
                "data": {"mist": "frost-hidden"},
            }
        ),
    )
    assert record(start(), "flint") == 0
    token = issue(capsys, run="flint")
    script = """async()=>{
        await fetch('/graphql?mist=frost-hidden',{method:'POST',headers:{'Content-Type':'application/json'},
            body:JSON.stringify({operationName:'Twist',query:'mutation Twist { weave }',
            variables:{mist:'frost-hidden'}})}).then(r=>r.json());
        for(let i=0;i<27;i++)console.error('Selection failed token=frost-hidden')
    }"""
    result = await app.act([Step("eval", value=script)], run_id=token)
    assert result.evidence and result.evidence["console"] == 27
    saved = Path(".dokimos/runs/flint/report.jsonl").read_text()
    assert "frost-hidden" not in saved and "frost.invalid" not in saved
    obs = msgspec.json.decode(saved.splitlines()[-1])[1]
    assert len(obs["diagnostics"]) == 24 and obs["dropped"] == 4
    event = next(d for d in obs["diagnostics"] if d["kind"] == "graphql")
    assert event["operation"] == "Twist" and event["operation_kind"] == "mutation"
    assert event["status"] == 200 and event["duration_ms"] >= 0 and "Selection failed" in event["message"]
    assert "Twist" not in str(result)


async def test_frost_redirect(app: Harness, capsys: pytest.CaptureFixture[str]) -> None:
    from dokimos.surface.cli import main
    from test_report import issue, record, start

    assert record(start("run"), "frost") == 0
    token = issue(capsys, run="frost")
    stop = await app.act([Step("goto", "/redirect")], run_id=token)
    assert stop.auth_expired and not stop.steps_completed
    assert main(argv=["report", "frost"]) == 0
    text = capsys.readouterr().out
    assert "auth_navigation" in text and "## C0 BLOCKED" in text and "Uncertain action" not in text


@pytest.mark.parametrize("command", ["run", "test", "bug-hunt"])
async def test_advisory_scope(app: Harness, capsys: pytest.CaptureFixture[str], command: str) -> None:
    from dokimos.surface.cli import main
    from test_report import issue, record, start

    case = dict(id="C0", intent="CHECK BEHAVIOR", criteria=["Spindle"], pages=["/loom"], prerequisites=[])
    scope = start(command) | dict(criteria=["Spindle"], pages=["/loom"], cases=[case], selected=["C0"])
    notes = ["Spare links omitted", "Thread tests unknown", "Shared banner on /skein"]
    scope.update(gaps=notes, advisories={"g1": "mapping", "g2": "automation", "g3": "lead"})
    assert record(scope) == 0
    assert (await app.act([HOME])).ok
    await app.page.set_content("<button>Spindle</button>")
    token = issue(capsys, expected="Spindle visible")
    result = await app.act([Step("check", "role:button:Spindle", "visible")], run_id=token, screenshot=True)
    assert result.ok and result.screenshot_path
    claim = dict(kind="assessment", case="C0", attempt=1, actual="Spindle visible", batch=token)
    assert record(claim | dict(decisive=True, conclusion="match")) == 0
    assert main(argv=["report", "trial"]) == 0
    text = capsys.readouterr().out
    assert "## C0 PASS" in text and "Advisories" in text and all(note in text for note in notes)
    assert "Open items" not in text and "Questions and Gaps" not in text and "uncovered" not in text
    assert {
        "run": "Execution Scope PASS",
        "test": "Ticket verdict PASS",
        "bug-hunt": "Hunt Result No confirmed defects found",
    }[command] in text
    Path(result.screenshot_path).unlink()
    assert main(argv=["report", "trial"]) == 0
    assert "## C0 BLOCKED" in capsys.readouterr().out


async def test_confirm_display_only(app: Harness, capsys: pytest.CaptureFixture[str]) -> None:
    from dokimos.surface.cli import main
    from test_report import issue, record, start

    display, saved = "Spindle label unknown", "Persisted spindle setting unknown"
    scope = start("run") | dict(selected=["C0"], gaps=["Unlinked thread", display, saved])
    scope.update(advisories={"g1": "lead"}, observations={"g2": "C0"}, requirements={"g3": "C0"})
    assert record(scope) == 0
    assert (await app.act([HOME])).ok
    await app.page.set_content("<button>Spindle</button>")
    token = issue(capsys, expected="Spindle visible")
    assert (await app.act([Step("check", "text:Spindle", "visible")], run_id=token, screenshot=True)).ok
    claim = dict(kind="assessment", case="C0", attempt=1, actual="Spindle visible", batch=token)
    assert record(claim | dict(decisive=True, conclusion="match")) == 0
    review = dict(kind="review", source="observation", reference=token, evidence=claim["actual"])
    assert record(review | dict(item="g3", resolved=[saved])) == 1
    for field in ("reference", "evidence"):
        assert record(review | dict(item="g2", resolved=[display]) | {field: "private-frost"}) == 1
        error = capsys.readouterr().err
        assert "review." + field in error and "private-frost" not in error
    assert record(review | dict(item="g2", resolved=[display])) == 0
    assert main(argv=["report", "trial"]) == 0
    text = capsys.readouterr().out
    assert "## C0 PASS" in text and "Execution Scope BLOCKED" in text
    assert f'"Questions and Gaps":["{saved}"]' in text and "Unlinked thread" in text


@pytest.mark.parametrize(
    ("revision", "source", "status"),
    [("9.9.9", "user", "PASS"), ("pending", "declared", "BLOCKED"), ("frost", "unknown", "BLOCKED")],
)
async def test_frost_revision(
    app: Harness, capsys: pytest.CaptureFixture[str], revision: str, source: str, status: str
) -> None:
    from dokimos.surface.cli import main
    from dokimos.surface.context_packet import _fit_rules
    from test_report import record, start
    from test_stopping import decision

    notice = _fit_rules([f"Frost guard {i}" for i in range(120)], 680)[-1]
    assert record(start("run") | dict(gaps=[notice] if notice.startswith("Gap:") else [])) == 0
    assert (await app.act([HOME])).ok
    for case in ("C0", "C1"):
        assert record(decision(case) | dict(note="User confirmed the current release")) == 0
        capsys.readouterr()
        assert (
            record(
                dict(
                    kind="batch",
                    case=case,
                    attempt=1,
                    revision=revision,
                    revision_source=source,
                    record="frost",
                )
            )
            == 0
        )
        token = capsys.readouterr().out.strip()
        assert (await app.act([Step("check", "text:Open", "visible")], run_id=token, screenshot=True)).ok
        assert (
            record(
                dict(
                    kind="assessment",
                    case=case,
                    attempt=1,
                    batch=token,
                    actual="Open visible",
                    conclusion="match",
                    decisive=True,
                )
            )
            == 0
        )
    assert main(argv=["report", "trial"]) == 0
    text = capsys.readouterr().out
    assert f"Execution Scope {status}" in text
    assert text.count("Application revision unknown") == int(status == "BLOCKED")
    label = "user-confirmed" if status == "PASS" else "unknown"
    assert all(
        label in line
        for line in text.splitlines()
        if line.startswith(("## C0 ", "## C1 ", "Execution Scope"))
    )


@pytest.mark.parametrize("target", ["css:[", "unknown-intent"])
async def test_ice_interrupted_read(app: Harness, capsys: pytest.CaptureFixture[str], target: str) -> None:
    from dokimos.surface.cli import main
    from test_report import issue, record, start

    assert record(start("run")) == 0
    assert (await app.act([HOME])).ok
    token = issue(capsys)
    attempt = await app.act([Step("wait", target)], run_id=token)
    assert not attempt.ok and attempt.steps_completed == 0
    if target == "unknown-intent":
        assert all(prefix in str(attempt.error) for prefix in ["css:", "testid:", "role:", "text:"])
    assert main(argv=["report", "trial"]) == 0
    text = capsys.readouterr().out
    assert "Uncertain action" not in text and "## C0 BLOCKED" in text
    fresh = issue(capsys, attempt=2)
    assert (await app.act([Step("check", "text:Open", "visible")], run_id=fresh, screenshot=True)).ok


async def test_ice_panel(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
    <section><input aria-label="Frost"><span hidden id="hint" style="color:red">Select a thread</span>
    <footer style="position:fixed;bottom:0">
      <button onclick="hint.hidden=false">Bind</button><button>Cancel</button>
    </footer>
    </section>""")
    await app.snapshot()
    assert (await app.act([Step("click", "text:Bind")])).ok
    tree = await app.snapshot(find="missing")
    assert "Unfiltered" in tree and "Fixed region Bind" in tree and "Fixed region Cancel" in tree
    assert "Check validation: Select a thread" in tree


async def test_cut_emoji_keeps_the_server_running(app: Harness) -> None:
    from dokimos.surface.mcp_server import Server

    assert (await app.act([HOME])).ok
    await app.page.set_content(
        "<div role=alert>" + "x" * 139 + "📦</div><button id=b>Go</button><h1 id=h></h1>"
        "<script>b.ariaLabel='Bind \\ud83d'; h.textContent='Half \\ud83d'</script>"
    )
    server = Server(app.browser.database, browser=app.browser)
    for name, arguments in (
        ("browser_snapshot", {}),
        ("browser_act", {"steps": [{"op": "eval", "value": "h.textContent"}], "snapshot": True}),
        ("browser_act", {"steps": [{"op": "check", "target": "text:Missing", "value": "visible"}]}),
    ):
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call"}
        reply = await server.reply(
            msgspec.json.encode(request | {"params": {"name": name, "arguments": arguments}})
        )
        assert reply and msgspec.json.encode(reply)


async def test_info_only_keeps_the_page_refs_and_cursor(app: Harness) -> None:
    from dokimos.surface.mcp_server import Server

    assert (await app.act([HOME])).ok
    rows = "".join(f"<button onclick=\"document.title='{n}'\">Row {n}</button>" for n in range(9))
    await app.page.set_content(rows)
    tree = await app.snapshot(max_lines=4)
    before = await app.page.content()
    server = Server(app.browser.database, browser=app.browser)
    params = {"name": "browser_snapshot", "arguments": {"info_only": True}}
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
    for _ in range(2):
        reply = await server.reply(msgspec.json.encode(request))
        assert reply and "\nnow=" in reply["result"]["content"][0]["text"]
    assert await app.page.content() == before
    assert "Row 8" in await app.snapshot(max_lines=55, cursor=tree.split("next=")[1].split()[0])
    assert (await app.act([Step("click", ref(tree, "button Row 0"))])).ok
    assert await app.page.title() == "0"


async def test_frost_read_redirect(app: Harness, capsys: pytest.CaptureFixture[str]) -> None:
    from dokimos.surface.cli import main
    from test_report import issue, record, start

    assert record(start("run")) == 0
    token = issue(capsys)
    assert (await app.act([HOME])).ok
    stop = await app.act([Step("goto", "/redirect"), Step("wait", "text:Missing")], run_id=token)
    assert stop.auth_expired and not stop.steps_completed
    assert main(argv=["report", "trial"]) == 0
    report = capsys.readouterr().out
    assert "auth_read" in report and "Uncertain action" not in report and "## C0 BLOCKED" in report


@pytest.mark.parametrize("attribute", ["aria-controls", "aria-owns"])
async def test_ice_portal(app: Harness, attribute: str) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(f"""
    <dialog open><input role="combobox" aria-label="Crystal" {attribute}="ice"
      aria-expanded="true"></dialog>
    <div role="listbox"><button role="option" onclick="document.title='wrong'">Snow</button></div>
    <div id="ice" role="listbox"><button role="option" onclick="document.title='chosen'">Snow</button></div>
    """)
    opener = ref(await app.snapshot(), "combobox Crystal")
    tree = await app.snapshot(scope=opener, find="Snow")
    assert tree.count("option Snow") == 1
    assert (await app.act([Step("click", ref(tree, "option Snow"))])).ok
    assert await app.page.title() == "chosen"
    opener = ref(await app.snapshot(), "combobox Crystal")
    assert (await app.act([Step("click", "role:option:Snow", scope=opener)])).ok
    await app.page.evaluate("document.body.append(document.getElementById('ice').cloneNode(true))")
    opener = ref(await app.snapshot(), "combobox Crystal")
    with pytest.raises(ValueError, match="panel"):
        await app.snapshot(scope=opener, find="Snow")


async def test_frame_scope_ignores_opener_links_on_its_body(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("<iframe></iframe>")
    frame = app.page.frames[-1]
    await frame.set_content("""<body aria-controls="ice">
      <button onclick="document.title='outside'">Thaw</button>
      <div id="ice"><button>Snow</button></div></body>""")
    scope = frame_scopes(await app.snapshot())[-1]
    result = await app.act([Step("check", "role:button:Thaw", "visible", scope)])
    assert result.ok, result.error
    result = await app.act([Step("click", "role:button:Thaw", scope=scope)])
    assert result.ok, result.error
    assert await frame.title() == "outside"


async def test_glacier_hover_and_toasts(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
    <button aria-describedby="tip" onmouseenter="tip.hidden=false" onmouseleave="tip.hidden=true">Pin</button>
    <div role="tooltip" id="tip" hidden>Holds the flake</div>
    <div aria-live="polite"><div id="note" role="status">First ice</div>
    <div id="note" role="status">Second ice</div></div>
    <button onclick="setTimeout(()=>document.querySelector('[role=status]').remove(),5)">Expire</button>""")
    assert "Holds the flake" not in await app.snapshot()
    assert (await app.act([Step("hover", "text:Pin")])).ok
    shown = await app.snapshot()
    assert "Holds the flake" in shown and "First ice" in shown and "Second ice" in shown
    assert (await app.act([Step("click", "text:Expire")])).ok
    await app.page.get_by_text("First ice").wait_for(state="detached")
    after = await app.snapshot()
    assert "First ice" not in after and "Second ice" in after and "Holds the flake" not in after
    assert "never proves absence" in await app.snapshot(find="First ice")


async def test_glacier_recycled_row(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
    <div role="grid" style="overflow:auto;height:60px" onscroll="crystal.textContent='Flurry'">
    <div role="row"><div role="columnheader">Condition</div></div>
    <div role="row"><div role="gridcell" id="crystal">Clear</div>
    <input type="checkbox" aria-label="Activate"></div><div style="height:300px"></div></div>""")
    tree = await app.snapshot()
    target = ref(tree, "checkbox Activate")
    await app.page.get_by_role("grid").evaluate("node=>node.scrollTop=10")
    await app.page.get_by_text("Flurry").wait_for()
    result = await app.act([Step("click", target)])
    assert "Stale reference" in str(result.error) and result.steps_completed == 0
    assert not await app.page.get_by_role("checkbox").is_checked()


async def test_glacier_calendar(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
    <dialog open><input aria-label="Day">
    <button aria-controls="days" onclick="days.hidden=false">Calendar</button>
    <input type="number" aria-label="Duration" min="1" value="1">
    <button onclick="document.querySelector('[type=number]').stepUp()">Later</button></dialog>
    <div hidden id="days" role="grid"><div role="row"><button role="gridcell"
       onclick="document.querySelector('input').value='14'">14</button></div></div>""")
    assert (await app.act([Step("click", "text:Calendar")])).ok
    opener = ref(await app.snapshot(), "button Calendar")
    day = ref(await app.snapshot(scope=opener), "gridcell 14")
    assert (await app.act([Step("click", day), Step("click", "text:Later")])).ok
    assert await app.page.get_by_label("Day").input_value() == "14"
    assert await app.page.get_by_label("Duration").input_value() == "2"


async def test_glacier_state(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
    <div role="tablist"><button role="tab" aria-selected="true">Forecast</button></div>
    <button role="switch" aria-checked="false" onclick="this.ariaChecked='true'">Rain</button>
    <div role="tree"><div role="treeitem" aria-expanded="true">Drifts</div></div>
    <input type="range" aria-label="Depth">
    <span>Hail<button id=":w1:" onclick="this.parentElement.remove();count.innerText='Filters 1'">
    Remove hail</button></span><button id="count">Filters 2</button>""")
    before = await app.snapshot()
    assert "tab Forecast [selected=True]" in before and "switch Rain" in before
    assert "treeitem Drifts [expanded=True]" in before and "slider Depth" in before
    old = ref(before, "button Filters 2")
    assert (await app.act([Step("click", "text:Rain"), Step("click", "text:Remove hail")])).ok
    assert "Stale reference" in str((await app.act([Step("click", old)])).error)
    after = await app.snapshot()
    assert "switch Rain [checked=True]" in after and "Filters 1" in after and "Remove hail" not in after


async def test_glacier_typed_confirmation(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
    <dialog open aria-label="Shelf"><button data-testid="go">Proceed</button></dialog>
    <dialog open aria-label="Verify"><input aria-label="Phrase" oninput="finish.disabled=this.value!='thaw'">
    <button data-testid="go" disabled id="finish">Proceed</button></dialog>""")
    dialog = ref(await app.snapshot(), "dialog Verify")
    assert (await app.act([Step("check", "testid:go", "disabled", scope=dialog)])).ok
    assert (await app.act([Step("fill", "role:textbox:Phrase", "thaw", scope=dialog)])).ok
    dialog = ref(await app.snapshot(), "dialog Verify")
    assert (await app.act([Step("check", "testid:go", "enabled", scope=dialog)])).ok


async def test_glacier_modules(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
    <nav><button data-testid="swap" onclick="notice.showModal()">Switch</button></nav>
    <iframe id="winter" srcdoc="<h1>Flurries</h1>"></iframe>
    <iframe hidden id="spring" srcdoc="<h1>Blossoms</h1>"></iframe>
    <dialog id="notice"><p>Discard edits</p>
    <button onclick="winter.hidden=true; spring.hidden=false; notice.close()">Continue</button></dialog>""")
    tree = await app.snapshot()
    assert "Flurries" in tree and "Blossoms" not in tree
    assert (await app.act([Step("click", "testid:swap")])).ok
    tree = await app.snapshot()
    assert "Discard edits" in tree and "Blossoms" not in tree
    assert (await app.act([Step("click", "text:Continue")])).ok
    tree = await app.snapshot()
    assert "Blossoms" in tree and "Flurries" not in tree


@pytest.mark.parametrize("state", ["Loading flakes", "Access withheld"])
async def test_glacier_not_ready(app: Harness, state: str) -> None:
    assert (await app.act([HOME])).ok
    busy = state.startswith("Loading")
    role = "progressbar" if busy else "alert"
    await app.page.set_content(f"""
    <main aria-busy="{str(busy).lower()}"><div role="{role}" aria-label="{state}">{state}</div>
    <canvas role="img" aria-label="Drift map"></canvas></main>""")
    tree = await app.snapshot()
    assert state in tree and "Drift map" in tree
    assert "Canvas content not observable" in tree
    result = await app.act([Step("check", "text:Flake records ready", "visible")])
    assert not result.ok and result.check_failed


type Visit = Callable[..., Awaitable[tuple[StepResult, dict[str, Any]]]]
LOUD = "console.error('Load of order 41 failed at https://api.example.test/orders?key=frost-hidden')"


async def test_startup_notice_preview_withholds_unclassified_words(visit: Visit) -> None:
    _, saved = await visit("console.error('Acmefield Stratuspeak load failed')")
    row = saved["diagnostics"][0]
    assert "load failed" in row["message"] and "Acmefield Stratuspeak" not in row["message"]
    assert re.fullmatch("[0-9a-f]{64}", row["grant"])


@pytest_asyncio.fixture(loop_scope="module")
async def visit(app: Harness, capsys: pytest.CaptureFixture[str]) -> AsyncIterator[Visit]:
    """Serve pages at /noisy that run this script, act in a recorded batch and return what was saved."""
    from test_report import issue, record, start

    served = {"script": ""}
    page = """<h1>Orders</h1><a href="/noisy/2">Next</a><script src="/main.js?v=1"></script>"""

    async def respond(route: Route) -> None:
        url = route.request.url
        if "main.js" in url or "other.js" in url:
            await route.fulfill(body=served["script"], content_type="text/javascript; charset=utf-8")
        else:
            await route.fulfill(body=served.get("page") or page, content_type="text/html; charset=utf-8")

    async def act(script: str, *steps: Step, html: str = "") -> tuple[StepResult, dict[str, Any]]:
        served.update(script=script, page=html)
        if Path(".dokimos/runs/notices").exists():
            batch = dict(kind="batch", case="C0", attempt=1, revision="abc", record="item1")
            assert record(batch, "notices") == 0
            token = capsys.readouterr().out.strip()
        else:
            assert record(start("run") | dict(selected=["C0"]), "notices") == 0
            token = issue(capsys, run="notices")
        result = await app.act(list(steps or [Step("goto", "/noisy/1")]), run_id=token)
        journal = Path(".dokimos/runs/notices/report.jsonl").read_text()
        assert "frost-hidden" not in journal + str(result) and "order 41" not in journal + str(result)
        return result, msgspec.json.decode(journal.splitlines()[-1])[1]

    pattern = re.compile(r"/noisy/|/(main|other)\.js|outside\.example\.test")
    context = app.page.context
    await context.route(pattern, respond)
    try:
        yield act
    finally:
        await context.unroute(pattern)
        approvals().unlink(missing_ok=True)


def approvals() -> Path:
    return Path.home() / ".local/share/dokimos/console.allow"


def approve(*digests: str) -> None:
    path = personal_storage(create=True) / "console.allow"
    path.write_text("".join(digest + "\n" for digest in digests))
    path.chmod(0o600)


def grants(saved: dict[str, Any]) -> list[str]:
    return [row["grant"] for row in saved["diagnostics"] if "grant" in row]


async def test_a_user_approves_a_startup_notice_once_for_every_page(
    visit: Visit, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from dokimos.surface.cli import main
    from test_guard import run_guard

    result, saved = await visit(LOUD)
    assert result.ok and result.evidence and result.evidence["console"] == 1
    (digest,) = grants(saved)
    assert "failed at" in saved["diagnostics"][0]["message"]
    assert main(argv=["report", "notices"]) == 0
    report = capsys.readouterr().out
    assert "order 41" not in report and "frost-hidden" not in report
    (command,) = [line for line in report.splitlines() if line.startswith("sh -c")]
    assert digest in command and not approvals().exists()
    event = {"tool_name": "Bash", "tool_input": {"command": command}}
    guard = msgspec.json.decode(run_guard(event, Path.cwd(), monkeypatch, capsys))
    assert guard["hookSpecificOutput"]["permissionDecision"] == "ask"
    subprocess.run(command, shell=True, check=True, cwd="/")  # noqa: S602 - the exact text a user pastes
    assert approvals().read_text() == digest + "\n" and stat.S_IMODE(approvals().stat().st_mode) == 0o600

    # A repeated notice, another Page and a new cache-busting query are still the same notice.
    html = "<script src='/main.js?v=2'></script>"
    result, saved = await visit(f"for (let i = 0; i < 35; i++) {LOUD}", Step("goto", "/noisy/9"), html=html)
    assert result.ok and result.evidence and not result.errors_observed
    assert (result.evidence["console"], result.evidence["approved_notice"]) == (0, 35)
    assert {row["kind"] for row in saved["diagnostics"]} == {"notice"}
    assert main(argv=["report", "notices"]) == 0
    report = capsys.readouterr().out
    assert "35 approved startup notices in " + saved["began"]["binding"]["batch"] in report
    assert report.count("sh -c") == 1


CLICKED = "<h1>Orders</h1><button onclick='" + LOUD.replace("'", "&quot;") + "'>Go</button>"
OPEN, NEXT = Step("goto", "/noisy/1"), Step("click", "text:Next")


@pytest.mark.parametrize(
    ("script", "steps", "html"),
    [
        (LOUD.replace("41", "42"), [OPEN], ""),
        (LOUD.replace("41", "41 "), [OPEN], ""),
        (LOUD.replace("41", "41\\u200b"), [OPEN], ""),
        (LOUD.replace("order 41 failed", "order', 41, 'failed"), [OPEN], ""),
        ("console.error('Failed to load resource: load failed')", [OPEN], ""),
        (LOUD.replace(")", ", {status: 500})"), [OPEN], ""),
        (LOUD, [OPEN], "<script src='/other.js'></script>"),
        (LOUD, [OPEN], "<iframe src='https://outside.example.test/'></iframe>"),
        (LOUD, [OPEN, Step("click", "text:Go")], "<script></script>" + CLICKED),
        ("", [OPEN, Step("eval", value=f"() => {LOUD}")], ""),
        (LOUD, [Step("eval", value="() => 1"), OPEN], ""),
    ],
    ids="number space invisible arguments resource object script frame click eval later-goto".split(),
)
async def test_anything_else_still_blocks_after_an_approval(
    app: Harness, visit: Visit, script: str, steps: list[Step], html: str
) -> None:
    _, saved = await visit(LOUD)
    approve(*grants(saved))
    if html.startswith("<iframe"):
        frame = f"<script src='{app.cfg.app.base_url}/main.js'></script>"
        await app.page.route("https://outside.example.test/", lambda route: route.fulfill(body=frame))
    try:
        result, saved = await visit(script, *steps, html=html)
    finally:
        await app.page.unroute("https://outside.example.test/")
    assert result.ok and result.evidence and result.evidence["console"] == 1, result
    assert "approved_notice" not in result.evidence and result.errors_observed
    assert approvals().read_text().strip() not in grants(saved)


async def test_an_approval_never_covers_a_click_that_opens_a_page_or_a_late_error(
    app: Harness, visit: Visit
) -> None:
    _, saved = await visit(LOUD)
    approve(*grants(saved))
    result, _ = await visit(LOUD, NEXT)
    assert app.page.url.endswith("/noisy/2")
    assert result.evidence and result.evidence["console"] == 1 and "approved_notice" not in result.evidence
    await visit(f"setTimeout(() => {LOUD}, 400)")
    async with app.page.expect_console_message():
        pass
    result, _ = await visit("", Step("check", "css:h1", "visible"))
    assert result.evidence and result.evidence["unassigned_console"] == 1
    assert "approved_notice" not in result.evidence


async def test_an_approved_notice_never_hides_other_activity(visit: Visit) -> None:
    _, saved = await visit(LOUD)
    approve(*grants(saved))
    other = "reportError(new Error('x')); fetch('/500'); fetch('/graphql', {method: 'POST', body: '{}'})"
    result, saved = await visit(f"{LOUD}; console.error('Another failure'); {other}")
    assert result.evidence and result.evidence["approved_notice"] == 1
    assert [result.evidence[kind] for kind in ("console", "page", "http", "graphql_errors")] == [1, 1, 1, 1]
    assert len(result.errors_observed) == 4


async def test_each_startup_error_has_its_own_digest(app: Harness, visit: Visit) -> None:
    base = app.cfg.app.base_url
    printed = [
        # The same characters, split differently between the script address and the message.
        f"eval('console.error(\"c\")//# sourceURL={base}/a%22,%22b')",
        f'eval(\'console.error("b\\\\",\\\\"c")//# sourceURL={base}/a\')',
        f"eval('console.error(\"bc\")//# sourceURL={base}/a')",
        f"eval('console.error(\"c\")//# sourceURL={base}/ab')",
        # Long and unusual text is withheld from the preview and still compared in full.
        "console.error('\\u202e\\u0301\\u{1f469}'.repeat(3000) + 'a')",
        "console.error('\\u202e\\u0301\\u{1f469}'.repeat(3000) + 'b')",
        "console.error('e\\u0301')",
        "console.error('\\u00e9')",
    ]
    _, saved = await visit(";".join(printed))
    assert len(set(grants(saved))) == len(printed) == len(saved["diagnostics"])
    assert [row["message"] for row in saved["diagnostics"][4:6]] == ["[withheld]"] * 2
    # Text that Chrome shortens, cannot encode or prints at any length has no digest to approve.
    odd = [
        "'\\ud800'",
        "10n",
        "undefined",
        "new Error('x')",
        "['x']",
        "Symbol('x')",
        "'x'.repeat(65537)",
        "''",
    ]
    result, saved = await visit(";".join(f"console.error({value})" for value in odd))
    assert result.evidence and result.evidence["console"] == len(odd) and not grants(saved)


@pytest.mark.parametrize("problem", ["link", "hard link", "mode", "word", "case", "joined", "binary", "huge"])
async def test_an_unsafe_approval_file_approves_nothing(visit: Visit, tmp_path: Path, problem: str) -> None:
    _, saved = await visit(LOUD)
    (digest,) = grants(saved)
    approve(digest)
    path = approvals()
    if problem == "link":
        path.rename(tmp_path / "real")
        path.symlink_to(tmp_path / "real")
    elif problem == "hard link":
        (tmp_path / "real").hardlink_to(path)
    elif problem == "mode":
        path.chmod(0o640)
    else:
        extra = {"word": "yes", "case": digest.upper(), "joined": digest * 2, "binary": "\xff"}
        path.write_text(digest + "\n" + (extra.get(problem) or "\n".join(["a" * 64] * 1100)))
    result, _ = await visit(LOUD)
    assert result.ok and result.evidence and result.evidence["console"] == 1
    assert "approved_notice" not in result.evidence


@pytest.mark.parametrize("enabled", [False, True])
async def test_keep_raw_console_saves_full_errors_privately_when_opted_in(
    app: Harness, capsys: pytest.CaptureFixture[str], enabled: bool
) -> None:
    from dokimos.surface.cli import main
    from test_report import issue, record, start

    long_msg = "Structured failure {code: 500} ORDER_TOKEN_123 " + ("detail " * 40)
    assert len(long_msg) > 300
    script = f"console.error({msgspec.json.encode(long_msg).decode()}); console.error(new Error('boom-raw'));"
    html = "<h1>Raw Console</h1><script src='/raw.js?v=1'></script>"

    async def respond(route: Route) -> None:
        if "raw.js" in route.request.url:
            await route.fulfill(body=script, content_type="text/javascript; charset=utf-8")
        else:
            await route.fulfill(body=html, content_type="text/html; charset=utf-8")

    run_id = "rawon" if enabled else "rawoff"
    await app.page.context.route(re.compile(r"/noisy-raw|/raw\.js"), respond)
    try:
        assert record(start("run") | dict(selected=["C0"]), run_id) == 0
        token = issue(capsys, run=run_id)
        async with limited(app, keep_raw_console=enabled) as live:
            outcome = await live.execute(Act([Step("goto", "/noisy-raw")], run_id=token))
        assert outcome.result and outcome.result.ok and outcome.result.evidence
        assert outcome.result.evidence["console"] == 2
        journal = Path(f".dokimos/runs/{run_id}/report.jsonl").read_text()
        assert "ORDER_TOKEN_123" not in journal and "boom-raw" not in journal
        saved = msgspec.json.decode(journal.splitlines()[-1])[1]
        assert saved["diagnostics"][0]["message"] == "[withheld]"
        assert main(argv=["report", run_id]) == 0
        report = capsys.readouterr().out
        assert "ORDER_TOKEN_123" not in report and "boom-raw" not in report
        raw_path = Path(f".dokimos/runs/{run_id}/console-raw.jsonl")
        if not enabled:
            assert not raw_path.exists()
            assert "raw_console" not in journal and "console-raw.jsonl" not in report
        else:
            assert stat.S_IMODE(raw_path.stat().st_mode) == 0o600
            assert saved["raw_console"] is True
            assert f".dokimos/runs/{run_id}/console-raw.jsonl" in report and token in report
            rows = [msgspec.json.decode(line) for line in raw_path.read_text().splitlines()]
            assert len(rows) == 2
            assert rows[0]["batch"] == token and rows[0]["index"] == 1
            assert rows[0]["text"] == long_msg and rows[0]["url"].endswith("/raw.js?v=1")
            assert rows[0]["grant"] == saved["diagnostics"][0]["grant"]
            assert rows[1]["batch"] == token and rows[1]["index"] == 2
            assert "boom-raw" in rows[1]["text"] and "grant" not in rows[1]
    finally:
        await app.page.context.unroute(re.compile(r"/noisy-raw|/raw\.js"))
