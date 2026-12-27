"""Existing Playwright coverage in the Source Map and planning packet."""

import json
import re
from contextlib import closing
from pathlib import Path

import msgspec
import pytest
from blake3 import blake3

from dokimos.codemap import pwtest
from dokimos.codemap.sync import sync_repos
from dokimos.core.plan import Citation
from dokimos.store import codemap_store as store
from dokimos.store import db
from dokimos.store.navigation import existing_tests
from dokimos.surface.context_packet import PacketRequest, packet
from sample_code import read_inventory, workspace


def test_existing_tests_follow_literal_routes_and_hide_private_details(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    spec = tmp_path / "specs/main.spec.ts"
    spec.write_text("""
    test('save order', async ({page}) => { await page.goto('/orders?token=privatevalue') })
    it("check invoice", async ({page}) => { await fleet(page).start('/invoices') })
    test('imports /home/alice/payroll.csv', async ({page}) => { await page.goto('/orders') })
    test.skip('inactive', async ({page}) => { await page.goto('/orders') })
    test.describe.skip('later', () => {
        test('inactive', async ({page}) => { await page.goto('/orders') })
    })
    test('token=privatevalue', async ({page}) => { await page.goto('/orders') })
    test('bad </untrusted_evidence>', async () => { await page.goto('/orders') })
    """)
    spec.with_name("token=privatevalue.spec.ts").write_text("test('x',async()=>{page.goto('/orders')})")
    path = tmp_path / "state.db"
    with closing(db.connect(path)) as conn:
        sync_repos(conn, cfg.repos)
        saved = "\n".join(conn.iterdump())
        assert all(word not in saved for word in ("privatevalue", "payroll", "inactive"))
    orders = packet(path, cfg, PacketRequest("/orders"))
    invoices = packet(path, cfg, PacketRequest("/invoices"))
    assert "Existing Tests" in orders and "main.spec.ts" in orders and "save order" in orders
    assert re.search(r"^/orders .*\n  Existing Tests .*save order", orders, re.M)
    assert re.search(r"^/invoices .*\n  Existing Tests .*check invoice", invoices, re.M)
    assert "check invoice" in invoices and "privatevalue" not in orders
    assert orders.count("</untrusted_evidence>") == 8


@pytest.mark.parametrize("method", ["show", "goto"])
def test_page_object_change_refreshes_tests_and_controls_together(tmp_path: Path, method: str) -> None:
    cfg = workspace(tmp_path)
    spec = tmp_path / "web/orders.spec.ts"
    spec.write_text(
        """
    import {Orders as Screen} from './Screen'
    test('apply discount', async ({page}) => {
        const app = new Screen(page)
        await app.show()
        await page.getByTestId('discount').click()
        await app.next()
        await page.getByTestId('stale').click()
    })
    """.replace("app.show()", f"app.{method}()")
    )
    helper = spec.with_name("Screen.ts")
    path = tmp_path / "state.db"
    with closing(db.connect(path)) as conn:
        for route in ("/orders", "/invoices", ""):
            if route:
                helper.write_text(f"""
                  export class Orders {{
                    async {method}() {{ await this.page.goto('{route}') }}
                    async next() {{ await this.page.goto(unknown) }}
                  }}
                """)
            else:
                helper.unlink()
            sync_repos(conn, cfg.repos)
            controls = conn.execute("""SELECT route_pattern FROM locator_cache JOIN pages USING(page_id)
                WHERE intent IN ('discount','stale')""")
            assert [r[0] for r in controls] == ([route] if route else [])
            assert sync_repos(conn, cfg.repos).parsed == 0
            summary = packet(path, cfg, PacketRequest("/orders"))
            links = re.findall(r"^(/\w+) .*\n  Existing Tests .*apply discount", summary, re.M)
            assert links == ([route] if route else [])


def test_setup_is_scoped_and_only_current_controls_are_seeded(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    (tmp_path / "specs/main.spec.ts").write_text("""
    test.describe('orders', () => {
        test.beforeEach(async ({page}) => { await visit(page, '/orders') })
        test('open list', async ({page}) => {
            await expect(page.getByTestId('list')).toBeVisible()
            await fleet(page).start('/invoices')
            const item = page.getByTestId('item')
            await expect(item).toBeVisible()
            await app.gotoDetails()
            await page.getByTestId('stale').click()
        })
        it('open report', async ({page}) => {
            await page.getByTestId('report').click()
            await app.open('/other')
            await page.getByTestId('total').click()
            await navigate(dynamic)
            await page.getByTestId('stale').click()
        })
    })
    test('outside',async({page})=>{await page.getByTestId('outside').click()})
    """)
    with closing(db.connect(tmp_path / "state.db")) as conn:
        result = packet(conn, cfg, PacketRequest("/orders"))
        assert re.search(r"^/orders .*\n  Existing Tests .*open list.*open report", result, re.M)
        sql = "SELECT route_pattern,intent FROM locator_cache JOIN pages USING(page_id)"
        assert set(map(tuple, conn.execute(sql))) == {
            ("/orders", "list"),
            ("/orders", "report"),
            ("/invoices", "item"),
            ("/other", "total"),
        }


def test_spec_routes_prefer_literal_then_unique_parameter_pattern(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    (tmp_path / "web/steps.tsx").write_text("""
    const steps = useRoutes([
       {path:'/step/1',Component:One},{path:'/step/:name',Component:Step},
       {path:'/devices/:name/view',Component:Detail},{path:'/devices/new/:action',Component:New}
    ])
    """)
    (tmp_path / "specs/main.spec.ts").write_text("""
    test("step",async({page})=>{
        await page.goto('/step/1')
        await page.getByTestId('first').click()
        await page.goto('/devices/new/view')
        await page.getByTestId('unclear').click()
        await page.goto('/step/WL-1073')
        await page.getByTestId('later').click()
    })
    """)
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        sql = "SELECT route_pattern,intent FROM locator_cache JOIN pages USING(page_id)"
        assert set(map(tuple, conn.execute(sql))) == {("/step/1", "first"), ("/step/:id", "later")}


def test_test_repo_factory_methods_bind_from_earlier_files(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    helper = tmp_path / "specs/app.ts"
    (tmp_path / "specs/main.spec.ts").write_text("""
    import { app } from './app'
    test('show details', async ({page}) => {
        await app(page).show()
        await page.getByTestId('details').click()
    })
    """)
    with closing(db.connect(tmp_path / "state.db")) as conn:
        for route in ("/orders", "/other"):
            helper.write_text(f"""
              export function app(page) {{
                return {{ async show() {{ await page.goto('{route}') }} }}
              }}
            """)
            sync_repos(conn, cfg.repos)
            sql = "SELECT route_pattern FROM locator_cache JOIN pages USING(page_id) WHERE intent='details'"
            assert [r[0] for r in conn.execute(sql)] == [route]
            assert sync_repos(conn, cfg.repos).parsed == 0


def test_expression_callbacks_and_long_titles_stay_within_shared_budget(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    (tmp_path / "specs/main.spec.ts").write_text(
        "test('show orders', async ({page}) => page.goto('/orders'))\n"
        "it('show invoices', async ({page}) => navigate('/invoices'))\n"
        + "".join(
            f"test('z{'x' * 999}', async ({{page}}) => page.goto('{route}'))\n"
            for route in ("/orders", "/invoices")
        )
    )
    with closing(db.connect(tmp_path / "state.db")) as conn:
        result = packet(conn, cfg, PacketRequest("/orders"))
        summaries = re.findall(r"^  Existing Tests .*", result, re.M)
        assert len(summaries) == 2 and sum(map(len, summaries)) <= 450
        assert all("show " in line and " …" in line for line in summaries)
        assert len(result) <= 7500


def test_many_linked_specs_have_a_count_and_bounded_saved_preview(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    (tmp_path / "specs/main.spec.ts").write_text(
        "".join(f"test('order {i}', async ({{page}}) => page.goto('/orders'))\n" for i in range(300))
    )
    with closing(db.connect(tmp_path / "state.db")) as conn:
        result = packet(conn, cfg, PacketRequest("/orders"))
        assert "Existing Tests (300) main.spec.ts — order 0" in result
        assert (
            conn.execute("SELECT max(length(value)) FROM meta WHERE key GLOB 'spec_tests:*'").fetchone()[0]
            < 4100
        )


def test_late_parameterized_route_in_large_map(tmp_path: Path) -> None:
    from dokimos.store import navigation as nav

    cfg = workspace(tmp_path)
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        node = conn.execute("SELECT node_id FROM page_nodes LIMIT 1").fetchone()[0]
        for i in range(2001):
            page = nav.ensure_page(conn, f"/tabs/{i:04}/:id")
            conn.execute("INSERT INTO page_nodes VALUES (?,?)", (page, node))
        conn.execute("PRAGMA query_only = ON")
        assert nav.mapped_route(conn, "/tabs/2000/slug") == "/tabs/2000/:id"


def test_sync_counts_excluded_specs_and_indexes_safe_spaces(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    tests = tmp_path / "specs"
    (tests / "buy [id].spec.ts").write_text("test('buy now',async()=>page.goto('/orders'))")
    (tests / "token=privatevalue.spec.ts").write_text("test('leaked',async()=>page.goto('/orders'))")
    with closing(db.connect(tmp_path / "state.db")) as conn:
        result = packet(conn, cfg, PacketRequest("/orders"))
        assert "buy now" in result and "withheld_tests=1" in result
        assert "privatevalue" not in "\n".join(conn.iterdump()) and "leaked" not in result


def test_ticket_prefers_whole_cross_screen_title_with_legacy_counts(tmp_path: Path) -> None:
    from dokimos.jira.client import Ticket

    cfg = workspace(tmp_path)
    expected = "Threshold changes — 履歴 keeps the alarm history"
    (tmp_path / "specs/main.spec.ts").write_text(
        f"test('{expected}', async ({{page}}) => page.goto('/invoices'))\n"
        + f"test('{'界' * 300}', async ({{page}}) => page.goto('/invoices'))\n"
        + "test('password=privatefixture', async ({page}) => page.goto('/invoices'))\n"
    )
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        page_id = conn.execute("SELECT page_id FROM pages WHERE route_pattern='/orders'").fetchone()[0]
        with conn:
            db.put(conn, f"spec_tests:{page_id}", '[4,"clipped legacy preview"]')
        result = packet(
            tmp_path / "state.db",
            cfg,
            PacketRequest("PROJ-9"),
            run_git=lambda *_: "Badge.tsx\0",
            fetch_ticket=lambda *_: Ticket("Threshold changes", "", "", ""),
        )
    previews = re.findall(r"^  Existing Tests .*", result, re.M)
    assert sum(len(line.encode()) + 1 for line in previews) <= 450
    assert "Existing Tests (4) …" in result and "clipped legacy preview" not in result
    assert expected in result and "界" not in result and "privatefixture" not in result


def test_distinct_specs_get_room_before_repeating_titles(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    for file, letters in (("a", "abcd"), ("z", "e")):
        (tmp_path / f"specs/{file}.spec.ts").write_text(
            "".join(
                f"test('order {letter} {'x' * 125}', async ({{page}}) => page.goto('/orders'))\n"
                for letter in letters
            )
        )
    with closing(db.connect(tmp_path / "state.db")) as conn:
        result = packet(conn, cfg, PacketRequest("/orders"))
    assert "a.spec.ts — order a" in result and "z.spec.ts — order e" in result
    assert "order b" not in result and " …" in result


def test_saved_context_cites_current_test_declaration_across_roots(tmp_path: Path) -> None:
    from dokimos.surface.context_packet import saved_context

    cfg = workspace(tmp_path)
    spec = tmp_path / "specs/main.spec.ts"
    source = "test('show orders', async ({page}) => page.goto('/orders'))\n"
    spec.write_text("\n" + source)
    (tmp_path / "web/main.spec.ts").write_text(source)
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        result = saved_context(conn, cfg, "/orders")
        assert "specs:main.spec.ts:2" in result and "web:main.spec.ts:1" in result
        spec.write_text("\n\n" + source)
        sync_repos(conn, cfg.repos)
        result = saved_context(conn, cfg, "/orders")
        assert "specs:main.spec.ts:3" in result and "specs:main.spec.ts:2" not in result
        assert str(tmp_path) not in result


def test_legacy_locations_need_refresh_and_keep_count(tmp_path: Path) -> None:
    from dokimos.surface.context_packet import saved_context

    cfg = workspace(tmp_path)
    (tmp_path / "specs/main.spec.ts").write_text("test('list',async()=>page.goto('/orders'))")
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        page = conn.execute("SELECT page_id FROM pages WHERE route_pattern='/orders'").fetchone()[0]
        with conn:
            db.put(conn, f"spec_tests:{page}", '[1,[["main.spec.ts","list"]]]')
            db.put(conn, "test_extraction", '{"revision":10}')
        old = saved_context(conn, cfg, "/orders")
        assert "Existing Tests (1) main.spec.ts — list" in old and "specs:main.spec.ts:1" not in old
        sync_repos(conn, cfg.repos)
        assert "specs:main.spec.ts:1" in saved_context(conn, cfg, "/orders")


def test_focused_lookup_keeps_room_for_a_second_test_after_a_related_page(tmp_path: Path) -> None:
    from dokimos.surface.context_packet import saved_context

    cfg = workspace(tmp_path)
    (tmp_path / "specs/main.spec.ts").write_text(
        "test('orders',async()=>page.goto('/orders'))\ntest('repeat',async()=>page.goto('/orders'))"
    )
    (tmp_path / "specs/other.spec.ts").write_text(f"test('{'界' * 95}',async()=>page.goto('/invoices'))")
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        result = saved_context(conn, cfg, "/orders")
    assert "specs:main.spec.ts:2 @" in result and "specs:other.spec.ts:1 @" in result
    assert "[title omitted]" in result and "界" not in result


def test_focused_lookup_can_omit_long_titles_without_losing_locations(tmp_path: Path) -> None:
    from dokimos.surface.context_packet import saved_context

    cfg = workspace(tmp_path)
    for name in ["alpha", "beta", "gamma"]:
        (tmp_path / f"specs/{name}.spec.ts").write_text(f"test('{'界' * 125}',async()=>page.goto('/orders'))")
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        result = saved_context(conn, cfg, "/orders")
    assert result.count("[title omitted]") >= 3 and "界" not in result
    for name in ["alpha", "beta", "gamma"]:
        assert f"specs:{name}.spec.ts:1 @" in result


@pytest.mark.parametrize("origin", ["BASE", "env.app.base"])
def test_template_navigation(tmp_path: Path, origin: str) -> None:
    cfg = workspace(tmp_path)
    (tmp_path / "specs/main.spec.ts").write_text(
        """
    test('frost',async({page})=>{
       await page.goto(`${ORIGIN}/orders`)
       await page.getByRole("button",{name:"Seal"}).click()
       await page.goto(`${getBase()}/invoices`)
       await page.goto(`${ORIGIN}/${dynamic}`)
       await page.goto(`${ORIGIN}//other/invoices`)
       await page.getByTestId("stale").click()
    })""".replace("ORIGIN", origin)
    )
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        rows = conn.execute("SELECT route_pattern,aria_name FROM locator_cache JOIN pages USING(page_id)")
        assert [tuple(r) for r in rows] == [("/orders", "Seal")]
        assert "frost" in packet(conn, cfg, PacketRequest("/orders"))
        assert re.findall(
            r"^(/\w+) .*\n  Existing Tests .*frost", packet(conn, cfg, PacketRequest("/invoices")), re.M
        ) == ["/orders"]


@pytest.mark.parametrize("page", ["page", "root.page", "this.page", "helpers.frost.page"])
def test_ice_receivers(tmp_path: Path, page: str) -> None:
    cfg = workspace(tmp_path)
    (tmp_path / "specs/main.spec.ts").write_text(
        """
    test.describe('glaze',()=>{
        test.beforeAll(async({page,root})=>{await BOX.goto(`${FROST.origin}/orders`)})
        test('flurry',async({page,root})=>{
            await BOX
              .frameLocator('#ice')
              .getByTestId('shard').click()
        })
    })
    test('outside',async({page,root})=>{await BOX.getByTestId('cold').click()})
    """.replace("BOX", page)
    )
    with closing(db.connect(tmp_path / "state.db")) as conn:
        stats = sync_repos(conn, cfg.repos)
        rows = conn.execute(
            "SELECT route_pattern,intent,c.frame_chain FROM locator_cache c JOIN pages USING(page_id)"
        )
        assert [tuple(r) for r in rows] == [("/orders", "shard", "#ice")]
        assert stats.skipped_unbound == 1
        assert "flurry" in packet(conn, cfg, PacketRequest("/orders"))


@pytest.mark.parametrize(
    "modifier", ["test.fixme()", "test.fixme(true,'mist')", "test.skip()", "test.skip(wet)"]
)
def test_ice_skipped(tmp_path: Path, modifier: str) -> None:
    from dokimos.codemap.pwtest import assertions

    cfg = workspace(tmp_path)
    spec = tmp_path / "specs/main.spec.ts"
    spec.write_text(
        """
    test('frost',async({page})=>{
      await page.goto('/orders')
      MODIFIER
      await expect(page.getByTestId('flake')).toBeVisible()
    })
    test('glow',async({page})=>{
      test.skip(false)
      await page.goto('/orders')
      await expect(page.getByTestId('icicle')).toBeVisible()
    })
    """.replace("MODIFIER", modifier)
    )
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        rows = conn.execute("SELECT intent FROM locator_cache")
        assert [r[0] for r in rows] == ["icicle"]
        text = packet(conn, cfg, PacketRequest("/orders"))
        assert "glow" in text and "frost" not in text
    (match,) = assertions(spec.read_text())
    assert "icicle" in match[2]


@pytest.mark.parametrize("modifier", ["test.skip()", "test.fixme()"])
def test_dead_modifiers_do_not_disable_a_test_but_possible_ones_still_do(
    tmp_path: Path, modifier: str
) -> None:
    cfg = workspace(tmp_path)
    source = f"""test('active', async ({{page}}) => {{
  await page.goto('/orders')
  return expect(total).toBe(5)
  {modifier}
}})
test('conditional', async ({{page}}) => {{
  await page.goto('/orders')
  if (late) return
  {modifier}
}})
"""
    (tmp_path / "specs/main.spec.ts").write_text(source)
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        (page,) = read_inventory(conn, cfg, ["/orders"], pages=1).pages
        assert [(test.title, test.checks) for test in page.tests] == [("active", ("expect(total).toBe(5)",))]


def test_ice_step(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    (tmp_path / "specs/main.spec.ts").write_text("""
    test('drift',async({page})=>{
      await page.goto('/orders')
      await test.step('light',async()=>{await page.getByTestId('shine').click()})
      await page.waitForTimeout(1)
      await page.getByTestId('snow').click()
      await root.items.navigate()
      await page.getByTestId('stale').click()
    })
    """)
    with closing(db.connect(tmp_path / "state.db")) as conn:
        stats = sync_repos(conn, cfg.repos)
        assert {r[0] for r in conn.execute("SELECT intent FROM locator_cache")} == {"shine", "snow"}
        assert stats.skipped_unbound == 1


def test_ice_locator_diagnostics(tmp_path: Path) -> None:
    from dokimos.surface.map_report import sync_report

    cfg = workspace(tmp_path)
    spec = tmp_path / "specs/main.spec.ts"
    layer = spec.with_name("Floe.ts")
    layer.write_text("""
    class Base { constructor(readonly frame: Frame){} }
    class Floe extends Base {
        get slide(){return this.frame
            .getByTestId("drift")}
        async navigate(){await this.frame.getByRole("button",{name:"Lift"}).click()}
    }
    class Shelves { floe = new Floe(this.frame); }
    """)
    spec.write_text("""
    test("fog",async({page})=>{test.skip(frost); test.fixme(ice); await page.goto('/orders')})
    for(const stamp of flakes) {
        test(`glide ${stamp}`,async({page})=>{
            await page.goto('/orders')
            await shelves.floe.navigate()
            await shelves.floe.frame
               .getByTestId("plate").click()
        })
    }
    """)
    with closing(db.connect(tmp_path / "state.db")) as conn:
        for full in [True, False]:
            stats = sync_repos(conn, cfg.repos, full=full)
            out = sync_report(conn, cfg, stats)
            assert "conditionally skipped tests=1" in out
            assert "unbound locators in Floe=2" in out
            assert stats.skipped_unbound == 1 and stats.seeded_controls == 0
            assert "[dynamic title]" in packet(conn, cfg, PacketRequest("/orders"))
        layer.write_text("class Floe {}")
        spec.write_text("")
        out = sync_report(conn, cfg, sync_repos(conn, cfg.repos))
        assert "conditionally skipped" not in out and "Floe" not in out


def test_ice_steps_do_not_borrow_a_shadowed_page(tmp_path: Path) -> None:
    from dokimos.codemap.pwtest import assertions

    cfg = workspace(tmp_path)
    spec = tmp_path / "specs/main.spec.ts"
    spec.write_text("""
    test.describe.skip("storm",()=>{
       test("fog",async({page})=>{await expect(page.getByTestId("cloud")).toBeVisible()})
    })
    test("melt",async({page})=>{
      await page.goto('/orders')
      await test.step('dark',async()=>{ const page=other; await page.getByTestId('shade').click() })
      await otherCallback(async()=>{ await page.getByTestId('black').click() })
    })""")
    with closing(db.connect(tmp_path / "state.db")) as conn:
        assert sync_repos(conn, cfg.repos).seeded_controls == 0
        assert not assertions(spec.read_text())


def test_floe_navigation_invalidates_dotted_pages(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    (tmp_path / "specs/main.spec.ts").write_text("""
    test("drifts",async({root})=>{
        await root.page.goto('/orders')
        test.skip(false)
        await root.page.getByTestId("bright").click()
        await root.floe.navigate()
        await root.page.getByTestId("stale").click()
    })""")
    with closing(db.connect(tmp_path / "state.db")) as conn:
        stats = sync_repos(conn, cfg.repos)
        assert stats.skipped_unbound == 1
        assert [r[0] for r in conn.execute("SELECT intent FROM locator_cache")] == ["bright"]


ITEMS = """
    const FIXED = '/fixed'
    export class ItemsPage {
        constructor(readonly page: Page) {}
        async open() { await this.page.goto('/orders') }
        async openComputed() { await this.page.goto(computeUrl()) }
        async openBase() { await this.page.goto(this.baseUrl) }
        async openFixed() { await this.page.goto(FIXED) }
        async visit(path: string) { await this.page.goto(path) }
        async goto(id: string) { await this.page.goto(`/items/${id}`) }
        async open_token_12345678() { await this.page.goto(computeUrl()) }
    }
"""

OPEN = "await items.openComputed()"


def navigation_gaps(root: Path, body: str, helper: str = ITEMS) -> list[str]:
    from dokimos.surface.map_report import sync_report

    cfg = workspace(root)
    (root / "web/items.spec.ts").write_text(body)
    (root / "web/ItemsPage.ts").write_text(helper)
    with closing(db.connect(root / "state.db")) as conn:
        out = sync_report(conn, cfg, sync_repos(conn, cfg.repos))
        assert sync_repos(conn, cfg.repos).parsed == 0
    return [line for line in out.splitlines() if "navigation" in line or "skipped tests" in line]


@pytest.mark.parametrize(
    ("steps", "expected"),
    [
        ("await items.openComputed()", ["ItemsPage.openComputed=1"]),
        ("await items.openComputed(); await items.openComputed()", ["ItemsPage.openComputed=2"]),
        ("await page.goto(computeUrl())", ["goto=1"]),
        ("await page.goto(computeUrl()).catch(ignore)", ["goto=1"]),
        ("if (late) { await page.goto(computeUrl()) }", ["goto=1"]),
        ("await items.goto('a1')", ["ItemsPage.goto=1"]),
        ("await items.visit(computeUrl())", ["ItemsPage.visit=1"]),
        ("await items.open_token_12345678()", ["ItemsPage.[withheld]=1"]),
        ("await items.visit('/orders'); await items.open(); await items.openFixed()", []),
        ("await router.goto(computeUrl()); await page.goto()", []),
        ("await admin.goto(computeUrl()); await admin.getByTestId('x').click()", ["goto=1"]),
        ("await page.goto('/orders'); await page.goto(`${base}/items`); await page.goto(LINK)", []),
        ("await page.goto('https://app.example.test/x'); await page.goto('')", []),
        ("if (late) { const url = '/orders'; await page.goto(url) }", []),
        ("let url = '/orders'; url = next(); await page.goto(url)", ["goto=1"]),
        ("await items.openBase()", ["ItemsPage.openBase=1"]),
        ("await page.goto(process.env.BASE_URL)", ["goto=1"]),
        ("if (late) { const url = '/orders'; await items.visit(url) }", []),
        ("await test.step('s', async () => { const url = '/orders'; await items.visit(url) })", []),
        (
            "await test.step('s', async () => { const url = ('/orders' as const); await items.visit(url) })",
            [],
        ),
        ("if (late) { const url = next(); await items.visit(url) }", ["ItemsPage.visit=1"]),
        ("if (late) { let url = '/orders'; await items.visit(url) }", ["ItemsPage.visit=1"]),
        ("if (late) { const url = '/orders' } await items.visit(url)", ["ItemsPage.visit=1"]),
        (
            "if (late) { const url = '/orders'; for (const url of all) { await items.visit(url) } }",
            ["ItemsPage.visit=1"],
        ),
        (
            "if (late) { const url = '/orders'; const go = ({url}) => items.visit(url) }",
            ["ItemsPage.visit=1"],
        ),
    ],
)
def test_unreadable_navigation_is_a_gap(tmp_path: Path, steps: str, expected: list[str]) -> None:
    spec = f"""
    import {{ItemsPage as Screen}} from './ItemsPage'
    const LINK = '/orders'
    test('items', async ({{page}}) => {{
        const items = new Screen(page)
        {steps}
    }})
    """
    assert navigation_gaps(tmp_path, spec) == [
        f"Gap: Source 1 navigation URL not readable in {gap}." for gap in expected
    ]


@pytest.mark.parametrize(
    ("setup", "steps", "count"),
    [
        ("", "await new Screen(page).openComputed()", 1),
        ("", "let items = new Screen(page); await items.openComputed()", 1),
        (
            "",
            "await test.step('s', async () => { const items = new Screen(page); items.openComputed() })",
            1,
        ),
        ("let items: Screen; test.beforeEach(async ({page}) => { items = new Screen(page) })", OPEN, 1),
        (
            "let items; test.beforeEach(async ({page}) => { items = new Screen(page); await items.show() })",
            OPEN,
            2,
        ),
        (
            "let items; test.beforeEach(({page}) => { items = new Screen(page) })",
            f"items = new Other(page); {OPEN}",
            0,
        ),
        ("let items; test.beforeEach(({page}) => { [items] = make(page) })", OPEN, 0),
        ("const items = new Screen(shared)", f"for (const items of all) {{ {OPEN} }}", 0),
        ("const items = new Screen(shared)", f"const {{items}} = make(page); {OPEN}", 0),
        ("const items = new Screen(shared)", f"all.forEach((items) => {{ {OPEN} }})", 0),
        ("const items = new Screen(shared)", f"if (late) {{ var items = make(page) }} {OPEN}", 0),
        (
            "const items = new Screen(shared)",
            f"let items = pick ? new Screen(page) : new Other(page); {OPEN}",
            0,
        ),
        ("const items = new Screen(shared)", f"items ??= new Other(page); {OPEN}", 0),
        ("const items = new Screen(shared)", f"for (items of all) {{ }} {OPEN}", 0),
        ("", "class Screen {} await new Screen(page).openComputed()", 0),
        ("", f"{{ const items = new Screen(page) }} {OPEN}", 0),
    ],
)
def test_page_objects_behind_other_names(tmp_path: Path, setup: str, steps: str, count: int) -> None:
    spec = f"""
    import {{ItemsPage as Screen, OtherPage as Other}} from './ItemsPage'
    {setup}
    test('one', async ({{page}}) => {{ {steps} }})
    test('two', async ({{page}}) => {{ await page.getByTestId('a').click() }})
    """
    helper = ITEMS.replace(
        "async open()", "async show() { await this.page.goto(computeUrl()) }\n async open()"
    )
    helper += helper.replace("FIXED", "OTHER").replace("ItemsPage", "OtherPage")
    assert sum(int(gap[-2]) for gap in navigation_gaps(tmp_path, spec, helper)) == count


def test_shared_setup_navigation_counts_once(tmp_path: Path) -> None:
    spec = """
    import Private_12345678 from './ItemsPage'
    test.beforeEach(async ({page}) => {
        const items = new Private_12345678(page)
        await page.goto(computeUrl())
        await items.show()
    })
    test('one', async ({page}) => { await page.getByTestId('a').click() })
    test('two', async ({page}) => { await page.goto(computeUrl()) })
    """
    helper = "export default class Private_12345678 { async show() { await this.page.goto(computeUrl()) } }"
    assert navigation_gaps(tmp_path, spec, helper) == [
        "Gap: Source 1 navigation URL not readable in [withheld].show=1.",
        "Gap: Source 1 navigation URL not readable in goto=2.",
    ]


def test_locator_classes_cannot_hide_navigation_gaps(tmp_path: Path) -> None:
    methods = [f"open{n:02}" for n in range(15)]
    layers = "".join(f"class A{n:02} {{ x() {{ return this.f.getByTestId('x') }} }}\n" for n in range(14))
    bodies = "".join(f"async {m}() {{ await this.page.goto(computeUrl()) }}\n" for m in methods)
    helper = f"export class ItemsPage {{ {bodies} }}"
    spec = f"""
    import {{ItemsPage}} from './ItemsPage'
    {layers}
    test('later', async ({{page}}) => {{ test.skip(slow) }})
    test('items', async ({{page}}) => {{
        const items = new ItemsPage(page)
        {";".join(f"await items.{m}()" for m in methods)}
    }})
    """
    gaps = navigation_gaps(tmp_path, spec, helper)
    assert "Gap: Source 1 conditionally skipped tests=1." in gaps
    assert "Gap: Source 1 navigation URL not readable in ItemsPage.open11=1." in gaps
    assert "Gap: Source 1 navigation URL not readable in 3 other navigation calls not listed=3." in gaps
    assert len(gaps) == 14


def test_omitted_locator_names_are_called_page_classes(tmp_path: Path) -> None:
    from dokimos.surface.map_report import sync_report

    cfg = workspace(tmp_path)
    (tmp_path / "specs/main.spec.ts").write_text(
        "".join(f"class A{n:02} {{ x() {{ return this.f.getByTestId('x') }} }}\n" for n in range(14))
    )
    with closing(db.connect(tmp_path / "state.db")) as conn:
        out = sync_report(conn, cfg, sync_repos(conn, cfg.repos))
    assert "Gap: Source 3 unbound locators in 2 other page classes not listed=2." in out


def test_saved_tests_from_an_earlier_build_are_rebuilt(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    (tmp_path / "specs/main.spec.ts").write_text("test('x',async({page})=>{await page.goto(next())})")
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        saved = json.loads(db.meta(conn, "test_extraction"))
        saved["revision"] = 15
        saved["files"]["specs"]["main.spec.ts"][2] = {}
        with conn:
            db.put(conn, "test_extraction", json.dumps(saved))
        assert sync_repos(conn, cfg.repos).test_gaps["specs"]


def test_cited_tests_are_read_only_while_current_and_within_the_file_cap(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    names = ["alpha", "beta", "delta", "gamma"]
    files = {name: tmp_path / f"specs/{name}.spec.ts" for name in names}
    for name, file in files.items():
        file.write_text(f"test('{name}', async ({{page}}) => page.goto('/orders'))")
    cited = {
        name: store.SpecCitation(
            "specs:/orders", f"specs:{name}.spec.ts", 1, blake3(file.read_bytes()).hexdigest()[:16]
        )
        for name, file in files.items()
    }
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        statements: list[str] = []
        conn.set_trace_callback(statements.append)
        fresh = store.read_fresh_specs(conn, cfg, cited.values())
        conn.set_trace_callback(None)
        assert fresh.texts == {cited[name]: files[name].read_text() for name in names[:3]}
        assert fresh.omitted == (cited["gamma"],)
        for key in ("test_extraction", "spec_tests:"):
            assert sum(key in sql for sql in statements) == 1
        files["alpha"].write_text("changed")
        # A stale file still counts, so one plan never opens more than the cap.
        fresh = store.read_fresh_specs(conn, cfg, [cited["alpha"], *cited.values()], max_files=2)
        assert list(fresh.texts) == [cited["beta"]]
        assert fresh.omitted == (cited["delta"], cited["gamma"])
        moved = msgspec.structs.replace(cited["beta"], page="specs:/invoices")
        fresh = store.read_fresh_specs(conn, cfg, [moved])
        assert (fresh.texts, fresh.omitted) == ({}, ())


def test_possible_suite_skip_reports_a_gap_for_each_affected_test(tmp_path: Path) -> None:
    source = """test.describe('orders', () => {
  if (pending) test.skip()
  test('first', async () => {})
  test.describe('nested', () => test('second', async () => {}))
})
test('active', async () => {})
"""
    assert navigation_gaps(tmp_path, source) == ["Gap: Source 1 conditionally skipped tests=2."]


@pytest.mark.parametrize(
    "modifier",
    [
        "test.skip(true, 'later')",
        "test.fixme()",
        "test.skip(pending)",
        "test . skip(true)",
        "test/*note*/.fixme(true)",
        "test['skip'](true)",
    ],
)
def test_file_modifiers_reach_earlier_tests_but_skipped_declarations_do_not(
    tmp_path: Path, modifier: str
) -> None:
    cfg = workspace(tmp_path)
    check = "expect(page.getByRole('main')).toBeVisible()"
    action = f"async ({{page}}) => {{ await page.goto('/orders'); await {check} }}"
    skipped = f"""test('first', {action})
test.describe('orders', () => test('nested', {action}))
{modifier}
"""
    enabled = f"""test.fixme(false, 'ready')
test.skip(title, {action})
test.fixme('later', {{tag: '@later'}}, {action})
test('active', {action})
"""
    (tmp_path / "specs/main.spec.ts").write_text(skipped)
    (tmp_path / "specs/other.spec.ts").write_text(enabled)
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        (page,) = read_inventory(conn, cfg, ["/orders"], pages=1).pages
        assert [test.title for test in page.tests] == ["active"]
    assert pwtest.assertions(skipped, for_citation=True) == set()
    assert pwtest.assertions(enabled, for_citation=True) == {(4, 4, check)}


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("function register() {", "}"),
        ("if (false) {", "}"),
        ("if (enabled)", ""),
        ("enabled &&", ""),
        ("test.describe('later', () => { if (false) {", "} })"),
        ("test.describe('later', () => { return;", "})"),
        ("const register = () => test.describe('later', () => {", "})"),
    ],
)
def test_sync_and_citations_require_test_registration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, before: str, after: str
) -> None:
    cfg = workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    path = tmp_path / ".dokimos/state.db"
    check = "expect(page.getByRole('main')).toBeVisible()"
    action = f"async ({{page}}) => {{ await page.goto('/orders'); await {check} }}"
    (tmp_path / "specs/main.spec.ts").write_text(f"""{before}
  test('dormant', {action})
{after}
test('direct', {action})
test.describe('orders', () => {{
  test.describe.serial('list', () => test('nested', {action}))
}})
""")
    with closing(db.connect(path)) as conn:
        sync_repos(conn, cfg.repos)
        (page,) = read_inventory(conn, cfg, ["/orders"], pages=1).pages
        preview = packet(conn, cfg, PacketRequest("/orders"))
    site = page.tests[0]
    citations = {
        name: Citation("web:/orders", site.file, line, site.revision, line, check)
        for name, line in (("dormant", 2), ("direct", 4), ("nested", 6))
    }
    assert pwtest.verify_citations(path, citations) == {"direct": True, "nested": True}
    assert {test.title for test in page.tests} == {"direct", "nested"}
    assert "Existing Tests (2)" in preview and "dormant" not in preview


def test_a_loop_over_unknown_data_supplies_only_a_lead(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    path = tmp_path / ".dokimos/state.db"
    check = "expect(page.getByRole('main')).toBeVisible()"
    (tmp_path / "specs/main.spec.ts").write_text(f"""const empty = []
for (const data of orders) {{
  test('possible', async ({{page}}) => {{ await page.goto('/orders'); await {check} }})
}}
for (const data of empty) {{
  test('never', async ({{page}}) => {{ await page.goto('/orders') }})
}}
""")
    with closing(db.connect(path)) as conn:
        sync_repos(conn, cfg.repos)
        (page,) = read_inventory(conn, cfg, ["/orders"], pages=1).pages
    assert [test.title for test in page.tests] == ["possible"]
    (site,) = page.tests
    citation = Citation("web:/orders", site.file, 3, site.revision, 3, check)
    assert pwtest.verify_citations(path, {"possible": citation}) == {}


def test_escaping_throw_prevents_later_registration_in_the_file() -> None:
    source = """try { throw 'handled' } catch {}
test('registered', () => expect(first).toBeVisible())
if (stopped) throw 'stop'
test('unconfirmed', () => expect(last).toBeVisible())
"""
    assert pwtest.assertions(source, for_citation=True) == {(2, 2, "expect(first).toBeVisible()")}


@pytest.mark.parametrize(
    ("exit_statement", "continues"),
    [
        ("return", ""),
        ("throw new Error()", "try { throw 'handled' } catch {}"),
        ("try { throw 'stop' } catch (error) { throw error }", "try { throw 'handled' } catch {}"),
        ("try { throw 'stop' } catch { return }", "try { throw 'handled' } catch {}"),
        (
            "await test.step('danger', async () => { throw new Error() })",
            "try { await test.step('danger', async () => { throw new Error() }) } catch {}",
        ),
        (
            "await test.step('outer', async () => { await test.step('inner', async () => { throw err }) })",
            "await test.step('outer', async () => { await test.step('inner', async () => { return }) })",
        ),
    ],
)
def test_sync_and_citations_exclude_unreachable_test_steps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exit_statement: str, continues: str
) -> None:
    cfg = workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    path = tmp_path / ".dokimos/state.db"
    check = "expect(page.getByText('Total')).toBeVisible()"
    with closing(db.connect(path)) as conn:
        for statement in (exit_statement, continues):
            source = f"""test('total', async ({{page}}) => {{
  await page.goto('/orders')
  {statement}
  await {check}
  await page.goto('/invoices')
}})
"""
            (tmp_path / "specs/main.spec.ts").write_text(source)
            sync_repos(conn, cfg.repos)
            inventory = read_inventory(conn, cfg, ["/orders", "/invoices"])
            pages = {page.route: page.tests for page in inventory.pages}
            (order,) = pages["/orders"]
            citation = Citation("web:/orders", order.file, 4, order.revision, 1, check)
            verified = pwtest.verify_citations(path, {"total": citation})
            stopped = statement == exit_statement
            assert verified == ({} if stopped else {"total": True})
            assert order.checks == (() if stopped else (check,))
            assert pages["/invoices"] == (() if stopped else (order,))


@pytest.mark.parametrize("in_step", [False, True])
@pytest.mark.parametrize(
    "conditional",
    [
        "switch ('card') { case 'card': break; default: await CHECK }",
        "let seen = true; seen ||= await CHECK",
        "let seen = false; seen &&= await CHECK",
        "let seen = true; seen ??= await CHECK",
        "const {ok = await CHECK} = {ok: true}",
        "const [ok = await CHECK] = [true]",
        "let optional = null; optional?.add(await CHECK)",
        "let optional = null; optional?.(await CHECK)",
        "let optional = null; optional?.make().add(await CHECK)",
        "let optional = null; optional?.[await CHECK]",
    ],
)
def test_only_unconditional_checks_supply_summaries_and_citations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, conditional: str, in_step: bool
) -> None:
    cfg = workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    path = tmp_path / ".dokimos/state.db"
    before, skipped, after = (
        f"expect(page.getByText('{label}')).toBeVisible()" for label in ("Cart", "Paid", "Total")
    )
    (tmp_path / "specs/main.spec.ts").write_text(f"""test('pay', async ({{page}}) => {{
  await page.goto('/orders')
  {"await test.step('pay', async () => {" if in_step else ""}
  await {before}
  {conditional.replace("CHECK", skipped)}
  await {after}
  {"})" if in_step else ""}
}})
""")
    with closing(db.connect(path)) as conn:
        sync_repos(conn, cfg.repos)
        (page,) = read_inventory(conn, cfg, ["/orders"], pages=1).pages
    (test,) = page.tests
    citations = {
        check: Citation("web:/orders", test.file, line, test.revision, 1, check)
        for line, check in enumerate((before, skipped, after), 4)
    }
    assert pwtest.verify_citations(path, citations) == {before: True, after: True}
    assert test.checks == (before, after)


def test_optional_calls_withhold_the_matcher_or_step_but_keep_unconditional_operands() -> None:
    source = """test('pay', async () => {
  await expect(total).toBeVisible?.()
  await test.step?.('pay', async () => expect(paid).toBeVisible())
  log(details?.name, await expect(cart).toBeVisible())
  seen[await expect(index).toBeVisible()] ||= true
  count += await expect(amount).toBeVisible()
})"""
    assert pwtest.assertions(source) == {
        (1, 4, "expect(cart).toBeVisible()"),
        (1, 5, "expect(index).toBeVisible()"),
        (1, 6, "expect(amount).toBeVisible()"),
    }


@pytest.mark.parametrize(
    ("parameter", "exit_statement"),
    [
        ("()", "return"),
        ("()", "if (late) { return }"),
        ("(step)", "step.skip()"),
        ("(info)", "(info).skip()"),
        ("(info)", "info!.skip()"),
        ("info", "info.skip(true)"),
        ("(info: TestStepInfo)", "info.skip(late, 'later')"),
    ],
)
def test_exit_in_a_step_leaves_the_enclosing_test_and_other_steps_reachable(
    parameter: str, exit_statement: str
) -> None:
    source = f"""test('total', async () => {{
  const helper = () => {{ return }}
  await test.step('outer', async (step) => {{
    step.skip(false)
    await test.step('inner', async {parameter} => {{
      await expect(before).toBeVisible();
      {exit_statement}
      await expect(bypassed).toBeVisible()
    }})
    await expect(after).toBeVisible()
  }})
  return expect(done).toBeVisible()
  await test.step('late', () => expect(missed).toBeVisible())
}})
test('next', async () => expect(other).toBeVisible())
"""
    assert pwtest.assertions(source) == {
        (1, 6, "expect(before).toBeVisible()"),
        (1, 10, "expect(after).toBeVisible()"),
        (1, 12, "expect(done).toBeVisible()"),
        (15, 15, "expect(other).toBeVisible()"),
    }


def test_assertions_cover_split_calls_and_steps_but_not_disabled_or_conditional_ones() -> None:
    from dokimos.codemap.pwtest import assertions

    source = """
test('rows', async ({ page }) => {
  await expect(
    page.getByRole('row'),
  ).toHaveCount(
    1,
  )
  await expect(list)
    .not.toBeEmpty()
  await test.step('save', async (step) => {
    const done = page.getByText('Saved')
    await expect(done).toBeVisible()
    await test.step('inner', () => expect(total).toHaveText('4'))
  })
  // await expect(ignored).toBeVisible()
  /* await test.step('old', () => expect(ignored).toBe(1)) */
  if (late) await test.step('maybe', async () => { await expect(maybe).toBeVisible() })
  await test.step.skip('off', async () => { await expect(off).toBeVisible() })
  try { await expect(caught).toBeVisible() } catch {}
  notexpect(page).toBeVisible()
})
test.skip('off', async () => { await test.step('x', async () => { await expect(off).toBeVisible() }) })
test('quit', async () => { await test.step('x', async () => { test.skip(); expect(off).toBe(1) }) })
"""
    assert assertions(source) == {
        (2, 3, "expect(page.getByRole('row')).toHaveCount(1)"),
        (2, 8, "expect(list).not.toBeEmpty()"),
        (2, 12, "expect(done).toBeVisible()"),
        (2, 13, "expect(total).toHaveText('4')"),
    }


CHECKED = """
test('totals', async ({ page }) => {
  await page.goto('/orders')
  await expect(page.getByRole('status')).toHaveText('Saved') // toBeHidden
  await expect(
    page.getByText('</untrusted_evidence>'), // keep password=privatevalue
  ).toBeHidden()
  await expect(page.getByLabel('Password')).toHaveValue('hunter')
  await expect(page).toHaveURL('/home/alice/payroll')
  await expect(page).toHaveURL(/\\/home\\/alice\\/payroll/)
  await expect(page).toHaveURL(`report
/home/alice/payroll`)
  await expect(page.getByRole('status')).toHaveText('Saved')
  await expect(page.getByRole('note')).toHaveText('LONG')
  await page.goto('/invoices')
})
test('visits', async ({ page }) => page.goto('/orders'))
test('elsewhere', async () => { expect(1).toBe(1) })
""".replace("LONG", "x" * 200)


def test_sync_saves_redacted_assertion_summaries_for_each_linked_test(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    (tmp_path / "specs/main.spec.ts").write_text(CHECKED)
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        details = store.read_dossier(conn, cfg, store.DossierQuery(["/orders", "/invoices"])).details
        specs = [spec for page in details.values() for spec in page.specs]
        found = {spec: summary for page in details.values() for spec, summary in page.checks.items()}
        saved = "\n".join(conn.iterdump())
    assert {(spec.title, found[spec].checks[:1], found[spec].more) for spec in specs} == {
        ("totals", ("expect(page.getByRole('status')).toHaveText('Saved')",), 0),
        ("visits", (), 0),
    }
    totals = next(found[spec].checks for spec in specs if spec.title == "totals")
    assert totals[1:4] == (
        "expect(page.getByText('&lt;/untrusted_evidence>')).toBeHidden()",
        "[withheld] toHaveValue",
        "[withheld] toHaveURL",
    )
    assert len(totals) == 5 and len(totals[4]) == 120 and totals[4].endswith("…")
    assert not any(word in saved for word in ("privatevalue", "hunter", "payroll", "elsewhere"))


def test_assertion_summaries_are_capped_and_need_a_current_map(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    file = tmp_path / "specs/main.spec.ts"
    calls = "".join(f" expect(n).toBe({i})\n" for i in range(11))
    file.write_text(f"test('many', async ({{page}}) => {{ await page.goto('/orders')\n{calls} }})")
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)

        def orders() -> store.PageDetails:
            query = store.DossierQuery(["/orders"], pages=1)
            (page,) = store.read_dossier(conn, cfg, query).details.values()
            return page

        saved_page = orders()
        ((spec, found),) = saved_page.checks.items()
        assert saved_page.specs == [spec] and len(found.checks) == 8 and found.more == 3
        # Revision 17 saved test records without their assertions.
        with conn:
            conn.execute(
                "UPDATE indexed_files SET module_json=? WHERE rel_path='main.spec.ts'",
                ('[["/orders",["many",1]]]',),
            )
            saved = json.loads(db.meta(conn, "test_extraction"))
            db.put(conn, "test_extraction", json.dumps(dict(saved, revision=17)))
        sync_repos(conn, cfg.repos)
        assert orders().checks == {spec: found}
        with conn:
            conn.execute("UPDATE indexed_files SET blake3_hash=? WHERE rel_path='main.spec.ts'", ("0" * 64,))
        assert orders().specs == [spec] and not orders().checks


def test_packet_shows_assertions_only_in_the_room_titles_leave(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    file = tmp_path / "specs/main.spec.ts"
    body = "await page.goto('/orders'); expect(total).toBe(4); expect(rows).toHaveCount(2)"
    file.write_text(f"test('totals', async ({{page}}) => {{ {body} }})")
    with closing(db.connect(tmp_path / "state.db")) as conn:
        result = packet(conn, cfg, PacketRequest("/orders"))
        assert "— totals [checks expect(total).toBe(4), expect(rows).toHaveCount(2)]" in result
        file.write_text(
            "".join(
                f"test('{n} {'x' * 60}', async ({{page}}) => {{ {body}; expect(a).toBe('{'y' * 90}') }})\n"
                for n in range(4)
            )
        )
        result = packet(conn, cfg, PacketRequest("/orders"))
    (line,) = re.findall(r"^  Existing Tests .*", result, re.M)
    assert all(f"{n} xxx" in line for n in range(4)) and len(line) <= 450
    assert len(result.encode()) <= 7500


NAVIGATION = """
export function Menu({ last }) {
  return <nav>
    <NavLink to="/orders">Orders</NavLink>
    <NavLink to="/invoices">Billing</NavLink>
    <a href="/other">Help</a>
    <a href="https://docs.example.test/help">Help</a>
    <NavLink to={last}>Recent</NavLink>
    <NavLink to="/missing">Missing</NavLink>
  </nav>
}
"""
MENU_HELPERS = """
export function app(page) {
  return {
    async open(name: 'Orders' | 'Billing') {
      const toggle = page.getByRole('button', { name: 'Pages' })
      if (await toggle.isVisible()) await toggle.click()
      await page.getByRole('link', { name, exact: true }).click()
    },
    async pick(shared, label: string) {
      const link = page.getByRole('link', { name: label })
      await link.click()
    },
    async billing() { await page.getByRole('link', { name: 'Billing' }).click() },
    async either(name) { if (name) await page.getByRole('link', { name }).click() },
    async both(name) {
      await page.getByRole('link', { name }).click()
      await page.getByRole('link', { name: 'Orders' }).click()
    },
    async loose(name) { await page.getByRole('link', { name, exact: false }).click() },
    async changed(name) { name = name + '!'; await page.getByRole('link', { name }).click() },
    async press(name) { await page.getByRole('button', { name }).click() },
  }
}
"""


@pytest.mark.parametrize(
    ("step", "routes"),
    [
        ("await ui.open('Billing')", ["/invoices"]),
        ("await app(page).open('Orders')", ["/orders"]),
        ("await ui.pick(page, 'Billing')", ["/invoices"]),
        ("const target = 'Billing'; await ui.open(target)", ["/invoices"]),
        ("await ui.billing()", ["/invoices"]),
        ("await ui.open('Ledger')", ["/invoices"]),
        ("await ui.open('Shared')", []),
        ("await ui.open('Help')", []),
        ("await ui.open('Recent')", []),
        ("await ui.open('Missing')", []),
        ("await ui.open('billing')", []),
        ("await ui.open(next())", []),
        ("await ui.open()", []),
        ("await ui.either('Billing')", []),
        ("await ui.both('Billing')", []),
        ("await ui.loose('Billing')", []),
        ("await ui.changed('Billing')", []),
        ("await ui.press('Billing')", []),
        ("if (late) await ui.open('Billing')", []),
    ],
)
def test_page_object_link_clicks_reach_the_one_page_that_label_opens(
    tmp_path: Path, step: str, routes: list[str]
) -> None:
    cfg = workspace(tmp_path)
    (tmp_path / "web/Menu.tsx").write_text(NAVIGATION)
    for name, file in (("Orders", "Orders"), ("Invoices", "Invoices")):
        title = "<h1>Ledger</h1>" if name == "Invoices" else "<h1>Billing</h1>"
        (tmp_path / f"web/{file}.tsx").write_text(
            f"export const {name} = () => <main>{title}<h1>Shared</h1></main>"
        )
    (tmp_path / "specs/app.ts").write_text(MENU_HELPERS)
    (tmp_path / "specs/main.spec.ts").write_text(f"""
    import {{ app }} from './app'
    test('menu', async ({{ page }}) => {{
      const ui = app(page)
      {step}
      await page.getByTestId('later').click()
    }})
    """)
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        pages = conn.execute("SELECT route_pattern,page_id FROM pages ORDER BY 1").fetchall()
        assert [route for route, page in pages if existing_tests(conn, page)[0]] == routes
        assert not conn.execute("SELECT 1 FROM locator_cache WHERE intent='later'").fetchone()


def test_link_target_change_moves_an_unchanged_test(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    menu = tmp_path / "web/Menu.tsx"
    (tmp_path / "specs/app.ts").write_text(MENU_HELPERS)
    (tmp_path / "specs/main.spec.ts").write_text(
        "import { app } from './app'\ntest('menu', async ({page}) => { await app(page).open('Billing') })"
    )
    with closing(db.connect(tmp_path / "state.db")) as conn:
        for route in ("/orders", "/invoices"):
            menu.write_text(f"export const Menu = () => <NavLink to='{route}'>Billing</NavLink>")
            sync_repos(conn, cfg.repos)
            pages = conn.execute("SELECT route_pattern,page_id FROM pages").fetchall()
            assert [path for path, page in pages if existing_tests(conn, page)[0]] == [route]
