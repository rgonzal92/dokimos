import asyncio
import re
import sqlite3
import time
from contextlib import closing
from itertools import count
from pathlib import Path
from unittest.mock import AsyncMock

import msgspec
import pytest
from playwright.async_api import (
    Locator,
    Page,
)

from browser_harness import HOME, Harness, frame_scopes, home_snapshot, limited, long_refs, ref
from browser_harness import app as app
from browser_harness import browser as browser
from browser_harness import empty_database as empty_database
from diagnostics import record
from dokimos.browser.session import LivePage, PageOptions
from dokimos.core.config import CountedControl, WorkspaceConfig
from dokimos.core.models import Act, Snapshot
from dokimos.core.models import Locator as SavedLocator
from dokimos.core.models import MacroStep as Step
from dokimos.store import db
from dokimos.store import navigation as nav
from synthetic_app import snapshot_id_of

pytestmark = pytest.mark.asyncio(loop_scope="module")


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


async def test_source_heading_in_learned_frame(app: Harness, capsys: pytest.CaptureFixture[str]) -> None:
    from dokimos.core.report import load_batch
    from report_helpers import issue, start
    from report_helpers import record as report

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
        observation = load_batch(token).observations(case)[-1]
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


async def test_a_timed_out_wait_is_explained_in_the_stored_frame_of_its_page(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    page = nav.ensure_page(app.conn, "/items/:id")
    nav.learn_frame(app.conn, page, "#app")
    await app.page.set_content(
        """<iframe id="app" srcdoc="<div aria-hidden=true><h2>Pump status</h2></div>"></iframe>"""
    )
    await app.page.frame_locator("#app").locator("h2").wait_for()
    async with limited(app, wait_timeout_seconds=0.5) as live:
        outcome = await live.execute(Act([Step("wait", "role:heading:Pump status")]))
    assert outcome.result and "hidden from role selectors" in str(outcome.result.error)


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


@pytest.mark.parametrize(
    ("control", "label", "error"),
    [
        ("<select multiple><option id=t selected>Blue</option></select>", "option Blue", "unavailable"),
        ("<div role=tree><div role=treeitem id=t>Blue</div></div>", "treeitem Blue", "unavailable"),
        (
            "<div role=tree><div role=treeitem id=t aria-checked=mixed>Blue</div></div>",
            "treeitem Blue",
            "failed",
        ),
    ],
)
async def test_ui_check_requires_binary_checked_state(
    app: Harness, control: str, label: str, error: str
) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(control + '<button onclick="window.saved=true">Save</button>')
    for target in ("css:#t", ref(await app.snapshot(), label)):
        for state in ("unchecked", "checked"):
            result = await app.act([Step("check", target, state), Step("click", "role:button:Save")])
            assert not result.ok and not result.steps_completed
            assert result.error and error in result.error
            assert not await app.page.evaluate("window.saved")


async def test_ui_check_distinguishes_checked_from_selected(app: Harness) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <div role=tree><div role=treeitem aria-selected=true aria-checked=false>Blue</div></div>
        <div role=listbox><div role=option aria-selected=false aria-checked=true>Red</div></div>
        <button onclick="window.saved=true">Save</button>
    """)
    steps = [
        Step("check", ref(await app.snapshot(), "treeitem Blue"), "unchecked"),
        Step("check", "role:option:Red", "checked"),
        Step("click", "role:button:Save"),
    ]
    assert (await app.act(steps)).ok
    assert await app.page.evaluate("window.saved")


@pytest.mark.parametrize(
    ("html", "target"),
    [
        (
            """<button id=other popovertarget=terms>Terms</button><div popover id=terms>Terms</div>
               <button id=info popovertarget=deal>Details</button><div popover id=deal>Offer</div>""",
            "role:button:Details",
        ),
        (
            """<details><summary id=info>Details</summary><div id=deal>Offer</div>
               <summary id=other>More</summary></details>""",
            "css:#info",
        ),
    ],
)
async def test_ui_check_expanded_tracks_the_native_disclosure(app: Harness, html: str, target: str) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content(html)
    check = Step("check", target, "expanded")
    toggle = Step("click", target)
    assert (await app.act([check])).check_failed is True
    assert (await app.act([toggle])).ok
    assert await app.page.locator("#deal").is_visible()
    assert (await app.act([check], screenshot=True)).ok
    if target.startswith("role:"):
        button = ref(await app.snapshot(), "button Details")
        assert (await app.act([Step("check", button, "expanded")], screenshot=True)).ok
    failed = await app.act([Step("check", "css:#other", "expanded"), toggle])
    assert failed.check_failed is True and failed.steps_completed == 0
    closed = await app.act([toggle, check])
    assert closed.check_failed is True and closed.steps_completed == 1
    assert not await app.page.locator("#deal").is_visible()


@pytest.mark.parametrize("cover", ["backdrop", "popover", "outline", "overlay", "shadow"])
async def test_expanded_popover_needs_an_uncovered_opener(app: Harness, cover: str) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <button id=info popovertarget=deal>Details</button><div popover id=deal>Offer</div>
    """)
    assert (await app.act([Step("click", "css:#info")])).ok
    if cover == "backdrop":
        await app.page.add_style_tag(content="::backdrop {background:red}")
    elif cover == "popover":
        await app.page.add_style_tag(content="#deal {margin:0;width:100%;height:100%}")
    elif cover == "outline":
        await app.page.add_style_tag(content="#deal {outline:2000px solid red}")
    else:
        await app.page.evaluate(
            """shadow => {
                const host = document.body.appendChild(document.createElement('div'));
                const root = shadow ? host.attachShadow({mode:'closed'}) : host;
                root.appendChild(document.createElement('div')).style.cssText =
                    'position:fixed;inset:0;background:red;pointer-events:none';
            }""",
            cover == "shadow",
        )
    result = await app.act([Step("check", "css:#info", "expanded")], screenshot=True)
    assert not result.ok and "obscured" in str(result.error)
    assert result.check_failed is msgspec.UNSET


@pytest.mark.parametrize("state", ["expanded", "pressed"])
async def test_aria_button_checks_match_snapshot(app: Harness, state: str) -> None:
    assert (await app.act([HOME])).ok
    await app.page.set_content("""
        <button id="menu" aria-expanded="True" aria-pressed="TRUE">Open menu</button>
        <button id="closed" aria-expanded="FALSE" aria-pressed="False">Closed menu</button>
    """)
    snapshot = await app.snapshot()
    assert "button Open menu [expanded=True] [pressed=True]" in snapshot
    assert (await app.act([Step("check", "css:#menu", state)])).ok
    closed = await app.act([Step("check", "css:#closed", state)])
    assert closed.check_failed is True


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


@pytest.mark.parametrize(
    ("html", "displayed", "different"),
    [
        ("<pre id=t>North  Gate</pre>", "North  Gate", "North Gate"),
        ("<div id=t style='white-space: pre-wrap'>North  Gate</div>", "North  Gate", "North Gate"),
        ("<div id=t>North  Gate</div>", "North Gate", "North  Gate"),
    ],
)
async def test_ui_check_matches_rendered_spaces(
    app: Harness, html: str, displayed: str, different: str
) -> None:
    await app.act([HOME])
    await app.page.set_content(html)
    passed = await app.act([Step("check", "css:#t", f"text={displayed}")], screenshot=True)
    failed = await app.act([Step("check", "css:#t", f"text={different}")], screenshot=True)
    assert passed.ok and failed.check_failed is True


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


STATUS_TABLES = """
    <table aria-label="History"><tr><td>Pending</td></tr></table>
    <table aria-label="Current"><tr aria-label="Open"><td>Open</td></tr></table>"""


@pytest.mark.parametrize("position", [1, 2])
async def test_ambiguous_table_check_stops_before_the_first_step(
    app: Harness, capsys: pytest.CaptureFixture[str], position: int
) -> None:
    from report_helpers import issue, record, start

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


async def test_fresh_scoped_wait_after_wrong_frame_timeout(
    app: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    from dokimos.surface.cli import main
    from report_helpers import issue, record, start

    run = "wrong-frame"
    assert record(start(page="/items/:id"), run) == 0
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
    from report_helpers import issue, record, start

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
    ("step", "control", "event"),
    [
        (Step("click", "role:tab:History"), '<button type="button" role="tab">History</button>', "click"),
        (
            Step("fill", "role:searchbox:Search", "North"),
            '<input type="search" aria-label="Search">',
            "input",
        ),
        (
            Step("select", "role:combobox:Region", "North"),
            '<search><select aria-label="Region"><option>A</option><option>North</option></select></search>',
            "change",
        ),
        (
            Step("press", "role:tab:History", "ArrowRight"),
            '<button type="button" role="tab">History</button>',
            "keydown",
        ),
        (
            Step("click", "role:button:Details"),
            '<button type="button" aria-haspopup="dialog">Details</button>',
            "click",
        ),
        (Step("click", "role:tab:History"), '<form><button role="tab">History</button></form>', ""),
        (Step("click", "role:tab:Wrong route"), '<button type="button" role="tab">Wrong route</button>', ""),
        (Step("click", "role:tab:Stale"), '<button type="button" role="tab">Stale</button>', ""),
        (Step("click", "role:tab:Extra"), '<button type="button" role="tab">Extra</button>', ""),
        (Step("click", "role:tab:Second"), '<button type="button" role="tab">Second</button>', ""),
        (Step("click", "role:tab:Unsafe"), '<button type="button" role="tab">Unsafe</button>', ""),
        (Step("click", "role:tab:Save"), '<button type="button" role="tab">Save</button>', ""),
        (Step("fill", "role:searchbox:Search", "North"), '<input aria-label="Search" role="searchbox">', ""),
        (
            Step("select", "role:combobox:Region", "North"),
            '<select aria-label="Region"><option>North</option></select>',
            "",
        ),
        (Step("press", "role:tab:History", "Enter"), '<button type="button" role="tab">History</button>', ""),
    ],
)
async def test_suggestion_only_reaches_the_reviewed_navigation_control(
    app: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: Step, control: str, event: str
) -> None:
    from dokimos.core.report import Batch, Case, Decision, Start, decode_record, record_event

    monkeypatch.chdir(tmp_path)
    Path(".dokimos").mkdir(mode=0o700)
    Path(".dokimos/config.toml").write_text(
        f'[app]\nbase_url="{app.cfg.app.base_url}"\n[[repos]]\nid="web"\nroot="{tmp_path}"\nrole="frontend"\n'
    )
    assert (await app.act([HOME])).ok
    await app.page.set_content(control)
    await app.page.evaluate("""() => {
        window.events = [];
        for (const e of ['click','input','change','keydown'])
            document.addEventListener(e, () => events.push(e));
    }""")
    handler = {
        "click": 'onClick={() => setTab("History")}',
        "fill": "onChange={e => setSearch(e.target.value)}",
        "select": "onChange={e => setRegion(e.target.value)}",
        "press": 'onKeyDown={() => setTab("Next")}',
    }[step.op]
    if step.target == "role:tab:Unsafe":
        handler = "onClick={() => postOrder()}"
    source = re.sub(r"<(button|input|select) ", rf"<\1 {handler} ", control, count=1)
    source = source.removeprefix("<search>").removesuffix("</search>")

    if step.target == "role:tab:Extra":
        source = source.replace("<button ", "<button onMouseDown = {postOrder} ")
    if step.target == "role:tab:Second":
        source = source.replace("Second", "First") + control
    Path("Panel.tsx").write_text(source)
    case = Case("C1", "CHECK BEHAVIOR", [], ["/items/1"], [])
    record_event("trial", Start("run", "", [], case.pages, [case], ["C1"]))
    record_event(
        "trial",
        Decision(
            "C1",
            1,
            "Reviewed local handler",
            rule="Suggestion",
            source="Panel",
            authorized=True,
            verified=True,
            expected="History appears",
            revision="r1",
            conditions="Viewer",
            checkpoint="Panel",
        ),
    )
    batch = decode_record(
        msgspec.json.encode(
            dict(
                kind="batch",
                case="C1",
                attempt=1,
                revision="r1",
                record="item",
                navigation=dict(
                    path="/items/2" if step.target == "role:tab:Wrong route" else "/items/1",
                    op=step.op,
                    target=step.target,
                    code=dict(file="web:Panel.tsx", line=1, text=source),
                ),
            )
        ).decode()
    )
    assert isinstance(batch, Batch)
    token = record_event("trial", batch).batch
    if step.target == "role:tab:Stale":
        Path("Panel.tsx").write_text("removed")
    result = await app.browser.execute(Act([step], token))
    assert bool(result.result and result.result.ok) == bool(event), result
    assert await app.page.evaluate("events") == (
        ["input", "change"] if event == "change" else [event] if event else []
    )
