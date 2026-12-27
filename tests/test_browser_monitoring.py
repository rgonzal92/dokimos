import asyncio
import base64
import re
import stat
import subprocess
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, closing, suppress
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock

import msgspec
import pytest
import pytest_asyncio
from playwright.async_api import (
    BrowserContext,
    Error,
    Route,
    async_playwright,
)

from browser_harness import HOME, Harness, limited
from browser_harness import app as app
from browser_harness import browser as browser
from browser_harness import empty_database as empty_database
from dokimos.browser import auth
from dokimos.browser.connection import Browser
from dokimos.browser.monitors import Monitor
from dokimos.core.config import App, WorkspaceConfig
from dokimos.core.files import personal_storage
from dokimos.core.models import Act, Reset, Snapshot, StepResult
from dokimos.core.models import MacroStep as Step
from dokimos.store import db
from dokimos.store import navigation as nav

pytestmark = pytest.mark.asyncio(loop_scope="module")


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
    from report_helpers import issue, record, start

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
    """Looking for a control to save asks whether it sits in a row. This one opens a window when asked."""
    assert (await app.act([HOME])).ok
    page = app.page
    nav.ensure_page(app.conn, "/items/:id")
    await page.set_content("""<button id="edit" onclick="edits++">Edit</button><script>
        let edits=0, lookups=0;
        const edit=document.querySelector('button');
        edit.closest=()=>{ lookups++; window.open(); return null; };
    </script>""")
    async with page.expect_popup():
        result = await app.act([Step("click", "text:Edit", save_as="edit")])
    assert await page.evaluate("[lookups, edits]") == [1, 0] and "Popup request" in str(result.error)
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
    await app.snapshot()
    async with app.page.expect_popup():
        await app.page.evaluate("window.open('about:blank')")
    assert app.page.url == "about:blank" and app.browser.info().page == "open"
    await app.reset(False)
    expired = await app.act([HOME, Step("eval", value="fetch('/401').then(r => r.status)")])
    assert not expired.ok and not expired.auth_expired and app.is_open
    await app.reset(False)
    assert app.browser.info().page == "none" and not app.is_open


async def test_extra_page_does_not_wait_for_popup() -> None:
    ctx_handlers: dict[str, Callable[..., Any]] = {}
    cdp_handlers: dict[str, Callable[..., Any]] = {}

    class FakeCdp:
        def on(self, event: str, fn: Callable[..., Any]) -> None:
            cdp_handlers[event] = fn

        async def send(self, *_: object) -> None:
            pass

        def remove_listener(self, event: str, fn: Callable[..., Any]) -> None:
            assert cdp_handlers.pop(event) == fn

    class Context:
        pages = [object()]

        def on(self, event: str, fn: Callable[..., Any]) -> None:
            ctx_handlers[event] = fn

        def remove_listener(self, event: str, fn: Callable[..., Any]) -> None:
            assert ctx_handlers.pop(event) == fn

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
        with monitor.paused():
            assert not ctx_handlers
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
    assert not ctx_handlers and not cdp_handlers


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
        await app.snapshot()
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
    from report_helpers import issue, record, start

    run = "child-start-" + hold
    assert record(start(page="/items/:id"), run) == 0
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
    await app.snapshot()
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
    from report_helpers import issue, record, start

    run = "graphql-" + request_path
    assert record(start(page="/items/:id"), run) == 0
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
    from report_helpers import issue, record, start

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
    from report_helpers import issue, record, start

    run = "activity"
    ready = "Open control visibility unknown"
    assert record(start("run", "/items/:id") | dict(gaps=[ready], observations={"g1": "C1"}), run) == 0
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


async def test_requests_outlive_batch(app: Harness, capsys: pytest.CaptureFixture[str]) -> None:
    from dokimos.surface.cli import main
    from report_helpers import issue, record, start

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


async def test_wait_snapshot_is_withheld_when_evidence_outlives_the_document(
    app: Harness, capture_hook: Capture, capsys: pytest.CaptureFixture[str]
) -> None:
    from dokimos.surface.cli import main
    from report_helpers import issue, record, start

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
    from report_helpers import issue, record, start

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
    from report_helpers import issue, record, start

    assert record(start("run"), "frost") == 0
    token = issue(capsys, run="frost")
    stop = await app.act([Step("goto", "/redirect")], run_id=token)
    assert stop.auth_expired and not stop.steps_completed
    assert main(argv=["report", "frost"]) == 0
    text = capsys.readouterr().out
    assert "auth_navigation" in text and "## C0 BLOCKED" in text and "Uncertain action" not in text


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
    from report_helpers import issue, record, start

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
        (
            LOUD,
            [OPEN, Step("wait", "css:iframe#loaded")],
            """<iframe src="https://outside.example.test/" onload="this.id='loaded'"></iframe>""",
        ),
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
    from report_helpers import issue, record, start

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


async def test_dialog_replaced_after_capture_cannot_earn_scan_credit(
    app: Harness, capture_hook: Capture, capsys: pytest.CaptureFixture[str]
) -> None:
    from test_accessibility import check_scan

    assert (await app.act([HOME])).ok
    capture, screenshot = capture_hook

    async def replace_dialog(**kwargs: Any) -> bytes:
        image = await screenshot(**kwargs)
        await app.page.locator("dialog").evaluate("el=>el.replaceWith(el.cloneNode(true))")
        return image

    capture.side_effect = replace_dialog
    scene = ("<dialog open><button>Save</button></dialog>", dict(region="dialog"), "BLOCKED", "changed state")
    await check_scan(app.page, app.browser.execute, capsys, scene, Reset(False))
