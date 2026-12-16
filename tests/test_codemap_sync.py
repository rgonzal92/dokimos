"""TEST-010. Source-to-navigation integration without real application code."""

from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import pytest

from dokimos.codemap import sync
from dokimos.core.models import Locator
from dokimos.store import db, navigation
from sample_code import history, workspace


def test_route_aliases_and_spacing() -> None:
    source = """
    import { Details /* route */   as   View } from './detail'
    const formSchema = z.object({ code: z.string() })
    const routes = [{ path :   '/items', Component :    View }]
    const Page = () => <Route path = {  "/other" } element = {   <View /> } />
    """
    symbols, _, _ = sync.parse_file("routes.tsx", "frontend", source)
    routes = {item.name: item.refs for item in symbols if item.kind == "route"}
    assert routes == {path: [("render", "./detail#Details")] for path in ("/items", "/other")}
    assert "formSchema" in {item.name for item in symbols}


def test_multilanguage_sync(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    history(tmp_path / "web")
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        counts = sync.sync_repos(conn, cfg.repos)
        assert counts == dict(
            parsed=8,
            reused=0,
            files=8,
            pages=3,
            locators=3,
            unresolved=1,
            test_files=1,
            seeded_controls=3,
            skipped_unbound=1,
        )
        items = set(map(tuple, conn.execute("SELECT kind,name FROM code_nodes")))
        assert {
            ("route", "/orders"),
            ("route", "/invoices"),
            ("component", "StatusBadge"),
            ("store", "useOrderStore"),
            ("api", "/api/status"),
            ("handler", "StatusHandler"),
            ("flag", "preview"),
            ("query_param", "tab"),
            ("storage_key", "last"),
            ("guard", "(active)"),
            ("operation", "Watch"),
            ("operation", "Save"),
            ("resolver", "GetStatus"),
        } <= items
        edges = set(
            map(
                tuple,
                conn.execute("""SELECT a.name,b.name FROM code_edges e
            JOIN code_nodes a ON a.node_id=e.src JOIN code_nodes b ON b.node_id=e.dst"""),
            )
        )
        assert {
            ("/orders", "Orders"),
            ("Orders", "StatusBadge"),
            ("StatusBadge", "Status"),
            ("StatusBadge", "useOrderStore"),
            ("StatusBadge", "/api/status"),
            ("Status", "GetStatus"),
            ("GetStatus", "StatusHandler"),
            ("StatusHandler", "StatusValidator"),
        } <= edges
        rules = set(map(tuple, conn.execute("SELECT field,rule,value FROM schema_constraints")))
        assert {
            ("code", "required", "State"),
            ("note", "optional", "String"),
            ("State", "enum", "OPEN|CLOSED"),
            ("note", "min", "2"),
            ("note", "max", "20"),
            ("note", "regex", "/abc/"),
            ("note", "required", ""),
            ("Code", "max", "8"),
            ("access", "authorize", "required"),
            ("if", "guard_branch", "filter == null"),
        } <= rules
        page = navigation.ensure_page(conn, "/orders")
        assert navigation.get_locator(conn, page, "button_save") == Locator(
            page, "button_save", "#form", None, "button", "Save"
        )
        assert navigation.get_locator(conn, page, "add_line") == Locator(page, "add_line", test_id="add-line")
        assert navigation.get_locator(conn, page, "note") == Locator(page, "note", test_id="note")
        assert conn.execute("SELECT sample_path FROM route_samples").fetchone()[0] == "/orders"
        assert conn.execute("SELECT churn_30d FROM pages WHERE page_id=?", (page,)).fetchone()[0] == 1
        navigation.upsert_locator(conn, Locator(page, "note", test_id="newer"))
        with patch.object(sync, "parse_file", wraps=sync.parse_file) as spy:
            warm = sync.sync_repos(conn, cfg.repos)
            assert (warm["parsed"], warm["reused"]) == (0, 8)
            spy.assert_not_called()
            (tmp_path / "web/Badge.tsx").write_text("export function StatusBadge(){return null}")
            mixed = sync.sync_repos(conn, cfg.repos)
            assert (mixed["parsed"], mixed["reused"]) == (1, 7)
            assert spy.call_count == 1 and spy.call_args.args[0] == "Badge.tsx"
        assert not conn.execute("SELECT * FROM schema_constraints WHERE rule='regex'").fetchall()
        assert navigation.get_locator(conn, page, "note") == Locator(page, "note", test_id="newer")
        assert not conn.execute("SELECT * FROM code_fts WHERE code_fts MATCH 'preview'").fetchall()
        forced = sync.sync_repos(conn, cfg.repos, full=True)
        assert (forced["parsed"], forced["reused"]) == (8, 0)
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()


def test_removal_exclusions_and_missing_repo(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    for directory in sync.SKIP - {".git"}:
        path = tmp_path / "web" / directory
        path.mkdir()
        (path / "skip.ts").write_text("bad")
    (tmp_path / "web/link.ts").symlink_to(tmp_path / "web/store.ts")
    with closing(db.connect(tmp_path / "index.db")) as conn:
        assert sync.sync_repos(conn, cfg.repos)["files"] == 8
        (tmp_path / "web/routes.tsx").rename(tmp_path / "web/old.txt")
        removed = sync.sync_repos(conn, cfg.repos)
        assert (removed["pages"], removed["reused"]) == (0, 7)
        assert sync.sync_repos(conn, cfg.repos[:1])["files"] == 5
        assert conn.execute("SELECT count(*) FROM locator_cache").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM route_samples").fetchone()[0] == 0
        (tmp_path / "api").rename(tmp_path / "moved")
        with pytest.raises(FileNotFoundError):
            sync.sync_repos(conn, cfg.repos)
        assert {r[0] for r in conn.execute("SELECT rel_path FROM indexed_files")} == {
            "Badge.tsx",
            "Invoices.tsx",
            "Orders.tsx",
            "store.ts",
            "status.graphql",
        }


def test_safe_bindings_and_upgrade(tmp_path: Path) -> None:
    import msgspec

    cfg = workspace(tmp_path)
    spec = tmp_path / "specs/main.spec.ts"
    spec.write_text("""
    const PATH='/orders?private';
    const SAVE='Save';
    const ITEM='item';
    const FRAME='#panel';
    test('local',async({page})=>{
      const ID='active';
      await page.goto(PATH);
      await second.goto('/invoices');
      const save=page.frameLocator(FRAME).frameLocator('#child').getByRole('button',{name:SAVE});
      await save.click(); await save.click();
      await second.getByTestId(ITEM).click();
      await page.getByTestId(ID).click();
      const stale=page.getByTestId('stale');
      await page.goto('/other');
      await stale.click(); await save.click();
      await page.locator('[data-testid="tab"]').click();
      await page.goto(dynamic);
      await page.getByTestId('no-route').click();
      await second.getByTestId(ITEM).click();
      await second.goto(`/other/${id}`);
      await second.getByTestId('dynamic').click();
    })
    test('another',async({page})=>{
      const SAVE="shadowed"
      await page.getByTestId("unbound").click()
      await page.goto('/other')
      await page.getByTestId(SAVE).click()
      await page.getByTestId(LATER).click()
      const LATER="late"
      let control=page.getByTestId("reassigned")
      control=page.getByTestId("another")
      await control.click()
      await helper(page).getByTestId("helper").click()
      await page.goto("/other")
      await page.frameLocator(unknown).getByTestId("unsafe").click()
      await page.getByTestId('wrong'+'id').click()
      await page.getByTestId("duplicate-id").click()
      await page.goto('/wrong' + '/route')
      await page.getByTestId("bad").click()
      await page.goto('http://[')
      await page.getByTestId("bad-url").click()
    })
    function helper(page){page.goto('/orders');page.getByTestId('ignore').click()}
    """)
    other = spec.with_name("conflict.spec.ts")
    other.write_text("""test("conflict",async()=>{
    await tab.goto('/other')
    await tab.getByTestId("duplicate_id").click()
    await tab.getByTestId("tab").click()
    })""")
    with closing(db.connect(tmp_path / "index.db")) as conn:
        stats = sync.sync_repos(conn, cfg.repos)
        rows = conn.execute(
            "SELECT route_pattern,intent,l.frame_chain FROM locator_cache l JOIN pages USING(page_id)"
        )
        assert set(map(tuple, rows)) == {
            ("/orders", "button_save", "#panel >> #child"),
            ("/invoices", "item", ""),
            ("/orders", "active", ""),
            ("/other", "tab", ""),
        }
        assert stats["test_files"] == 2 and stats["seeded_controls"] == 4 and stats["skipped_unbound"] == 5
        assert not conn.execute("SELECT 1 FROM route_samples WHERE sample_path LIKE '%private%'").fetchone()
        expected = {**stats, "parsed": 0, "reused": stats["files"]}
        upgrade = {**stats, "parsed": 2, "reused": stats["files"] - 2}
        assert sync.sync_repos(conn, cfg.repos) == expected
        conn.execute("DELETE FROM meta WHERE key='test_extraction'")
        assert sync.sync_repos(conn, cfg.repos) == upgrade
        assert sync.sync_repos(conn, cfg.repos) == expected
        conn.execute("""UPDATE meta SET value='{"revision":0}' WHERE key='test_extraction'""")
        assert sync.sync_repos(conn, cfg.repos) == upgrade
        assert sync.sync_repos(conn, cfg.repos) == expected
        page = navigation.ensure_page(conn, "/orders")
        navigation.record_hit(conn, page, "active")
        navigation.record_heal(conn, Locator(page, "button_save", test_id="changed"))
        other.write_text("test('empty',async()=>{})")
        assert sync.sync_repos(conn, cfg.repos)["parsed"] == 1
        spec.unlink()
        stats = sync.sync_repos(conn, cfg.repos)
        assert stats["test_files"] == 1 and stats["skipped_unbound"] == stats["seeded_controls"] == 0
        assert {row[0] for row in conn.execute("SELECT intent FROM locator_cache")} == {
            "active",
            "button_save",
        }
        meta = msgspec.json.decode(
            conn.execute("SELECT value FROM meta WHERE key='test_extraction'").fetchone()[0]
        )
        assert "main.spec.ts" not in str(meta) and "conflict.spec.ts" in str(meta)


def test_ambiguous_bindings(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    (tmp_path / "specs/main.spec.ts").write_text("""
        const NAME="global"
        test("shadow", async ({page,NAME})=>{
            await page.goto('/orders')
            await page.getByTestId(NAME).click()
            await page.getByRole('button',{name:"Guess", exact:false}).click()
            await page.getByRole('button',{nested:{name:"Wrong"}}).click()
            await helper(page)
            await page.getByTestId("after-helper").click()
        })
        test("frames",async ({page})=>{
            await page.goto("/invoices")
            const item=page.frameLocator('#left').getByTestId('sample')
            await item.click()
            await page.frameLocator('#right').getByTestId('sample').click()
        })
    """)
    with closing(db.connect(tmp_path / "index.db")) as conn:
        stats = sync.sync_repos(conn, cfg.repos)
        assert stats["seeded_controls"] == stats["locators"] == 0
        assert stats["skipped_unbound"] == 1
        assert sync.sync_repos(conn, cfg.repos) == {**stats, "parsed": 0, "reused": stats["files"]}


@pytest.mark.parametrize(
    ("source", "reason"),
    [
        ("", "no indexed definitions"),
        ("export type T=number", "no indexed definitions"),
        ("export const cfg={}", "exported but unindexed"),
        ("export const cfg=2", "exported but unindexed"),
        ("export enum cfg {A}", "exported but unindexed"),
        ("export const other=2", "no matching export"),
        ("export * as cfg from './Badge'", "unknown"),
        ("export const {cfg}=value", "exported but unindexed"),
        ("function Other(){}", "no matching export"),
        ("Object.assign(exports,{cfg:2})", "unknown"),
        ('Object.defineProperty(exports,"cfg",{value:2})', "unknown"),
        ("export const other=1; export {cfg", "unknown"),
        ("const x ? export const cfg =", "unknown"),
        ("export * from './second'", "export cycle"),
    ],
)
def test_link_reasons(tmp_path: Path, source: str, reason: str) -> None:
    from dokimos.store.bindings import breakdown

    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    (web / "routes.tsx").write_text("import {cfg} from './first'; function View(){return [cfg,cfg]}")
    (web / "first.ts").write_text(source)
    (web / "second.ts").write_text("export * from './first'")
    with closing(db.connect(tmp_path / "state.db")) as conn:
        for full in (False, False, True):
            assert sync.sync_repos(conn, cfg.repos, full)["unresolved"] == 1
            assert breakdown(conn, ["web"], 1) == [f"Source 1 tsx unresolved=1 ({reason})"]
        conn.execute("UPDATE code_nodes SET attrs=json_remove(attrs,'$.reason') WHERE kind='unresolved'")
        assert "unknown" in str(breakdown(conn, ["web"], 1))


def test_alias_origin_and_config(tmp_path: Path) -> None:
    from dokimos.store import evidence

    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    (web / "tsconfig.json").write_text(
        '{"compilerOptions":{"baseUrl":".","paths":{"ui/*":["components/*"]}}}'
    )
    (web / "barrel.ts").write_text("export {Leaf} from 'ui/missing'")
    (web / "routes.tsx").write_text("""import {Leaf} from './barrel'
import {Leaf as Other} from 'barrel'
import {read} from 'node:fs'
function View(){read();return <><Leaf/><Other/></>}""")
    with closing(db.connect(tmp_path / "state.db")) as conn:
        for full in (False, True):
            assert sync.sync_repos(conn, cfg.repos, full)["unresolved"] == 0
            assert evidence.meta(conn, "source:aliases") == '[["web","barrel.ts","no local target"]]'
        (web / "app").mkdir()
        config = web / "app/tsconfig.json"
        config.symlink_to(web / "tsconfig.json")
        (web / "app/view.tsx").write_text("import {useState} from 'react';function View(){useState()}")
        for parent in ("", '"pkg"', '["./other"]', '"./missing"'):
            if parent:
                if config.is_symlink():
                    config.unlink()
                config.write_text('{"extends":' + parent + "}")
            assert sync.sync_repos(conn, cfg.repos)["unresolved"] == 0
            assert (
                "unsupported project config"
                in conn.execute(
                    "SELECT attrs FROM code_nodes WHERE rel_path='app/view.tsx' AND name='View'"
                ).fetchone()[0]
            )
