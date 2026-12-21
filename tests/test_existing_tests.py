"""Existing Playwright coverage in the Source Map and planning packet."""

import re
from contextlib import closing
from pathlib import Path

import pytest

from dokimos.codemap.sync import sync_repos
from dokimos.store import db
from dokimos.surface.context_packet import packet
from sample_code import workspace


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
    orders = packet(path, cfg, "/orders")
    invoices = packet(path, cfg, "/invoices")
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
            summary = packet(path, cfg, "/orders")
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
        result = packet(conn, cfg, "/orders")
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
        result = packet(conn, cfg, "/orders")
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
        result = packet(conn, cfg, "/orders")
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
        assert nav.mapped_route(conn, "/tabs/2000/slug") == "/tabs/2000/:id"


def test_sync_counts_excluded_specs_and_indexes_safe_spaces(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    tests = tmp_path / "specs"
    (tests / "buy [id].spec.ts").write_text("test('buy now',async()=>page.goto('/orders'))")
    (tests / "token=privatevalue.spec.ts").write_text("test('leaked',async()=>page.goto('/orders'))")
    with closing(db.connect(tmp_path / "state.db")) as conn:
        result = packet(conn, cfg, "/orders")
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
            "PROJ-9",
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
        result = packet(conn, cfg, "/orders")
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
        assert "frost" in packet(conn, cfg, "/orders")
        assert re.findall(r"^(/\w+) .*\n  Existing Tests .*frost", packet(conn, cfg, "/invoices"), re.M) == [
            "/orders"
        ]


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
        assert "flurry" in packet(conn, cfg, "/orders")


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
        text = packet(conn, cfg, "/orders")
        assert "glow" in text and "frost" not in text
    (match,) = assertions(spec.read_text())
    assert "icicle" in match[2]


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
            assert "[dynamic title]" in packet(conn, cfg, "/orders")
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
