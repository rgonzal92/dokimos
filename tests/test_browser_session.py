"""TEST-006 through TEST-008 against a disposable local application."""

import asyncio
import re
import stat
import time
from collections.abc import AsyncIterator
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from playwright.async_api import BrowserContext, Locator, Page

from dokimos.browser import auth
from dokimos.browser.session import LOGIN, BrowserSession
from dokimos.core.config import App, Browser, WorkspaceConfig
from dokimos.core.models import MacroStep as Step
from dokimos.store import db
from dokimos.store import navigation as nav
from synthetic_app import serve, system_browser

pytestmark = pytest.mark.asyncio(loop_scope="module")
HOME = Step("goto", "/items/1")


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def browser(tmp_path_factory: pytest.TempPathFactory) -> AsyncIterator[BrowserSession]:
    workspace = tmp_path_factory.mktemp("browser")
    async with serve() as address:
        cfg = WorkspaceConfig(
            App(address, allowed_hosts=("127.0.0.1",), auth_hosts=("localhost",), ignore_noise=("/ignored",)),
            Browser(executable_path=system_browser()),
        )
        with pytest.MonkeyPatch.context() as patch:
            patch.chdir(workspace)
            patch.setenv("HOME", str(tmp_path_factory.mktemp("browser-home")))
            Path(".dokimos").mkdir(mode=0o700)
            Path(".dokimos/config.toml").write_text(f'[app]\nbase_url="{address}"\n')
            with closing(db.connect(Path(".dokimos/state.db"))) as conn:
                session = BrowserSession(cfg, conn)
                try:
                    yield session
                finally:
                    await session.close()


@pytest_asyncio.fixture(loop_scope="module")
async def app(browser: BrowserSession) -> BrowserSession:
    await browser.reset(reload_auth=False)
    return browser


def ref(snapshot: str, label: str) -> str:
    match = re.search(r"(s\d+:(?:f\d+)?e\d+) " + label, snapshot)
    assert match, snapshot
    return match[1]


async def test_heal_frame_and_replay(app: BrowserSession, monkeypatch: pytest.MonkeyPatch) -> None:
    start = await app.act([HOME])
    assert start.ok and start.matched_route == "/items/:id"
    snapshot = await app.snapshot()
    submit = ref(snapshot, "button Submit")
    assert ":f1e" in submit
    assert "Submit" in await app.snapshot(scope=submit.split("e")[0])
    current = await app.snapshot()
    details = ref(current, "button Details")
    assert "Stale" in str((await app.act([Step("click", submit)])).error)
    submit = ref(current, "button Submit")
    result = await app.act(
        [Step("click", submit, save_as="submit_order"), Step("click", details)], save_macro="order"
    )
    assert result.ok
    saved = nav.get_macro(app.conn, "order")
    assert saved == (Step("click", "submit_order"), Step("click", "button_details"))
    assert saved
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
    assert "private" not in result.current_url
    assert await app.page.frame_locator("#form").locator("#save").get_attribute("title") == "sent"
    assert (await app.act(list(saved))).healed_locators == ()
    blocked.assert_not_called()
    row = app.conn.execute("SELECT * FROM locator_cache WHERE intent='submit_order'").fetchone()
    assert (row["test_id"], row["heal_count"], row["hit_count"], row["a11y_regressed"]) == ("v2", 1, 2, 0)
    samples = app.conn.execute("SELECT sample_path FROM route_samples").fetchall()
    assert {row[0] for row in samples} >= {"/items/1", "/items/2"}
    assert not any("private" in row[0] for row in samples)


async def test_ambiguous_then_missing_label(app: BrowserSession) -> None:
    await app.act([HOME])
    submit = ref(await app.snapshot(), "button Submit")
    assert (await app.act([Step("click", submit, save_as="confirm")])).ok
    control = app.page.frame_locator("#form").locator("#save")
    await control.evaluate("el => el.after(el.cloneNode(true))")
    result = await app.act([Step("click", "confirm")])
    assert not result.ok and "Ambiguous" in str(result.error)
    await control.first.evaluate(
        "el => {el.nextElementSibling.remove(); el.removeAttribute('data-testid');el.innerText = ''}"
    )
    result = await app.act([Step("click", "confirm")])
    assert result.ok and result.healed_locators == ("confirm",)
    row = app.conn.execute("SELECT * FROM locator_cache WHERE intent='confirm'").fetchone()
    assert row["a11y_regressed"] == 1 and row["stable_selector"] == "#save"


async def test_passive_errors(app: BrowserSession, monkeypatch: pytest.MonkeyPatch) -> None:
    forbidden = AsyncMock(side_effect=AssertionError("Requests must stay untouched"))
    for cls in (Page, BrowserContext):
        monkeypatch.setattr(cls, "route", forbidden)
        monkeypatch.setattr(cls, "set_extra_http_headers", forbidden)
    before = time.monotonic()
    result = await app.act([HOME, Step("click", "role:button:Check")])
    assert result.evidence == dict(
        console=1, page=1, http=2, graphql_checked=1, graphql_errors=1, graphql_incomplete=0
    )
    errors = "\n".join(result.errors_observed)
    assert result.ok and time.monotonic() - before < 2
    for text in ("HTTP 500", "HTTP 400", "GraphQL", "console.error issue", "pageerror uncaught"):
        assert text in errors
    for text in ("private", "hidden-console", "ignored", "boom"):
        assert text not in errors
    assert all(item.startswith("<untrusted_evidence>") for item in result.errors_observed)
    assert not (await app.act([Step("wait", "text:Sample")])).errors_observed
    forbidden.assert_not_called()


async def test_blocked_before_navigation(app: BrowserSession, monkeypatch: pytest.MonkeyPatch) -> None:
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
    for steps, run_id in (([], "demo"), ([HOME] * 21, "demo"), ([HOME], "../outside")):
        with pytest.raises(ValueError):
            await app.act(steps, run_id)


async def test_snapshots_actions_and_storage(app: BrowserSession) -> None:
    result = await app.act(
        [
            HOME,
            Step("fill", "css:#note", "example"),
            Step("select", "css:#region", "B"),
            Step("press", "css:#region", "Tab"),
            Step("wait", "text:Sample"),
        ],
        screenshot=True,
        save_macro="form",
    )
    assert result.ok and result.steps_completed == 5 and result.screenshot_path
    assert nav.get_macro(app.conn, "form")
    snapshot = await app.snapshot()
    assert "hidden" not in snapshot and "example" not in snapshot
    assert snapshot.count("</untrusted_evidence>") == 1
    inside = await app.snapshot(ref(snapshot, "button Open"))
    assert "Open" in inside and "Submit" not in inside
    result = await app.act([Step("fill", "css:[type=password]", "sample")], save_macro="avoid")
    assert not result.ok and not nav.get_macro(app.conn, "avoid")
    with pytest.raises(ValueError):
        await app.act([Step("goto", "/items/1?private")], save_macro="avoid")
    with pytest.raises(ValueError):
        await app.act([Step("eval", value="1")], save_macro="avoid")
    assert not (await app.act([Step("wait", "testid:v1", scope="f1")])).ok
    frame = ref(await app.snapshot(), "button Submit").split("e")[0]
    assert (await app.act([Step("wait", "testid:v1", scope=frame)])).ok
    result = await app.act([Step("eval", value="({password:'hidden', choice:region.value})")])
    assert "hidden" not in result.eval_results[0] and '"B"' in result.eval_results[0]
    await app.act([Step("goto", "/long")])
    with pytest.raises(ValueError):
        await app.snapshot(ref(snapshot, "button Open"))
    output = await app.snapshot()
    assert len(output.splitlines()[1:-1]) == 55 and "pass scope=" in output
    assert len((await app.snapshot(max_lines=3)).splitlines()[1:-1]) == 3


async def test_expiration_and_reset(app: BrowserSession) -> None:
    result = await app.act([HOME, Step("eval", value="fetch('/401').then(r => r.status)"), HOME])
    assert result.auth_expired and result.error == LOGIN and result.steps_completed == 1
    with pytest.raises(ValueError, match="auth login"):
        await app.snapshot()
    await app.reset(False)
    result = await app.act([Step("goto", "/redirect")])
    assert result.auth_expired and not result.screenshot_path
    with auth.profile(app.cfg, True):
        pass
    await app.reset()
    await app.act([HOME])
    await app.page.evaluate("localStorage.sample='yes'")
    with pytest.raises(ValueError, match="BUSY"), auth.profile(app.cfg):
        pytest.fail("profile not locked")
    assert not (await app.act([Step("click", "missing_intent")])).ok
    with pytest.raises(ValueError, match="BUSY"), auth.profile(app.cfg):
        pytest.fail("step error released lock")
    await app.reset()
    await app.act([HOME])
    assert await app.page.evaluate("localStorage.sample") == "yes"
    await app.reset(False)
    with auth.profile(app.cfg) as path:
        assert await auth._online(app.cfg, path, False) == "VALID"
    await app.act([HOME])
    assert await app.page.evaluate("localStorage.sample") is None
    await app.page.evaluate("localStorage.sample='temporary'")
    await app.reset()
    await app.act([HOME])
    assert await app.page.evaluate("localStorage.sample") == "yes"
    assert (await app.act([Step("goto", "/redirect")])).auth_expired
    with auth.profile(app.cfg):
        pass


async def test_live_session(app: BrowserSession, monkeypatch: pytest.MonkeyPatch) -> None:
    from typing import Any

    from playwright.async_api import BrowserType

    old = Path(".dokimos/auth/state.enc")
    old.parent.mkdir(exist_ok=True)
    key = auth.private_dir() / "master.key"
    old.write_bytes(b"old state")
    key.write_bytes(b"old key")
    launches = []
    exports = AsyncMock(side_effect=AssertionError("no state export"))
    monkeypatch.setattr(BrowserContext, "storage_state", exports)
    launch = BrowserType.launch_persistent_context
    contexts: list[BrowserContext] = []
    opened: list[Page] = []

    async def simulate(pw: BrowserType, *args: Any, **kwargs: Any) -> BrowserContext:
        launches.append(kwargs["headless"])
        if contexts:
            assert not contexts[-1].pages
        kwargs["headless"] = True
        ctx = await launch(pw, *args, **kwargs)
        assert len(ctx.pages) == 1
        ctx.on("page", opened.append)
        contexts.append(ctx)
        return ctx

    monkeypatch.setattr(BrowserType, "launch_persistent_context", simulate)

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
            assert await auth._online(app.cfg, path, True) == "VALID"
        assert launches == [False, True] and len(opened) == 1 and opened[0].is_closed()
        exports.assert_not_called()
        assert old.read_bytes() == b"old state" and key.read_bytes() == b"old key"
        for suffix in ("/session", "/redirect", "/login"):
            cfg = WorkspaceConfig(
                App(app.cfg.app.base_url + suffix, auth_hosts=("localhost",)), app.cfg.browser
            )
            assert await auth._online(cfg, path, False) == "EXPIRED"
        with pytest.raises(ValueError, match="verify"):
            await auth._online(
                WorkspaceConfig(App(app.cfg.app.base_url + "/500"), app.cfg.browser), path, False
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


async def test_observation_batches() -> None:
    from unittest.mock import MagicMock

    from dokimos.browser.monitors import Monitor
    from dokimos.core.models import StepResult

    assert StepResult(False, 0, "").evidence is None
    base = "https://app.example.test"
    monitor = Monitor(MagicMock(), App(base, ignore_noise=("/graphql/noise",), graphql_paths=("/query",)))

    def response(path: str, body: object = None, kind: str = "xhr", method: str = "POST") -> MagicMock:
        url = base + path if path.startswith("/") else path
        req = MagicMock(url=url, resource_type=kind, method=method)
        monitor._start(req)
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
        await monitor._response(ignored)
        ignored.json.assert_not_called()
    for _ in range(35):
        monitor._console(MagicMock(type="error", text="token=hidden"))
    mixed = [{"data": {}}, {"errors": ["private", "private"]}, {"errors": ["private"]}]
    for payload in (mixed, {"data": None}, [], {}, 1, {"errors": 1}):
        item = response("/query", payload)
        await monitor._response(item)
        monitor._end(item.request)
    bad = response("/GraphQL")
    bad.json.side_effect = ValueError("private")
    await monitor._response(bad)
    wrong = response("/GraphQL")
    wrong.headers = {}
    await monitor._response(wrong)
    monitor._end(response("/graphql").request)
    delayed = response("/graphql")
    started = asyncio.Event()
    finish = asyncio.Event()

    async def read() -> object:
        started.set()
        await finish.wait()
        return mixed

    delayed.json.side_effect = read
    task = asyncio.create_task(monitor._response(delayed))
    await started.wait()
    details, counts = monitor.drain()
    assert len(details) == 30 and "private" not in str(details) and "hidden" not in str(details)
    assert counts == dict(
        console=35, page=0, http=0, graphql_checked=2, graphql_errors=3, graphql_incomplete=8
    )
    finish.set()
    await task
    assert not any(monitor.drain()[1].values()) and counts["graphql_errors"] == 3


async def test_grid_continuation(app: BrowserSession) -> None:
    await app.act([Step("goto", "/long")])
    first = await app.snapshot(max_lines=1)
    cursor = first.split("next=")[1].split()[0]
    assert len(first.splitlines()) == 3
    with pytest.raises(ValueError):
        await app.snapshot("bad", cursor=cursor)
    with pytest.raises(ValueError):
        await app.snapshot(cursor=cursor + "0")
    items: list[int] = []
    part = first
    while True:
        body = "\n".join(part.splitlines()[1:-1])
        assert len(body) <= 6000 and len(body.splitlines()) <= 200 and "hidden" not in body
        items.extend(map(int, re.findall(r"Choice (\d+)", body)))
        if "next=" not in body:
            break
        part = await app.snapshot(max_lines=200, cursor=body.split("next=")[-1].split()[0])
    assert items == list(range(270))
    assert (await app.act([Step("click", ref(part, "button Finish"))])).ok
    assert await app.page.title() == "Done"
    current = await app.snapshot()
    cursor = current.split("next=")[1].split()[0]
    await app.act([Step("wait", ref(current, "button Choice 0"))])
    with pytest.raises(ValueError):
        await app.snapshot(cursor=cursor)
    await app.snapshot()
    with pytest.raises(ValueError):
        await app.snapshot(cursor=cursor)


async def test_stale_wait_and_mount(app: BrowserSession) -> None:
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
    assert result.steps_completed == 1 and "Stale" in str(result.error)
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
    await app.page.frame_locator("#form").locator("body").evaluate("()=>location.reload()")
    await app.page.frame_locator("#form").locator("body").wait_for()
    assert "Stale" in str((await app.act([Step("wait", current)])).error)
    for target, reason in [
        ("does_not_exist", "Unknown intent"),
        ("css:[", "Invalid selector"),
        ("e1", "Stale"),
    ]:
        assert reason in str((await app.act([Step("wait", target)])).error)
    await app.reset(False)
    await app.act([HOME])
    fresh = ref(await app.snapshot(), "button Open")
    assert fresh.split(":")[0] != old.split(":")[0]
    assert "Stale" in str((await app.act([Step("click", old)])).error)
    app.page.set_default_timeout(50)
    assert "timed out" in str((await app.act([Step("wait", "text:Missing")])).error)


async def test_counted_button(app: BrowserSession, monkeypatch: pytest.MonkeyPatch) -> None:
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
    denied = await app.act([click], save_macro="denied")
    assert not denied.ok and not nav.get_macro(app.conn, "denied")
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
    assert not (await app.act([Step("wait", "new")])).ok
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


async def test_counted_first_use_and_seeds(app: BrowserSession) -> None:
    from dokimos.core.models import Locator as Saved

    await app.act([Step("goto", "/counts")])
    page = nav.ensure_page(app.conn, "/counts")
    button = ref(await app.snapshot(), "button 1 New")
    assert not (await app.act([Step("click", button)], save_macro="cold")).ok
    assert not nav.get_macro(app.conn, "cold")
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


async def test_active_workspace(app: BrowserSession) -> None:
    with auth.profile(app.cfg, True):
        pass
    await app.reset()
    page = Step("goto", "/spaces")
    choose = Step("click", "role:button:Green")
    assert (await app.act([page, choose])).ok
    status = app.page.get_by_role("status")
    assert await status.inner_text() == "Green"
    await app.reset()
    assert (await app.act([page])).ok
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


async def test_approval_in_nested_frame(app: BrowserSession) -> None:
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


async def test_release_after_window_closed(app: BrowserSession) -> None:
    with auth.profile(app.cfg, True):
        pass
    await app.reset()
    await app.page.close()
    with pytest.raises(ValueError, match="reset"):
        await app.snapshot()
    with auth.profile(app.cfg):
        pass


async def test_closed_temporary_tab_stays_isolated(app: BrowserSession) -> None:
    with auth.profile(app.cfg, True):
        await app.page.close()
        with pytest.raises(ValueError, match="reset"):
            await app.snapshot()
        assert (await app.act([HOME])).ok
