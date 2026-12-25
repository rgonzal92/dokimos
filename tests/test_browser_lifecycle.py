import asyncio
import re
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock

import msgspec
import pytest
import pytest_asyncio
from playwright.async_api import (
    BrowserContext,
    Error,
    Page,
    Route,
    async_playwright,
)

from browser_harness import HOME, Harness, ref
from browser_harness import app as app
from browser_harness import browser as browser
from browser_harness import empty_database as empty_database
from diagnostics import record
from dokimos.browser import auth
from dokimos.browser.auth import SAVED_WRITE_GRACE, SAVED_WRITE_QUIET
from dokimos.browser.connection import Browser
from dokimos.core.config import App, WorkspaceConfig
from dokimos.core.files import personal_storage
from dokimos.core.models import Act, Reset, Snapshot
from dokimos.core.models import MacroStep as Step

pytestmark = pytest.mark.asyncio(loop_scope="module")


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
    from report_helpers import issue, record, start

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


@pytest.mark.parametrize("path", ["/login", "/login/return", "/bounce"])
async def test_login_stops_batch(app: Harness, path: str) -> None:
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
        assert again.info().page == "none"
        result = (await again.execute(Act([Step("click", old)]))).result
        assert result and result.steps_completed == 0 and "Current snapshot=none" in str(result.error)
    finally:
        await again.close()


async def test_deferred_temporary_launch_uses_current_settings(app: Harness) -> None:
    cfg = app.cfg
    browser = Browser(app.browser.database, load_cfg=lambda: cfg, driver=app.driver)
    try:
        assert not (await browser.execute(Reset(False))).error
        cfg = msgspec.structs.replace(
            cfg, app=msgspec.structs.replace(cfg.app, base_url="https://example.test")
        )
        assert not (await browser.execute(Snapshot())).error
        info = browser.info()
        assert not info.changed and not info.owned
        assert not (await browser.execute(Reset(False))).error
        cfg = msgspec.structs.replace(cfg, browser=msgspec.structs.replace(cfg.browser, shared=True))
        assert (await browser.execute(Snapshot())).error
    finally:
        await browser.close()
