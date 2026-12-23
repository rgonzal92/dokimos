"""Source Map controls and browser-owned navigation survive independent refreshes."""

import sqlite3
from contextlib import closing
from pathlib import Path

import msgspec
import pytest

from dokimos.codemap.sync import sync_repos
from dokimos.core.models import Locator
from dokimos.store import db
from dokimos.store import navigation as nav
from sample_code import explain, workspace


@pytest.mark.parametrize(
    "target",
    [
        "page_nodes",
        "route_samples",
        "locator_cache",
        "meta WHEN NEW.key GLOB 'spec_tests:*'",
        "meta WHEN NEW.key GLOB 'source:locator:*:comment'",
    ],
)
def test_interrupted_refresh_restores_routes_controls_and_sources(tmp_path: Path, target: str) -> None:
    cfg = workspace(tmp_path)
    spec = tmp_path / "specs/main.spec.ts"
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        page = nav.ensure_page(conn, "/orders")
        controls = nav.list_locators(conn, page)
        sources = nav.control_sources(conn, page)
        samples, tests = nav.list_route_samples(conn, "/orders"), nav.existing_tests(conn, page)
        assert "note" in sources[0] and samples and tests[0]
        spec.write_text(spec.read_text().replace("note", "comment"))
        conn.execute(f"""CREATE TEMP TRIGGER interrupt_refresh BEFORE INSERT ON {target}
                         BEGIN SELECT RAISE(ABORT, 'interrupted refresh'); END""")
        with pytest.raises(sqlite3.IntegrityError, match="interrupted refresh"):
            sync_repos(conn, cfg.repos, full=True)
        assert "StatusBadge" in explain(conn, cfg, "/orders")
        assert nav.list_locators(conn, page) == controls
        assert nav.control_sources(conn, page) == sources
        assert nav.list_route_samples(conn, "/orders") == samples
        assert nav.existing_tests(conn, page) == tests


def test_browser_save_of_identical_identity_survives_source_removal(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        page = nav.ensure_page(conn, "/orders")
        item = nav.get_locator(conn, page, "note")
        assert item and item.test_id == "note"
        nav.upsert_locator(conn, item)
        (tmp_path / "specs/main.spec.ts").write_text("")
        sync_repos(conn, cfg.repos)
        assert nav.list_locators(conn, page) == [item]


def test_first_sync_keeps_only_browser_saved_legacy_spec_locators(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    with closing(db.connect(tmp_path / "state.db")) as conn:
        page = nav.ensure_page(conn, "/other")
        saved = Locator(page, "search", test_id="search")
        untouched = Locator(page, "clear", test_id="clear")
        renamed = Locator(page, "send", aria_name="Send")
        nav.upsert_locator(conn, saved)
        nav.upsert_locator(conn, untouched)
        nav.upsert_locator(conn, renamed)
        legacy = [saved, untouched, Locator(page, "send")]
        db.put(conn, "spec_seeds", msgspec.json.encode(legacy).decode())

        nav.upsert_locator(conn, saved)
        sync_repos(conn, cfg.repos)
        assert nav.list_locators(conn, page) == [saved, renamed]


def test_static_controls_follow_render_links_and_refresh_without_relinking(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    (tmp_path / "specs/main.spec.ts").write_text("")
    routes = tmp_path / "web/routes.tsx"
    routes.write_text(routes.read_text().replace("<div/>", "<StatusBadge/>"))  # Name match without an import.
    controls = tmp_path / "web/Badge.tsx"
    controls.write_text("""
    export function StatusBadge() {
        return <main aria-label="Orders">
          <form onSubmit={send}>
            <label htmlFor="memo">Order note</label><input id="memo" readOnly={locked} />
            <label><input type="checkbox" hidden={busy}/>Paid</label>
            <label><select><option>USA</option></select>Ship to</label>
            <label>Comments<textarea/></label>
            <button data-testid="add-item" onClick={()=> addItem()} disabled={pending}>Add item</button>
            <button>Submit{" order"}</button>
            <input type="submit" id="save"/>
            <button type="reset">Reset</button>
            <button type="button">Preview</button>
            <div role="switch" aria-label="Checked" onClick={refreshToken} />
          </form>
        </main>
    }
    """)
    with closing(db.connect(tmp_path / "state.db")) as conn:
        for action in ("add-item", "add-row"):
            controls.write_text(controls.read_text().replace("add-item", action))
            statements: list[str] = []
            conn.set_trace_callback(statements.append)
            result = sync_repos(conn, cfg.repos)
            conn.set_trace_callback(None)
            assert result.seeded_controls == 22
            reads = [s for s in statements if s.lstrip().startswith("SELECT") and "locator_cache" in s]
            assert len(reads) < result.seeded_controls
            for route in ("/orders", "/invoices"):
                page = nav.ensure_page(conn, route)
                items = {item.intent: item for item in nav.list_locators(conn, page)}
                assert len(items) == 11
                assert items[action.replace("-", "_")].aria_role == "button"
                assert items["main_orders"].aria_name == "Orders"
                assert (items["memo"].aria_role, items["memo"].aria_name) == ("textbox", "Order note")
                assert items["checkbox_paid"].aria_name == "Paid"
                assert items["combobox_ship_to"].aria_name == "Ship to"
                assert items["textbox_comments"].aria_name == "Comments"
                assert items["switch_checked"].aria_role == "switch"
                seeds, handlers = nav.control_sources(conn, page)
                assert seeds == items.keys()
                assert handlers == {
                    action.replace("-", "_"): "StatusBadge.onClick → addItem",
                    "button_submit_order": "StatusBadge.onSubmit → send",
                    "save": "StatusBadge.onSubmit → send",
                }
            assert not nav.list_locators(conn, nav.ensure_page(conn, "/other"))


@pytest.mark.parametrize("attribute", ["id", "data-testid", "role"])
def test_dynamic_attribute_alone_leaves_a_control_gap(tmp_path: Path, attribute: str) -> None:
    cfg = workspace(tmp_path)
    (tmp_path / "specs/main.spec.ts").write_text("")
    (tmp_path / "web/Orders.tsx").write_text(f"export const Orders = () => <div {attribute}={{value}} />")
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        assert not nav.list_locators(conn, nav.ensure_page(conn, "/orders"))
        assert "dynamic control" in explain(conn, cfg, "/orders")


def test_dynamic_and_ambiguous_controls_stay_gaps(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    (tmp_path / "specs/main.spec.ts").write_text("")
    (tmp_path / "web/Orders.tsx").write_text("""
        export const Orders = () => <>
          <button id="pending" disabled={locked}>{label + ' ' + count}</button>
          <button data-testid="switch" aria-label={prefix + count}>Change</button>
          <button data-testid="owner" aria-label="password=privatevalue" disabled/>
          <button aria-label="authorization: privatevalue" />
          <div role="button" data-testid="tokenPrivate">Change</div>
          <button id="counter">3 New</button>
          <button>Save</button>
          <button>Save</button>
          <button id="name" {...props}>Change</button>
          <button aria-labelledby="changing" id="bad">Stale</button>
          <label htmlFor="amount">{value}</label><input id="amount"/>
          <button>Apply</button>
          <label htmlFor="date">Due</label><label htmlFor="date">Start</label><input id="date"/>
        </>
    """)
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        page = nav.ensure_page(conn, "/orders")
        assert [item.intent for item in nav.list_locators(conn, page)] == ["button_apply"]
        report = explain(conn, cfg, "/orders")
        assert "dynamic control" in report and "ambiguous control" in report
        assert "locked" in report
        assert "privatevalue" not in "\n".join(conn.iterdump())


def test_frame_requires_one_static_owner_and_preserves_browser_learning(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    (tmp_path / "specs/main.spec.ts").write_text("")
    control = tmp_path / "web/Badge.tsx"
    with closing(db.connect(tmp_path / "state.db")) as conn:
        page = nav.ensure_page(conn, "/orders")
        learned = nav.ensure_page(conn, "/invoices")
        conn.execute("UPDATE pages SET frame_chain='#learned' WHERE page_id=?", (learned,))
        for attr, chain in (
            ('id="Payment" title="Panel"', "#Payment"),
            ('data-testid="card"', 'iframe[data-testid="card"]'),
            ('name="bank"', 'iframe[name="bank"]'),
            ('title="Card entry"', 'iframe[title="Card entry"]'),
            ('title="Payment"/><iframe name={dynamic}', ""),
            ('name="token=privatevalue"', ""),
            ('id="tokenPrivate" title="Panel"', 'iframe[title="Panel"]'),
            ('name="entry"', 'iframe[name="entry"]'),
            ('id="one"/><iframe name="two"', ""),
        ):
            control.write_text(f"export const StatusBadge = () => <><iframe {attr}/></>")
            sync_repos(conn, cfg.repos)
            frames = dict(conn.execute("SELECT page_id,frame_chain FROM pages"))
            assert frames[page] == chain and frames[learned] == "#learned"
            assert not nav.list_locators(conn, page)
        control.write_text('export const StatusBadge = () => <iframe id="one"/>')
        sync_repos(conn, cfg.repos, full=True)
        control.write_text("export const StatusBadge = () => <main/>")
        sync_repos(conn, cfg.repos, full=True)
        frames = dict(conn.execute("SELECT page_id,frame_chain FROM pages"))
        assert frames[page] == "" and frames[learned] == "#learned"
        assert "privatevalue" not in "\n".join(conn.iterdump())


def test_playwright_extra_selectors_stop_at_unknown_navigation(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    (tmp_path / "specs/main.spec.ts").write_text("""
      test.beforeEach(async ({page}) => { await page.goto('/orders') })
      test("items", async ({page}) => {
        const due = page.frameLocator('#form').getByLabel('Due date')
        await expect(due).toHaveValue('2026')
        await expect(page.getByText("Create order", {exact:true})).toBeVisible()
        await page.locator('#charge').click()
        await page.getByText('secret=privatevalue').click()
        await page.getByTestId('1234567').click()
        await page.getByLabel(prefix + " card").click()
        await page.locator('#two .children').click()
        await page.getByText("Not exact", {exact:false}).click()
        await navigateSomewhere()
        await page.getByLabel("stale").click()
      })
      test('next', async ({page})=>{
        await page.getByLabel("Amount").fill('x')
        await application.flow.goNext()
        await page.getByLabel("stale").click()
      })
    """)
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        page = nav.ensure_page(conn, "/orders")
        assert {(c.intent, c.stable_selector, c.frame_chain) for c in nav.list_locators(conn, page)} == {
            ("charge", "#charge", ""),
            ("label_due_date", "label:Due date", "#form"),
            ("label_amount", "label:Amount", ""),
            ("text_create_order", "text:Create order", ""),
        }
        assert "privatevalue" not in "\n".join(conn.iterdump())


def test_browser_use_adopts_source_frame_and_reports_verified_controls(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    file = tmp_path / "web/Orders.tsx"
    file.write_text('export const Orders = () => <iframe id="form" />')
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        page = nav.ensure_page(conn, "/orders")
        assert nav.record_hit(conn, page, "button_save")
        note = nav.get_locator(conn, page, "note")
        assert note and note.intent == "note"
        nav.record_heal(conn, note)
        seeds, _ = nav.control_sources(conn, page)
        assert seeds == {"add_line"}
        file.write_text('export const Orders = () => <iframe id="changed" />')
        (tmp_path / "specs/main.spec.ts").write_text("")
        sync_repos(conn, cfg.repos, full=True)
        assert {item.intent for item in nav.list_locators(conn, page)} == {"button_save", "note"}
        assert dict(conn.execute("SELECT page_id,frame_chain FROM pages"))[page] == "#form"


def test_spec_and_jsx_must_agree_beyond_the_normalized_intent(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    (tmp_path / "web/Orders.tsx").write_text("""
        export const Orders = () => <>
          <a id="Details" href="/details">Details</a><a>Unavailable</a>
          <select multiple aria-label="Regions" />
          <button>Confirm</button><button>Save draft</button>
          <button id="pay-now">Pay now</button>
        </>
    """)
    (tmp_path / "specs/main.spec.ts").write_text("""
        test('orders', async ({page}) => {
            await page.goto('/orders')
            await page.locator('#Details').click()
            await page.getByRole('button', {name: 'Confirm'}).click()
            await page.getByRole('button', {name: 'Save-draft'}).click()
            await page.locator('#pay_now').click()
        })
    """)
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        page = nav.ensure_page(conn, "/orders")
        assert set(nav.list_locators(conn, page)) == {
            Locator(page, "details", aria_role="link", aria_name="Details", stable_selector="#Details"),
            Locator(page, "listbox_regions", aria_role="listbox", aria_name="Regions"),
            Locator(page, "button_confirm", aria_role="button", aria_name="Confirm"),
        }


def test_repeated_component_and_conflicting_spec_do_not_pick_a_winner(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    (tmp_path / "web/Badge.tsx").write_text("""
        export const StatusBadge = () => <button data-testid="preview" onClick={show}>Review</button>
    """)
    page = tmp_path / "web/Orders.tsx"
    page.write_text(page.read_text().replace("<Badge/>", "<><Badge/><Badge/></>"))
    (tmp_path / "specs/main.spec.ts").write_text("""
    test("preview order", async ({page})=>{
        await page.goto('/invoices')
        await page.getByTestId('preview').click()
        await page.goto('/orders')
        await page.getByTestId('preview').click()
    })
    """)
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        orders = nav.ensure_page(conn, "/orders")
        invoices = nav.ensure_page(conn, "/invoices")
        assert not nav.list_locators(conn, orders)
        preview = nav.get_locator(conn, invoices, "preview")
        assert preview and preview.aria_name == "Review" and preview.test_id == "preview"
        assert nav.control_sources(conn, invoices)[1] == {"preview": "StatusBadge.onClick → show"}

        nav.upsert_locator(conn, preview)
        sync_repos(conn, cfg.repos, full=True)
        assert nav.control_sources(conn, invoices) == (set(), {"preview": "StatusBadge.onClick → show"})
        nav.upsert_locator(conn, Locator(invoices, "preview", test_id="another"))
        assert not nav.control_sources(conn, invoices)[1]
        sync_repos(conn, cfg.repos, full=True)
        assert not nav.control_sources(conn, invoices)[1]


def test_unknown_page_object_navigation_drops_setup_and_bound_locators(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    (tmp_path / "specs/main.spec.ts").write_text("""
        beforeEach(async ({page}) => { await page.goto('/orders') })
        test("dynamic", async ({page})=>{
            const stale = page.getByLabel("Memo")
            await app.goto(dynamic)
            await expect(stale).toBeVisible()
            await page.getByText("Wrong").click()
        })
        test("literal", async ({page, app})=>{
            const stale = page.getByLabel("Memo")
            await app.goto('/invoices')
            await expect(stale).toBeVisible()
            await page.getByTestId("pay").click()
        })
        test("conditional literal", async ({page})=>{
            if (flag) await page.goto('/invoices')
            await page.getByTestId("pay").click()
        })
        test("back", async ({page})=>{
            await app.goBack()
            await page.getByLabel("Wrong").click()
        })
        test("conditional", async ({page})=>{
            if (ready) { await app.changeView() }
            await page.getByLabel("Wrong").click()
        })
    """)
    with closing(db.connect(tmp_path / "state.db")) as conn:
        assert sync_repos(conn, cfg.repos).locators == 0


def test_source_intent_cannot_look_like_a_ref(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    (tmp_path / "specs/main.spec.ts").write_text("""
        test('update', async ({page}) => {
            await page.goto('/orders')
            await page.getByTestId('e24').click()
        })
    """)
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        item = nav.get_locator(conn, nav.ensure_page(conn, "/orders"), "control_e24")
        assert item and item.test_id == "e24"
