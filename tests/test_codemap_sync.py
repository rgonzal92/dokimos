"""TEST-010. Source-to-navigation integration without real application code."""

import json
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import pytest

from dokimos.codemap import csharp, sync, ts
from dokimos.codemap.trace import Budget
from dokimos.core import SettingsError
from dokimos.core.config import App, Repo, WorkspaceConfig
from dokimos.core.models import Locator
from dokimos.store import codemap_store as store
from dokimos.store import db, navigation
from dokimos.surface.map_report import sync_report
from sample_code import explain, history, still, workspace


def test_route_aliases_and_spacing() -> None:
    source = """
    import { Details /* route */   as   View } from './detail'
    const formSchema = z.object({ code: z.string() })
    const routes = [{ path :   '/items', Component :    View }]
    const Page = () => <Route path = {  "/other" } element = {   <View /> } />
    """
    symbols = ts.extract_source(source)
    routes = {item.name: item.refs for item in symbols if item.kind == "route"}
    assert routes == {path: [("render", "./detail#Details")] for path in ("/items", "/other")}
    assert "formSchema" in {item.name for item in symbols}


def test_ordinary_element_and_component_properties_keep_their_owner() -> None:
    symbols = ts.extract_source("""
    import { DetailModal } from "./detail"
    export function Orders() {
      return {element: <OrderForm name="code" required><button>Apply</button></OrderForm>,
              Component: DetailModal}
    }
    """)
    orders = next(s for s in symbols if s.name == "Orders")
    assert orders.refs == [("render", "OrderForm"), ("import", "./detail#DetailModal")]
    assert orders.rules == [("code", "required", "")]
    assert [item.aria_name for item, _ in orders.controls] == ["Apply"]


def test_only_direct_route_destinations_belong_to_the_route() -> None:
    symbols = ts.extract_source("""
    import { Detail, Cart } from "./pages"
    export const Site = () => [
      {"path": "/detail", "Component": Detail},
      {path: "/cart", 'component': Cart},
      {path: "/form", "element": <Form name="route" required><button>Submit</button></Form>,
       meta: {element: <Filter name="search" required><button>Search</button></Filter>}},
      {path: computed, children: [{path: "sub", element: <Unknown/>}]}
    ]
    """)
    assert {s.name: s.refs for s in symbols if s.kind == "route"} == {
        "/detail": [("render", "./pages#Detail")],
        "/cart": [("render", "./pages#Cart")],
        "/form": [("render", "Form")],
    }
    assert [s.issues for s in symbols if s.kind == "route_gap"] == [["limit: unresolved route parent"]]
    site = next(s for s in symbols if s.name == "Site")
    assert site.refs == [("render", "Filter")]
    assert site.rules == [("search", "required", "")]
    assert [item.aria_name for item, _ in site.controls] == ["Search"]
    assert [e.subject for e in site.effects if e.action == "renders"] == ["Filter"]


def test_computed_object_route_does_not_add_controls_to_the_enclosing_page() -> None:
    symbols = ts.extract_source("""
    export const View = () => ({path: dynamic, element: <Offer><button>Apply</button></Offer>})
    """)
    view = next(s for s in symbols if s.name == "View")
    assert not view.refs and not view.controls and not view.effects
    assert not any(s.kind == "route" for s in symbols)
    assert [s.issues for s in symbols if s.kind == "route_gap"] == [["limit: unresolved route path"]]


def test_module_prefixes_after_unicode_and_inline_comments() -> None:
    files = {
        "ice.ts": """
        // 🧊
        import type from './floe'
        import /* local */ type { Tide } from './tide'
        export default interface Shore {}
        export /* local */ type Snow = number
        export type Ice = string
        """
    }
    module = ts.analyze_repo(files, (), {}, ts.RepoInputs(files.__getitem__)).interfaces["ice.ts"]
    assert module.imports == {"Tide": ("./tide", "Tide")}
    assert module.types == {"Ice"}
    assert module.unknown_default and module.incomplete


def test_multilanguage_sync(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    history(tmp_path / "web")
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        counts = sync.sync_repos(conn, cfg.repos)
        assert counts.publication and counts.publication.roots == {r.id: Path(r.root) for r in cfg.repos}
        assert counts == store.SyncResult(
            publication=counts.publication,
            parsed=8,
            history_refreshed=True,
            reused=0,
            files=8,
            pages=3,
            locators=3,
            unresolved=1,
            alias=0,
            warnings=1,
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
            ("guard", "blocks if filter == null"),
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
        statements: list[str] = []
        conn.set_trace_callback(statements.append)
        warm = sync.sync_repos(conn, cfg.repos)
        conn.set_trace_callback(None)
        assert not any(sql.startswith("CREATE INDEX") for sql in statements)
        assert (warm.parsed, warm.reused) == (0, 8)
        (tmp_path / "web/Badge.tsx").write_text("export function StatusBadge(){return null}")
        mixed = sync.sync_repos(conn, cfg.repos)
        assert (mixed.parsed, mixed.reused) == (1, 7)
        assert not conn.execute("SELECT * FROM schema_constraints WHERE rule='regex'").fetchall()
        assert navigation.get_locator(conn, page, "note") == Locator(page, "note", test_id="newer")
        assert not conn.execute("SELECT * FROM code_fts WHERE code_fts MATCH 'preview'").fetchall()
        forced = sync.sync_repos(conn, cfg.repos, full=True)
        assert (forced.parsed, forced.reused) == (8, 0)
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()


def test_repeated_render_lookups_stay_local(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    for name in ("First", "Second"):
        (tmp_path / "web" / f"{name}.tsx").write_text(
            "function Local(){return <span/>}\n"
            "function Left(){return <Local/>}\n"
            "function Right(){return <Local/>}"
        )
    with closing(db.connect(tmp_path / "index.db")) as conn:
        sync.sync_repos(conn, cfg.repos)
        rows = conn.execute(
            """SELECT s.rel_path,d.rel_path FROM code_edges e
            JOIN code_nodes s ON s.node_id=e.src JOIN code_nodes d ON d.node_id=e.dst
            WHERE e.kind='render' AND d.name='Local'"""
        ).fetchall()
        assert len(rows) == 4 and all(src == dst for src, dst in rows)


@pytest.mark.parametrize("failed_pass", [1, 2])
def test_failed_git_listing_keeps_previous_generation(tmp_path: Path, failed_pass: int) -> None:
    from sample_code import fixture_git

    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    (web / ".gitignore").write_text("hidden.ts\n")
    (web / "hidden.ts").touch()
    fixture_git(tmp_path, "add", "web/routes.tsx")
    remaining = failed_pass

    def unreliable_git(root: Path, *args: str) -> str | None:
        nonlocal remaining
        if root == web and args[0] == "ls-files":
            remaining -= 1
            if not remaining:
                return None
        return sync.git(root, *args)

    with closing(db.connect(tmp_path / "state.db")) as conn:
        assert sync.sync_repos(conn, cfg.repos).files == 8
        generation, _ = store.check_workspace(conn, cfg)
        page = navigation.ensure_page(conn, "/orders")
        learned = Locator(page, "note", test_id="learned")
        navigation.upsert_locator(conn, learned)
        (tmp_path / "api/new.cs").touch()
        before = conn.total_changes
        with pytest.raises(SettingsError, match="Git.*retry"):
            sync.sync_repos(conn, cfg.repos, run_git=unreliable_git)
        assert conn.total_changes == before
        assert store.check_workspace(conn, cfg)[0] == generation
        assert navigation.get_locator(conn, page, "note") == learned
        assert sync.sync_repos(conn, cfg.repos).files == 9
        assert store.check_workspace(conn, cfg)[0] != generation


@pytest.mark.parametrize("initially_offline", [False, True])
def test_changing_root_availability_during_scan_keeps_previous_generation(
    tmp_path: Path, initially_offline: bool
) -> None:
    cfg = workspace(tmp_path)
    api, offline = tmp_path / "api", tmp_path / "offline"

    def changing_git(root: Path, *args: str) -> str | None:
        if args[0] == "log" and root.name == "web":
            if initially_offline:
                offline.rename(api)
            else:
                api.rename(offline)
        return "" if root == api and args[0] == "ls-files" else None

    with closing(db.connect(tmp_path / "state.db")) as conn:
        initial = sync.sync_repos(conn, cfg.repos)
        if initially_offline:
            api.rename(offline)
        with pytest.raises(sync.MapChanged, match="Map inputs changed"):
            sync.sync_repos(conn, cfg.repos, full=True, run_git=changing_git)
        assert initial.publication and store.check_workspace(conn, cfg)[0] == initial.publication.generation
        pages = store.compute_impact(conn, cfg, "StatusValidator").pages
        assert "/orders" in {p.route_pattern for p in pages}


def test_empty_git_listing_cannot_expand_after_git_disappears(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    listings = iter(["", None])

    def git(root: Path, *args: str) -> str | None:
        return next(listings) if args[0] == "ls-files" and root.name == "web" else None

    with closing(db.connect(tmp_path / "state.db")) as conn:
        with pytest.raises(SettingsError, match="Git.*retry"):
            sync.sync_repos(conn, cfg.repos, run_git=git)
        listings = iter(["", ""])
        assert sync.sync_repos(conn, cfg.repos, run_git=git).files == 2
        offline = (tmp_path / "web").rename(tmp_path / "offline")
        partial = sync.sync_repos(conn, cfg.repos, run_git=git)
        assert partial.files == 2
        offline.rename(tmp_path / "web")
        listings = iter([None])
        with pytest.raises(SettingsError, match="Git.*retry"):
            sync.sync_repos(conn, cfg.repos, run_git=git)
        assert partial.publication and store.check_workspace(conn, cfg)[0] == partial.publication.generation
        assert not store.compute_impact(conn, cfg, "StatusBadge").pages


@pytest.mark.parametrize("marker", ["HEAD", "GIT_DIR", "GIT_WORK_TREE", "worktree"])
def test_uncertain_git_root_never_falls_back_to_directory_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, marker: str
) -> None:
    cfg = workspace(tmp_path)
    if marker == "worktree":
        (tmp_path / ".git").write_text("gitdir: missing")
    elif marker != "HEAD":
        monkeypatch.setenv(marker, str(tmp_path))

    def git(root: Path, *args: str) -> str | None:
        return "abcd" if args == ("rev-parse", marker) else None

    with closing(db.connect(tmp_path / "state.db")) as conn, pytest.raises(SettingsError, match="Git.*retry"):
        sync.sync_repos(conn, cfg.repos, run_git=git)


def test_scan_rechecks_replaced_parent(tmp_path: Path) -> None:
    folder = tmp_path / "src"
    folder.mkdir()
    for name in ("a.ts", "b.ts", "c.ts"):
        (folder / name).touch()
    raw = "src/a.ts\0src/b.ts\0src/c.ts\0gone/x.ts\0"
    scan = (p for p, _, _ in sync._scan(tmp_path, raw))
    assert next(scan) == "src/a.ts"
    assert next(scan) == "src/b.ts"
    folder.rename(tmp_path / "moved")
    folder.symlink_to(tmp_path / "moved")
    assert not list(scan)
    assert not list(sync._scan(tmp_path, raw))


def test_removal_and_exclusions(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    for directory in sync.SKIP - {".git"}:
        path = tmp_path / "web" / directory
        path.mkdir()
        (path / "skip.ts").write_text("bad")
    (tmp_path / "web/link.ts").symlink_to(tmp_path / "web/store.ts")
    with closing(db.connect(tmp_path / "index.db")) as conn:
        assert sync.sync_repos(conn, cfg.repos).files == 8
        (tmp_path / "web/routes.tsx").rename(tmp_path / "web/old.txt")
        removed = sync.sync_repos(conn, cfg.repos)
        assert (removed.pages, removed.reused) == (0, 7)
        assert sync.sync_repos(conn, cfg.repos[:1]).files == 5
        assert conn.execute("SELECT count(*) FROM locator_cache").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM route_samples").fetchone()[0] == 0
        with pytest.raises(ValueError, match="Repository drift"):
            store.check_workspace(conn, cfg)
        assert {r[0] for r in conn.execute("SELECT rel_path FROM indexed_files")} == {
            "Badge.tsx",
            "Invoices.tsx",
            "Orders.tsx",
            "store.ts",
            "status.graphql",
        }


def test_all_offline_then_recovered_rebuilds_only_source_evidence(tmp_path: Path) -> None:
    from dokimos.core.models import Finding
    from dokimos.store import findings
    from sample_code import explain

    cfg = workspace(tmp_path)
    with closing(db.connect(tmp_path / "state.db")) as conn:
        initial = sync.sync_repos(conn, cfg.repos)
        page = navigation.ensure_page(conn, "/orders")
        saved = Locator(page, "note", test_id="verified")
        navigation.upsert_locator(conn, saved)
        navigation.learn_frame(conn, page, "#browser")
        navigation.learn_route_sample(conn, "/orders", "/orders", "browser")
        key = findings.add_finding(conn, Finding("/orders", "Broken", "Crash"))
        for repo in cfg.repos:
            Path(repo.root).rename(tmp_path / (repo.id + "-gone"))
        offline = sync.sync_repos(conn, cfg.repos)
        assert not offline.files and not offline.pages and not offline.reused
        assert offline.publication and not offline.publication.roots
        assert offline.publication != initial.publication
        assert sync_report(conn, cfg, offline).count("offline at sync") == 3
        assert not store.compute_impact(conn, cfg, "StatusValidator").pages
        assert "StatusBadge" not in explain(conn, cfg, "/orders")
        assert navigation.get_locator(conn, page, "note") == saved
        assert navigation.page_frame(conn, page) == "#browser"
        assert navigation.list_route_samples(conn, "/orders") == ["/orders"]
        assert findings.list_findings(conn)[0].finding_id == key
        for repo in cfg.repos:
            (tmp_path / (repo.id + "-gone")).rename(repo.root)
        assert "offline at sync" in explain(conn, cfg, "/orders")
        restored = sync.sync_repos(conn, cfg.repos)
        assert restored.publication == initial.publication
        assert navigation.get_locator(conn, page, "note") == saved
        with closing(db.connect(tmp_path / "fresh.db")) as fresh:
            assert sync.sync_repos(fresh, cfg.repos).publication == restored.publication
            for db_conn in (conn, fresh):
                assert "StatusBadge" in explain(db_conn, cfg, "/orders")
                assert navigation.existing_tests(db_conn, navigation.ensure_page(db_conn, "/orders"))[0] == 1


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
        assert stats.test_files == 2 and stats.seeded_controls == 4 and stats.skipped_unbound == 5
        assert not conn.execute("SELECT 1 FROM route_samples WHERE sample_path LIKE '%private%'").fetchone()
        expected = msgspec.structs.replace(stats, parsed=0, reused=stats.files, history_refreshed=False)
        upgrade = msgspec.structs.replace(stats, parsed=2, reused=stats.files - 2)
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
        assert sync.sync_repos(conn, cfg.repos).parsed == 1
        spec.unlink()
        stats = sync.sync_repos(conn, cfg.repos)
        assert stats.test_files == 1 and stats.skipped_unbound == stats.seeded_controls == 0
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
    import msgspec

    with closing(db.connect(tmp_path / "index.db")) as conn:
        stats = sync.sync_repos(conn, cfg.repos)
        assert stats.seeded_controls == stats.locators == 0
        assert stats.skipped_unbound == 1
        assert sync.sync_repos(conn, cfg.repos) == msgspec.structs.replace(
            stats, parsed=0, reused=stats.files, history_refreshed=False
        )


@pytest.mark.parametrize(
    ("source", "reason"),
    [
        ("", "no indexed definitions"),
        ("export type T=number", "no indexed definitions"),
        ("export let cfg={}", "exported but unindexed"),
        ("export const cfg=2", "exported but unindexed"),
        ("export const cfg = other", "exported but unindexed"),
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
    from dokimos.surface.map_report import _breakdown

    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    (web / "routes.tsx").write_text("import {cfg} from './first'; function View(){return [cfg,cfg]}")
    (web / "first.ts").write_text(source)
    (web / "second.ts").write_text("export * from './first'")
    with closing(db.connect(tmp_path / "state.db")) as conn:
        for full in (False, False, True):
            assert sync.sync_repos(conn, cfg.repos, full).unresolved == 1
            assert _breakdown(store.warnings(conn, ["web"], 1), 1) == [
                f"Source 1 tsx unresolved=1 ({reason})"
            ]
        conn.execute("UPDATE code_nodes SET attrs=json_remove(attrs,'$.reason') WHERE kind='unresolved'")
        assert "unknown" in str(_breakdown(store.warnings(conn, ["web"], 1), 1))


def test_alias_origin_and_config(tmp_path: Path) -> None:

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
            assert sync.sync_repos(conn, cfg.repos, full).unresolved == 0
            assert db.meta(conn, "source:aliases") == '[["web","barrel.ts","no local target"]]'
        (web / "app").mkdir()
        config = web / "app/tsconfig.json"
        config.symlink_to(web / "tsconfig.json")
        (web / "app/view.tsx").write_text("import {useState} from 'react';function View(){useState()}")
        for parent in ("", '"pkg"', '["./other"]', '"./missing"'):
            if parent:
                if config.is_symlink():
                    config.unlink()
                config.write_text('{"extends":' + parent + "}")
            assert sync.sync_repos(conn, cfg.repos).unresolved == 0
            assert (
                "unsupported project config"
                in conn.execute(
                    "SELECT attrs FROM code_nodes WHERE rel_path='app/view.tsx' AND name='View'"
                ).fetchone()[0]
            )


@pytest.mark.parametrize("use_git", [False, True])
def test_dependency_boundary(tmp_path: Path, use_git: bool) -> None:
    from dokimos.surface.map_report import _breakdown
    from sample_code import fixture_git

    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    if use_git:
        fixture_git(web, "add", "routes.tsx")
    (web / "routes.tsx").write_text("""import {cfg} from './options'
import {badge} from './badge'
import {decorate} from 'demo-kit'
import {Button} from 'ui/Button'
function View(){return [cfg,cfg,badge(),decorate(),<Button/>]}""")
    (web / "options.js").write_text("Object.assign(exports,{cfg:2})")
    (web / "widget.tsx").write_text("export function Button(){return null}")
    (web / "jsconfig.json").write_text('{"compilerOptions":{"paths":{"ui/*":["missing/*"]}}}')
    for name, export in (
        ("named", "export {Button} from 'demo-kit'"),
        ("star", "export * from 'demo-kit'"),
        ("mixed", "export * from './widget'; export * from 'demo-kit'"),
    ):
        (web / f"{name}.ts").write_text(export)
        (web / f"{name}View.tsx").write_text(
            f"import {{Button}} from './{name}'; function Show(){{return <Button/>}}"
        )

    with closing(db.connect(tmp_path / "state.db")) as conn:

        def compare() -> list[str]:
            def state(full: bool) -> tuple[object, ...]:
                sync.sync_repos(conn, cfg.repos[:1], full)
                return (
                    list(conn.execute("SELECT rel_path FROM indexed_files ORDER BY 1")),
                    list(
                        conn.execute("""SELECT rel_path,name,json_extract(attrs,'$.reason')
                        FROM code_nodes WHERE kind='unresolved' ORDER BY 1,2""")
                    ),
                    db.meta(conn, "source:aliases"),
                    list(
                        conn.execute("""SELECT a.rel_path,a.kind,a.name,e.kind,b.rel_path,b.kind,b.name
                        FROM code_edges e JOIN code_nodes a ON a.node_id=e.src
                        JOIN code_nodes b ON b.node_id=e.dst ORDER BY 1,2,3,4,5,6,7""")
                    ),
                )

            assert state(False) == state(True)
            return _breakdown(store.warnings(conn, ["web"], 1), 1)

        expected = compare()
        assert expected == [
            "Source 1 tsx alias=1 (no local target)",
            "Source 1 tsx unresolved=3 (external re-export)",
            "Source 1 tsx unresolved=1 (no local target)",
            "Source 1 tsx unresolved=1 (unknown)",
        ]
        package = web / "node_modules/demo-kit/index.js"
        package.parent.mkdir(parents=True)
        package.write_text("export function decorate(){}; export function Button(){}")
        if use_git:
            fixture_git(web, "add", "-f", "node_modules/demo-kit/index.js")
        assert compare() == expected
        assert not conn.execute("SELECT 1 FROM indexed_files WHERE rel_path LIKE 'node_modules/%'").fetchone()
        package.unlink()
        assert compare() == expected
        badge = web / "badge.js"
        badge.write_text("export function badge(){return 1}")
        assert compare() == [expected[0], expected[1], expected[3]]
        badge.unlink()
        assert compare() == expected
        (web / "jsconfig.json").write_text('{"compilerOptions":{"paths":{"ui/Button":["widget"]}}}')
        assert compare() == expected[1:]


def test_history_reuse_and_failures(tmp_path: Path) -> None:
    from unittest.mock import MagicMock

    from dokimos.surface.map_report import _history_line

    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    # Both render paths reach Badge.tsx, including two definitions in the same file.
    (web / "Orders.tsx").write_text("""import {StatusBadge} from './Badge'
        import {Panel} from './Panel'
        export function Orders(){return <><StatusBadge/><Panel/></>}""")
    (web / "Panel.tsx").write_text("""import {StatusBadge, Note} from './Badge'
        export function Panel(){return <><StatusBadge/><Note/></>}""")
    with (web / "Badge.tsx").open("a") as f:
        f.write("\nexport function Note(){return null}")
    (web / "alternative.tsx").write_text("""function Alternate(){return null}
        const route=<Route path="/orders" element={<Alternate/>}/>""")
    logs: dict[str, str | None] = {"web": "Orders.tsx\0Badge.tsx\0", "api": "", "specs": ""}

    def git(root: Path, *args: str) -> str | None:
        if args[0] == "log":
            assert "--since=30 days ago" in args
            return logs[root.name]
        return None

    calls = MagicMock(side_effect=git)
    env = store.WorkspaceEnv(now_ns=lambda: 1700000000123_000_000)

    with closing(db.connect(tmp_path / "state.db")) as conn:

        def run_sync(repos: object = cfg.repos, full: bool = False) -> store.SyncResult:
            return sync.sync_repos(conn, repos, full, run_git=calls, env=env)  # type: ignore[arg-type]  # MagicMock stands in for the Git runner

        def line() -> str:
            return _history_line(store.history_status(conn))

        def count() -> int:
            return int(
                conn.execute("SELECT churn_30d FROM pages WHERE route_pattern='/orders'").fetchone()[0]
            )

        def warm() -> None:
            before = conn.total_changes
            calls.reset_mock()
            stats = run_sync()
            assert not stats.parsed and stats.reused == stats.files
            assert not stats.history_refreshed and conn.total_changes == before
            assert all(call.args[1] != "log" for call in calls.call_args_list)

        for full in (False, True):
            assert run_sync(full=full).history_refreshed
            assert count() == 2
            assert line().endswith("available")
        parents = {
            row[0]
            for row in conn.execute("""SELECT a.name FROM code_edges e
            JOIN code_nodes a ON e.src=a.node_id JOIN code_nodes b ON e.dst=b.node_id
            WHERE b.name='StatusBadge' AND e.kind='render'""")
        }
        assert {"Panel", "Orders"} <= parents
        logs["web"] = "Badge.tsx\0"
        warm()
        assert line().endswith("available")
        assert count() == 2
        run_sync(full=True)
        assert count() == 1
        assert conn.execute("SELECT churn_30d FROM pages WHERE route_pattern='/invoices'").fetchone()[0] == 1
        # The busier starting point wins for the same route, without summing both.
        logs["web"] = "Badge.tsx\0alternative.tsx\0alternative.tsx\0"
        run_sync(full=True)
        assert count() == 2
        logs["web"] = "Badge.tsx\0"
        logs["api"] = None
        run_sync(full=True)
        assert "partial" in line() and count() == 1
        logs = dict.fromkeys(logs)
        run_sync(full=True)
        warm()
        assert "unavailable" in line() and "map sync --full" in line()
        assert count() == 0
        logs = dict.fromkeys(logs, "")
        logs["web"] = "\0"
        run_sync(full=True)
        assert line().endswith("empty")
        run_sync(())
        assert "no sources" in line()


def test_constructed_store_imports(tmp_path: Path) -> None:
    from dokimos.surface.map_report import _breakdown

    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    (web / "tsconfig.json").write_text('{"compilerOptions":{"allowJs":true}}')
    (web / "routes.tsx").write_text("")
    (web / "Other.ts").write_text("export class MainStore {}")
    main_store = web / "MainStore.ts"
    declaration = "export class MainStore {} export type {MainStore}; "
    source = declaration + "export default new MainStore();"
    main_store.write_text(source)
    folder = web / "app/views"
    folder.mkdir(parents=True)
    for name in ("First", "Second", "Unused"):
        body = "" if name == "Unused" else f"export function {name}(){{return [store.x,store.x]}}"
        (folder / f"{name}.js").write_text("import store from '../../MainStore';" + body)

    with closing(db.connect(tmp_path / "store.db")) as conn:

        def links() -> list[tuple[str, str, str, str]]:
            return [
                tuple(row)
                for row in conn.execute("""SELECT a.name,e.kind,b.rel_path,b.name
                FROM code_edges e JOIN code_nodes a ON a.node_id=e.src JOIN code_nodes b ON b.node_id=e.dst
                WHERE a.rel_path LIKE 'app/views/%' ORDER BY a.name""")
            ]

        for full in (False, False, True):
            assert sync.sync_repos(conn, cfg.repos, full).unresolved == 0
            assert links() == [(n, "import", "MainStore.ts", "MainStore") for n in ("First", "Second")]
        for unsupported in (
            "import {MainStore} from './Other'; export default new MainStore()",
            declaration + "export default new registry.MainStore()",
            declaration + "export default new (getStore())()",
            source + " export default MainStore",
            source + " class MainStore {}",
        ):
            main_store.write_text(unsupported)
            assert sync.sync_repos(conn, cfg.repos).unresolved == 2
            assert _breakdown(store.warnings(conn, ["web"], 1), 1) == [
                "Source 1 js unresolved=2 (constructed default export unsupported)"
            ]
            assert not links()
        main_store.write_text(source)
        assert sync.sync_repos(conn, cfg.repos).unresolved == 0
        db.put(conn, "knowledge:revision", "9")
        stats = sync.sync_repos(conn, cfg.repos)
        assert stats.parsed == stats.files - stats.test_files
        assert stats.unresolved == 0 and len(links()) == 2
        (folder / "First.js").write_text(
            "import store from '../../MainStore'; import {x} from './absent';"
            "function First(){return [store,x]}"
        )
        assert sync.sync_repos(conn, cfg.repos).unresolved == 1 and len(links()) == 2
        assert sync.sync_repos(conn, cfg.repos).parsed == 0
        (web / "forward.ts").write_text("export {default as Store} from './MainStore'")
        (folder / "First.js").write_text(
            "import {Store} from '../../forward'; function First(){return <Store/>}"
        )
        sync.sync_repos(conn, cfg.repos)
        assert all(kind == "import" for _, kind, _, _ in links())
        assert ("First", "import", "MainStore.ts", "MainStore") in links()


def test_generated_enum_alias_counts(tmp_path: Path) -> None:
    from sample_code import command, fixture_git

    workspace(tmp_path)
    web = tmp_path / "web"
    (web / "routes.tsx").write_text("")
    (web / "tsconfig.json").write_text('{"extends":"./tsconfig.base.json"}')
    (web / "tsconfig.base.json").write_text(
        '{"compilerOptions":{"paths":{"@app/types":["./generated/types.ts"],"ui/*":["missing/*"]}}}'
    )
    (web / "generated").mkdir()
    (web / "generated/types.ts").write_text("export enum State { Ready }")
    (web / "view.tsx").write_text(
        "import {State} from '@app/types'; export function View(){return State.Ready}"
    )
    ignore = web / ".gitignore"
    ignore.write_text("generated/\n")
    fixture_git(web, "status", "--short")
    for args in ((), ("--full",)):
        assert "unresolved=0 alias=0 warnings=0" in command(tmp_path, "map", "sync", *args)
        assert "alias=" not in command(tmp_path, "context", "/view")
        files = command(
            tmp_path, "map", "unresolved", "--source", "1", "--files", "--reason", "target excluded"
        )
        assert "tsx alias=1 (target excluded) view.tsx" in files and "ignored" in files
    generated = web / "generated/types.ts"
    moved = generated.rename(web / "generated/other.ts")
    assert "alias=1 (no local target)" in command(tmp_path, "map", "sync")
    generated.symlink_to(moved)
    assert "alias=1 (no local target)" in command(tmp_path, "map", "sync")
    generated.unlink()
    moved.rename(generated)
    note = "Note: Source 1 excluded target @app/types (1 import, not indexed)."
    assert note in command(tmp_path, "map", "sync")
    (web / "missing.ts").write_text("import {f} from './absent'; function run(){return f()}")
    assert "unresolved=1 alias=0 warnings=1" in command(tmp_path, "map", "sync")
    ignore.write_text("")
    for args in ((), ("--full",)):
        assert "unresolved=1 alias=0 warnings=1" in command(tmp_path, "map", "sync", *args)
        with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
            assert [
                tuple(r)
                for r in conn.execute("""SELECT e.kind,b.kind,b.rel_path FROM code_edges e
                JOIN code_nodes a ON a.node_id=e.src JOIN code_nodes b ON b.node_id=e.dst
                WHERE a.name='View'""")
            ] == [("import", "ts_enum", "generated/types.ts")]


def test_excluded_target_notes(tmp_path: Path) -> None:
    from sample_code import command, fixture_git

    workspace(tmp_path)
    web = tmp_path / "web"
    (web / "routes.tsx").write_text("")
    (web / "tsconfig.json").write_text('{"compilerOptions":{"paths":{"@gen-a/*":["./generated/*.ts"]}}}')
    (web / "generated").mkdir()
    (web / ".gitignore").write_text("generated/\n")
    fixture_git(web, "status", "--short")

    def importer(name: str, module: str, imported: str) -> None:
        (web / "generated" / f"{module}.ts").write_text("export const value = 1")
        (web / name).write_text(
            f"import {{{imported}}} from '@gen-a/{module}'; export function use(){{return {imported}()}}"
        )

    # A private imported name must not hide its safe module.
    for name, imported in (("a.ts", "load"), ("b.ts", "save"), ("c.ts", "row123456")):
        importer(name, "client", imported)
    for args in ((), ("--full",)):
        out = command(tmp_path, "map", "sync", *args)
        assert "unresolved=0 alias=0 warnings=0" in out and "(target excluded)" not in out
        assert "Note: Source 1 excluded target @gen-a/client (3 imports, not indexed)." in out
    lookup = ("map", "unresolved", "--source", "1", "--files", "--details", "--reason", "target excluded")
    details = command(tmp_path, *lookup)
    assert "a.ts -> @gen-a/client#load" in details and "b.ts -> @gen-a/client#save" in details
    assert "c.ts -> [withheld]" in details

    for name in ("m1", "m2", "m3"):
        importer(f"{name}.ts", name, "load")
    importer("p.ts", "row123456", "load")
    out = command(tmp_path, "map", "sync")
    assert out.count("excluded target ") == 5 and "more excluded" not in out
    assert "excluded target [withheld] (1 import, not indexed)" in out and "row123456" not in out
    for name in ("m4", "m5"):
        importer(f"{name}.ts", name, "load")
    out = command(tmp_path, "map", "sync")
    assert out.count("excluded target ") == 5 and "@gen-a/client (3 imports" in out
    assert "Note: Source 1 has 2 more excluded targets." in out


@pytest.mark.parametrize(
    ("mapping", "module", "file", "excluded"),
    [
        ("./generated/*", "client", "generated/client.ts", True),
        ("./generated/*", "client", "generated/client.jsx", True),
        ("./generated/*", "client", "generated/client/index.tsx", True),
        ("./generated/*", "client.gen", "generated/client.gen.ts", True),
        ("./generated/*.js", "client", "generated/client.ts", True),
        ("./generated/*", "client", "generated/client.json", False),
        ("./generated/*", "data.json", "generated/data.json", False),
        ("./node_modules/*", "client", "node_modules/client.ts", False),
    ],
)
def test_excluded_target_without_extension(
    tmp_path: Path, mapping: str, module: str, file: str, excluded: bool
) -> None:
    from sample_code import command, fixture_git

    workspace(tmp_path)
    web = tmp_path / "web"
    (web / "routes.tsx").write_text("")
    (web / "tsconfig.json").write_text('{"compilerOptions":{"paths":{"@gen/*":["' + mapping + '"]}}}')
    (web / "a.ts").write_text(f"import {{v}} from '@gen/{module}'; export function use(){{return v()}}")
    (web / ".gitignore").write_text("generated/\n")
    fixture_git(web, "status", "--short")
    target = web / file
    target.parent.mkdir(parents=True)
    note = f"Note: Source 1 excluded target @gen/{module} (1 import, not indexed)."
    missing = "unresolved=0 alias=1 warnings=1"

    out = command(tmp_path, "map", "sync")
    assert missing in out and "alias=1 (no local target)" in out and note not in out
    # Adding or removing only the unindexed file updates the next sync.
    target.write_text("export const v = 1")
    out = command(tmp_path, "map", "sync")
    assert (note in out) == excluded and (missing in out) != excluded
    moved = target.rename(web / "generated.txt")
    assert missing in command(tmp_path, "map", "sync")
    target.symlink_to(moved)
    assert missing in command(tmp_path, "map", "sync")


def test_excluded_target_checks_are_bounded_and_skip_the_catch_all() -> None:
    from dokimos.codemap import ts

    config = b'{"compilerOptions":{"paths":{"@gen/*":["./generated/*"],"*":["./vendor/*"]}}}'
    source = "import {v} from '@gen/client'; import {w} from 'package'; export const x = [v, w]"
    files = {f"src/d{i}/a.ts": source for i in range(20)}
    checked: list[str] = []

    def absent(path: str) -> bool:
        checked.append(path)
        return False

    inputs = ts.RepoInputs(files.__getitem__, {"tsconfig.json": config}, excluded=absent)
    result = ts.analyze_repo(files, (), {}, inputs)
    assert all(list(mod.errors.values()) == ["no local target"] for mod in result.interfaces.values())
    # One set of checks serves every importing folder, in the order indexed names are listed.
    assert checked == [
        "generated/client.ts",
        "generated/client.tsx",
        "generated/client.js",
        "generated/client.jsx",
        "generated/client/index.ts",
        "generated/client/index.tsx",
        "generated/client/index.js",
        "generated/client/index.jsx",
    ]


def test_map_from_build_without_extension_checks_is_rebuilt(tmp_path: Path) -> None:
    from dokimos.core.config import Repo

    web = tmp_path / "web"
    web.mkdir()
    (web / "a.ts").write_text("export function use(){return 1}")
    repos = (Repo("web", str(web), "frontend"),)
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync.sync_repos(conn, repos)
        assert sync.sync_repos(conn, repos).parsed == 0
        # Revision 14 saved extensionless excluded targets as missing.
        db.put(conn, "knowledge:revision", "14")
        assert sync.sync_repos(conn, repos).parsed == 1


@pytest.mark.parametrize("use_git", [False, True])
def test_build_folder_note(tmp_path: Path, use_git: bool) -> None:
    from sample_code import command, fixture_git

    workspace(tmp_path)
    web = (tmp_path / "web").rename(tmp_path / "unused").with_name("web")

    def add(*names: str) -> None:
        for name in names:
            (web / name).parent.mkdir(parents=True, exist_ok=True)
            (web / name).write_text("export const value = 1")

    def sync_map() -> str:
        if use_git:
            fixture_git(web, "add", "--all")
        out = command(tmp_path, "map", "sync", "--full")
        assert "Source 1 files=1 " in out and "Gap: Source 1" not in out and "not indexed" not in out
        return out

    add("src/app.ts", "node_modules/kit/dist/index.js", "src/node_modules/kit.ts")
    assert "build folders" not in sync_map()
    add("src/build/a.ts", "src/dist/b.ts", "lib/build/c.ts", "src/bin/d.ts")
    add("src/build/logo.png", "src/build/data.json", "src/build/a.js.map", "src/bin/Model.g.cs")
    add("src/dist/node_modules/kit.ts", "src/build/row123456.spec.ts")
    (web / "src/build/link.ts").symlink_to(web / "src/app.ts")
    (web / "src/build/loop").symlink_to(web / "src")
    (web / "obj").symlink_to(web / "src/build")
    assert "Note: Source 1 skipped in build folders=4." in sync_map().splitlines()
    (web / "src/bin/d.ts").unlink()
    assert "Note: Source 1 skipped in build folders=3." in command(tmp_path, "map", "sync")


@pytest.mark.parametrize("use_git", [False, True])
def test_build_folder_count_is_bounded(tmp_path: Path, use_git: bool) -> None:
    from sample_code import command, fixture_git

    workspace(tmp_path)
    folder = tmp_path / "web/dist"
    folder.mkdir()
    for index in range(10_001):
        (folder / f"{index}.ts").touch()
    if use_git:
        fixture_git(tmp_path / "web", "status", "--short")
    assert "Note: Source 1 skipped in build folders=10000 (partial count)." in command(
        tmp_path, "map", "sync"
    )


@pytest.mark.parametrize("use_git", [False, True])
def test_unreadable_build_folder_does_not_stop_sync(tmp_path: Path, use_git: bool) -> None:
    from sample_code import command, fixture_git

    workspace(tmp_path)
    folder = tmp_path / "web/build"
    folder.mkdir()
    (folder / "a.ts").touch()
    if use_git:
        fixture_git(tmp_path / "web", "add", "--all")
    folder.chmod(0)
    try:
        out = command(tmp_path, "map", "sync")
    finally:
        folder.chmod(0o700)
    assert "Note: Source 1 skipped in build folders=0 (partial count)." in out


def test_ts_analyze_repo_single_parse_and_warm_invalidation() -> None:
    from ast_grep_py import SgRoot

    from dokimos.codemap import ts

    files = {
        "src/app.tsx": (
            "import { Panel } from '@ui/panel';\n"
            "import { useOrdersQuery } from './hooks';\n"
            "import { loop } from './a';\n"
            "export function App() { useOrdersQuery(); return <Panel x={loop} />; }\n"
        ),
        "src/panel.tsx": "export function Panel() { return <div />; }\n",
        "src/hooks.ts": "export function useOrdersQuery() { return 1; }\n",
        "src/a.ts": "export { loop } from './b';\n",
        "src/b.ts": "export { loop } from './a';\n",
    }
    configs = {"tsconfig.json": b'{"compilerOptions":{"paths":{"@ui/*":["./src/*"]}}}'}
    with patch("dokimos.codemap.ts.SgRoot", wraps=SgRoot) as parse:
        inputs = ts.RepoInputs(files.__getitem__, configs)
        cold = ts.analyze_repo(files, (), {}, inputs)
        assert parse.call_count == len(files)
        assert not cold.reused and set(cold.symbols) == set(files)
        app = next(s for s in cold.symbols["src/app.tsx"] if s.name == "App")
        assert ("render", "./panel.tsx#Panel") in app.refs
        assert cold.interfaces["src/app.tsx"].errors.get("./a#loop") == "export cycle"

        # Warm call with zero changed files reuses every file without reparsing.
        parse.reset_mock()
        warm = ts.analyze_repo((), files, cold.interfaces, inputs)
        assert parse.call_count == 0 and warm.reused == set(files) and not warm.symbols

        # Breaking an imported use* hook re-extracts unchanged src/app.tsx via its binding signature.
        parse.reset_mock()
        updated = dict(files)
        updated["src/hooks.ts"] = "export const other = 1;\n"
        changed = ts.analyze_repo(
            {"src/hooks.ts": updated["src/hooks.ts"]},
            [p for p in files if p != "src/hooks.ts"],
            warm.interfaces,
            ts.RepoInputs(updated.__getitem__, configs),
        )
        assert "src/app.tsx" in changed.symbols and "src/panel.tsx" in changed.reused
        assert parse.call_count == 2  # src/hooks.ts (changed) + src/app.tsx (binding invalidated)


def test_store_refresh_error_and_duplicate_symbol_merge(tmp_path: Path) -> None:
    import msgspec

    from dokimos.core.models import Symbol

    cfg = workspace(tmp_path)
    (tmp_path / "web/dup.tsx").write_text(
        "import {useQuery} from '@apollo/client'\n"
        "export function Dup(){useQuery(ok ? Q1 : Q2); return <span/>}\n"
        "export function Dup(){useQuery(ok ? Q1 : Q2); return <div/>}\n"
    )
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        sync.sync_repos(conn, cfg.repos)
        raw = conn.execute("SELECT attrs FROM code_nodes WHERE rel_path='dup.tsx' AND name='Dup'").fetchone()
        assert raw is not None
        merged = msgspec.json.decode(raw[0], type=Symbol)
        assert merged.ambiguous
        assert merged.issues == ["computed operation document"]
        db.put(conn, "knowledge:revision", "0")
        with pytest.raises(store.MapRefreshRequired) as exc_info:
            store.check_workspace(conn, cfg)
        assert isinstance(exc_info.value, ValueError)


def test_dynamic_imports_and_parenthesized_gql(tmp_path: Path) -> None:
    from dokimos.core.config import Repo

    web = tmp_path / "web"
    (web / "src/utils").mkdir(parents=True)
    (web / "tsconfig.json").write_text('{"compilerOptions": {"paths": {"@/*": ["src/*"]}}}')
    (web / "src/utils/heavy.ts").write_text("export function runHeavy() { return 42; }\n")
    (web / "src/other.ts").write_text("export function heavy() { return 99; }\n")
    (web / "src/App.tsx").write_text("""
import { gql, useQuery } from "@apollo/client";
export const GET_ONE = gql(`query GetOne { one { id } }`);
export const GET_TWO = gql("query GetTwo { two { id } }");
export async function App() {
    useQuery(GET_ONE);
    useQuery(GET_TWO);
    await import("@/utils/heavy");
    await import("./utils/heavy");
    return null;
}
""")
    with closing(db.connect(tmp_path / "state.db")) as conn:
        stats = sync.sync_repos(conn, (Repo("web", str(web), "frontend"),))
        assert stats.warnings == 0 and stats.unresolved == 0 and stats.alias == 0
        ops = {r[0] for r in conn.execute("SELECT name FROM code_nodes WHERE kind='operation'")}
        assert ops == {"GetOne", "GetTwo"}
        bad_edges = conn.execute(
            """SELECT 1 FROM code_edges e JOIN code_nodes d ON d.node_id=e.dst
               WHERE d.rel_path='src/other.ts'"""
        ).fetchall()
        assert not bad_edges


def test_behavior_prefix_cache_and_object_rules() -> None:
    from dokimos.codemap import ts

    source = """
    export function Form({ state, ok }) {
      const cfg = { required: true, hint: 'use id="fake"' };
      if (state.blocked) return null;
      if (!ok) { throw new Error("nope"); }
      return (
        <div>
          <input name="email" required />
          <Badge />
          <Footer />
        </div>
      );
    }
    """
    symbols = ts.extract_source(source)
    form = next(s for s in symbols if s.name == "Form")
    assert form.rules == [("email", "required", "")]
    renders = {e.subject: e.when for e in form.effects if e.action == "renders"}
    assert renders["Badge"] == "!(!ok) && !(state.blocked)"
    assert renders["Footer"] == "!(!ok) && !(state.blocked)"


def test_barrel_resolution_cache_and_sqlite_indexes(tmp_path: Path) -> None:
    from dokimos.codemap import ts
    from dokimos.core.config import Repo

    web = tmp_path / "web"
    (web / "src/shared").mkdir(parents=True)
    (web / "src/pages").mkdir(parents=True)
    (web / "tsconfig.json").write_text('{"compilerOptions":{"paths":{"@shared":["./src/shared/index.ts"]}}}')
    (web / "src/shared/a.ts").write_text("export function A() { return null; }\n")
    (web / "src/shared/b.ts").write_text("export function B() { return null; }\n")
    (web / "src/shared/index.ts").write_text("export * from './a';\nexport * from './b';\n")
    for i in range(5):
        (web / f"src/pages/P{i}.tsx").write_text(
            f"import {{ B }} from '@shared';\nexport function P{i}() {{ return <B />; }}\n"
        )

    sources = {p.relative_to(web).as_posix(): p.read_text() for p in web.rglob("*.ts*")}
    configs = {"tsconfig.json": (web / "tsconfig.json").read_bytes()}
    extracted = ts.analyze_repo(sources, (), {}, ts.RepoInputs(sources.__getitem__, configs))
    assert not any(mod.errors for mod in extracted.interfaces.values())

    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync.sync_repos(conn, (Repo("web", str(web), "frontend"),))
        plan_kind = " ".join(
            r[3] for r in conn.execute("EXPLAIN QUERY PLAN SELECT node_id FROM code_nodes WHERE kind='api'")
        )
        plan_pn = " ".join(
            r[3] for r in conn.execute("EXPLAIN QUERY PLAN SELECT page_id FROM page_nodes WHERE node_id=1")
        )
        assert "nodes_kind" in plan_kind and "page_nodes_node" in plan_pn


def test_workspace_env_and_sync_summary_seams(tmp_path: Path) -> None:
    from dokimos.core.config import load_config
    from test_knowledge import declaration, signals

    signals(tmp_path)
    record = declaration(tmp_path)
    cfg = load_config(tmp_path / ".dokimos/config.toml")
    approved: set[str] = set()
    env = store.WorkspaceEnv(
        workspace_dir=tmp_path / "virtual-root",
        read_grants=lambda: set(approved),
        now_ns=lambda: 1700000000123_000_000,
    )
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        sync.sync_repos(conn, cfg.repos, knowledge=cfg.knowledge, env=env)
        digest = store.propose_evidence(conn, cfg, record, env=env)
        approved.add(digest)
        sync.sync_repos(conn, cfg.repos, knowledge=cfg.knowledge, env=env)
        granted = explain(conn, cfg, "/signals", budget=Budget(clock=still, env=env))
        assert "expected [R1 Site/Viewer]" in granted and "Evidence withheld" not in granted
        revoked = store.WorkspaceEnv(workspace_dir=tmp_path / "virtual-root", read_grants=set)
        withheld = explain(conn, cfg, "/signals", budget=Budget(clock=still, env=revoked))
        assert "[R1" not in withheld and "Gap: Evidence withheld. Check declarations." in withheld
        summary = store.sync_summary(conn, cfg)
        assert len(summary.repo_counts) == len(cfg.repos)
        assert summary.repo_counts[0][0] > 0 and summary.repo_counts[0][1] > 0
        assert summary.history.saved_ms == 1700000000123


def test_local_kinds_and_full_fts_rebuild_integrity(tmp_path: Path) -> None:
    import sqlite3

    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    for i in range(6):
        (web / f"Widget{i}.tsx").write_text(
            f"export function Widget{i}({{ready}}) {{\n"
            "  if (!ready) return null;\n"
            "  const flag = useFeatureFlag('beta');\n"
            "  const saved = localStorage.getItem('prefs');\n"
            "  const tab = searchParams.get('tab');\n"
            "  function handleClick() { return flag || saved || tab; }\n"
            "  return <button onClick={handleClick} />;\n"
            "}\n"
        )
    db_path = tmp_path / ".dokimos/state.db"
    with closing(db.connect(db_path)) as conn:
        sync.sync_repos(conn, cfg.repos)
        before_triggers = conn.execute(
            "SELECT name, sql FROM sqlite_schema WHERE type='trigger' AND tbl_name='code_nodes' ORDER BY name"
        ).fetchall()
        cross = conn.execute(
            """SELECT count(*) FROM code_edges e
               JOIN code_nodes s ON s.node_id=e.src JOIN code_nodes d ON d.node_id=e.dst
               WHERE e.kind IN ('guard','flag','storage_key','query_param','inner','event')
                 AND s.rel_path LIKE 'Widget%.tsx' AND s.rel_path != d.rel_path"""
        ).fetchone()[0]
        assert cross == 0
        # Incremental sync must execute zero trigger DDL statements.
        ddl_ops: list[int] = []

        def auth(action: int, *_args: object) -> int:
            if action in {sqlite3.SQLITE_CREATE_TRIGGER, sqlite3.SQLITE_DROP_TRIGGER}:
                ddl_ops.append(action)
            return sqlite3.SQLITE_OK

        (web / "Widget0.tsx").write_text(
            "export function Widget0({ready}) {\n"
            "  if (!ready) return null;\n"
            "  function handleClick() { return 2; }\n"
            "  return <button onClick={handleClick} />;\n"
            "}\n"
        )
        conn.set_authorizer(auth)
        try:
            sync.sync_repos(conn, cfg.repos, full=False)
        finally:
            conn.set_authorizer(None)
        assert not ddl_ops

        # Full sync pauses triggers, rebuilds FTS cleanly, restores identical trigger SQL,
        # and keeps concurrent snapshots valid.
        with db.snapshot(db_path, seconds=2.0) as reader:
            assert reader.execute("SELECT count(*) FROM code_nodes").fetchone()[0] > 0
            sync.sync_repos(conn, cfg.repos, full=True)
            assert reader.execute("SELECT count(*) FROM code_nodes").fetchone()[0] > 0
        after_triggers = conn.execute(
            "SELECT name, sql FROM sqlite_schema WHERE type='trigger' AND tbl_name='code_nodes' ORDER BY name"
        ).fetchall()
        assert after_triggers == before_triggers
        conn.execute("INSERT INTO code_fts(code_fts) VALUES('integrity-check')")
        db.validate_map(conn)
        plan_name = " ".join(
            r[3]
            for r in conn.execute(
                "EXPLAIN QUERY PLAN SELECT node_id FROM code_nodes WHERE name='Widget0' COLLATE NOCASE"
            )
        )
        plan_path = " ".join(
            r[3]
            for r in conn.execute(
                "EXPLAIN QUERY PLAN SELECT node_id FROM code_nodes WHERE rel_path='Widget0.tsx'"
            )
        )
        assert "nodes_name_ci" in plan_name and "nodes_rel_path" in plan_path


def test_single_pass_jsx_expr_binding_and_ast_cache_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    from ast_grep_py import SgRoot

    from dokimos.codemap import ts

    source = (
        "export function Items({ flags, selected }) {\n"
        "  return <div>{flags.show && selected && <DetailsPanel />}</div>;\n"
        "}\n"
    )
    symbols = ts.extract_source(source)
    items = next(s for s in symbols if s.name == "Items")
    render = next(e for e in items.effects if e.action == "renders" and e.subject == "DetailsPanel")
    assert render.binding == "DetailsPanel" and render.when == "(flags.show && selected)"

    files = {
        "src/a.tsx": "import { B } from './b';\nexport function A() { return <B />; }\n",
        "src/b.tsx": "export function B() { return <span />; }\n",
    }
    inputs = ts.RepoInputs(files.__getitem__)
    full_cached = ts.analyze_repo(files, (), {}, inputs)
    monkeypatch.setattr(ts, "_MAX_AST_CACHE_BYTES", 1)
    with patch("dokimos.codemap.ts.SgRoot", wraps=SgRoot) as parse:
        capped = ts.analyze_repo(files, (), {}, inputs)
    assert parse.call_count == len(files) * 2
    assert capped == full_cached


def test_warm_reuse_body_edit_and_compiled_globs(tmp_path: Path) -> None:
    import fnmatch
    import json

    from dokimos.codemap import ts
    from dokimos.core.config import Repo
    from sample_code import fixture_git

    web = tmp_path / "web"
    (web / "src").mkdir(parents=True)
    (web / "generated").mkdir()
    (web / ".gitignore").write_text("generated/\n")
    (web / "tsconfig.json").write_text('{"compilerOptions":{"paths":{"@gen/x":["./generated/x.ts"]}}}')
    (web / "src/A.tsx").write_text("import { X } from '@gen/x';\nexport function A() { return X; }\n")
    (web / "src/B.tsx").write_text("export function B() { return 1; }\n")
    (web / "src/C.tsx").write_text("export function C() { return 2; }\n")
    fixture_git(web, "init")
    fixture_git(web, "add", ".gitignore", "tsconfig.json", "src")

    repos = (Repo("web", str(web), "frontend"),)
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync.sync_repos(conn, repos)
        # Unchanged reuse sync skips analyze_repo completely.
        with patch.object(ts, "analyze_repo", wraps=ts.analyze_repo) as analyze:
            reused = sync.sync_repos(conn, repos)
        assert reused.parsed == 0 and reused.reused == 3 and analyze.call_count == 0

        # Excluded file appearing on an otherwise 0-change sync triggers probe invalidation.
        (web / "generated/x.ts").write_text("export const X = 1;\n")
        with patch.object(ts, "analyze_repo", wraps=ts.analyze_repo) as analyze:
            invalidated = sync.sync_repos(conn, repos)
        assert analyze.call_count == 1 and invalidated.alias == 0
        assert [w.reason for w in store.warnings(conn, ["web"])] == ["target excluded"]

        # Body-only edit parses only the edited file.
        (web / "src/B.tsx").write_text("export function B() { return 42; }\n")
        edited = sync.sync_repos(conn, repos)
        assert edited.parsed == 1 and edited.reused == 2

    # A tsconfig include glob owns the same files as a reference NFA across **, *, ?, [...] patterns.
    # Only files the tsconfig owns resolve its path alias.
    def nfa_matches(pattern: str, path: str) -> bool:
        if pattern == "." or path.startswith(pattern + "/"):
            return True
        parts = path.split("/")
        positions = {0}
        for part in pattern.split("/"):
            if not positions:
                return False
            if part == "**":
                positions = set(range(min(positions), len(parts) + 1))
            else:
                positions = {
                    i + 1 for i in positions if i < len(parts) and fnmatch.fnmatchcase(parts[i], part)
                }
        return len(parts) in positions

    patterns = [
        ".",
        "src",
        "**",
        "**/*.tsx",
        "src/**",
        "src/**/*.ts",
        "a/**/b/**/c.ts",
        "src/[a-z]?/*.ts",
        "src/[!0-9]*.tsx",
        "**/[ab]/**",
    ]
    paths = [
        "App.tsx",
        # An extensionless file named like the folder checks a pattern that matches a path exactly.
        "src",
        "src/App.tsx",
        "src/a1/foo.ts",
        "src/9bad.tsx",
        "src/x/y/z.ts",
        "a/b/c.ts",
        "a/x/b/y/z/c.ts",
        "a/b/d.ts",
        "x/a/y.ts",
        "src2/App.tsx",
    ]
    files = {p: "import { T } from '@t';\nexport function F() { return <T />; }\n" for p in paths}
    files["zz/t.tsx"] = "export function T() { return null; }\n"
    for pat in patterns:
        config = {"include": [pat, "zz/t.tsx"], "compilerOptions": {"paths": {"@t": ["./zz/t.tsx"]}}}
        configs = {"tsconfig.json": json.dumps(config).encode()}
        extracted = ts.analyze_repo(files, (), {}, ts.RepoInputs(files.__getitem__, configs))
        for p in paths:
            assert bool(extracted.interfaces[p].aliases) == nfa_matches(pat, p), (pat, p)


def test_stat_gated_sync_racy_window_and_scandir(tmp_path: Path) -> None:
    import os
    import time

    from blake3 import blake3

    from dokimos.core.config import Repo

    web = tmp_path / "web"
    (web / "src").mkdir(parents=True)
    (web / "node_modules").mkdir()
    (web / "node_modules/ignored.ts").write_text("export const Ignored = 1;\n")
    (web / "src/A.tsx").write_text("export function A() { return 1; }\n")
    (web / "src/B.tsx").write_text("export function B() { return 2; }\n")
    (web / "src/link.ts").symlink_to(web / "src/A.tsx")
    ext_dir = tmp_path / "ext"
    ext_dir.mkdir()
    (ext_dir / "Outside.ts").write_text("export const Outside = 1;\n")
    (web / "linked_dir").symlink_to(ext_dir)
    repos = (Repo("web", str(web), "frontend"),)

    with closing(db.connect(tmp_path / "state.db")) as conn:
        # 1. Racy same-second same-size edit within the 2s safety window is still hashed and detected.
        first = sync.sync_repos(conn, repos, run_git=lambda *_: None)
        assert first.files == 2 and first.parsed == 2
        b_file = web / "src/B.tsx"
        old_stat = b_file.stat()
        b_file.write_text("export function B() { return 9; }\n")  # Exact same byte length as "return 2".
        os.utime(b_file, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
        racy = sync.sync_repos(conn, repos, run_git=lambda *_: None)
        assert racy.parsed == 1 and racy.reused == 1

        # 2. Files strictly older than the 2s racy window skip blake3 hashing and DB writes on reuse.
        future_ns = time.time_ns() + 10_000_000_000
        env = store.WorkspaceEnv(now_ns=lambda: future_ns)
        sync.sync_repos(conn, repos, full=True, run_git=lambda *_: None, env=env)
        before_changes = conn.total_changes
        with patch("dokimos.codemap.sync.blake3", wraps=blake3) as hasher:
            warm = sync.sync_repos(conn, repos, run_git=lambda *_: None, env=env)
            assert warm.parsed == 0 and warm.reused == 2
            assert hasher.call_count == 0
            assert conn.total_changes == before_changes

            # 3. Full sync hashes every source file regardless of stat cache.
            full = sync.sync_repos(conn, repos, full=True, run_git=lambda *_: None)
        assert full.parsed == 2 and hasher.call_count == 2

    # 4. Non-Git scandir rechecks directories replaced with symlinks mid-scan.
    sub = web / "sub"
    sub.mkdir()
    (sub / "Z.ts").write_text("export const Z = 1;\n")
    it = (p for p, _, _ in sync._scan(web, None))
    first_seen = next(it)
    assert first_seen == "src/A.tsx"
    sub.rename(tmp_path / "moved_sub")
    sub.symlink_to(tmp_path / "moved_sub")
    rest = list(it)
    assert "sub/Z.ts" not in rest and "linked_dir/Outside.ts" not in rest


def test_map_saved_by_another_sync_after_prepare_is_kept(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    database = tmp_path / "state.db"
    with closing(db.connect(database)) as conn, closing(db.connect(database)) as other:
        sync.sync_repos(conn, cfg.repos)
        cursor = store.open_sync(conn, extraction_revision=sync.EXTRACTION_REVISION)
        scans = [store.RepoScan(r.id, store.RepoState(r.root, r.role, None, offline=True)) for r in cfg.repos]
        plan = store.prepare_sync(cursor, cfg.repos, scans)
        (tmp_path / "web/New.tsx").write_text("export function Newer(){return null}")
        winner = sync.sync_repos(other, cfg.repos)
        with pytest.raises(store.MapChanged, match="Concurrent map update"):
            store.commit_sync(plan)
        assert winner.publication and store.check_workspace(conn, cfg)[0] == winner.publication.generation
        assert conn.execute("SELECT 1 FROM code_nodes WHERE name='Newer'").fetchone()


def test_map_saved_by_another_sync_while_this_one_opens_is_kept(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    database = tmp_path / "state.db"
    with closing(db.connect(database)) as conn, closing(db.connect(database)) as other:
        sync.sync_repos(conn, cfg.repos)
        files_read = False
        winners: list[store.SyncResult | None] = []

        def race(sql: str) -> None:
            """Commit from the other connection once this one has moved on from the saved files."""
            nonlocal files_read
            if "indexed_files" in sql:
                files_read = True
            elif files_read and not winners:
                winners.append(None)
                (tmp_path / "web/New.tsx").write_text("export function Newer(){return null}")
                winners[0] = sync.sync_repos(other, cfg.repos)

        conn.set_trace_callback(race)
        with pytest.raises(store.MapChanged, match="Concurrent map update"):
            sync.sync_repos(conn, cfg.repos)
        conn.set_trace_callback(None)
        (winner,) = winners
        assert winner and winner.publication
        assert store.check_workspace(conn, cfg)[0] == winner.publication.generation
        assert conn.execute("SELECT 1 FROM code_nodes WHERE name='Newer'").fetchone()


def test_map_with_modules_saved_as_one_value_is_read_again(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    with (
        closing(db.connect(tmp_path / "state.db")) as conn,
        closing(db.connect(tmp_path / "fresh.db")) as fresh,
    ):
        sync.sync_repos(conn, cfg.repos)
        # Rewrite the map as builds up to evidence revision 6 saved it.
        db.put(conn, "knowledge:revision", "6")
        db.put(conn, "source:interfaces", json.dumps({"web": {"Badge.tsx": {"exports": {}}}}))
        conn.execute("UPDATE indexed_files SET module_json=NULL WHERE module_json LIKE '{%'")
        upgraded = sync.sync_repos(conn, cfg.repos)
        assert (upgraded.parsed, upgraded.reused) == (7, 1)  # Only the test file is reused.
        assert not db.meta(conn, "source:interfaces")
        sync.sync_repos(fresh, cfg.repos)
        modules = "SELECT repo_id,rel_path,module_json FROM indexed_files ORDER BY repo_id,rel_path"
        assert conn.execute(modules).fetchall() == fresh.execute(modules).fetchall()
        assert _saved_graph(conn, cfg, "/orders") == _saved_graph(fresh, cfg, "/orders")
        assert sync.sync_repos(conn, cfg.repos).parsed == 0


def test_parallel_multi_repo_git_in_sync(tmp_path: Path) -> None:
    import threading

    from dokimos.core.config import Repo

    repos = []
    for i in range(4):
        d = tmp_path / f"r{i}"
        d.mkdir()
        (d / f"A{i}.ts").write_text(f"export const a{i} = {i};\n")
        repos.append(Repo(f"r{i}", str(d), "frontend"))

    # Each Git command waits until all four repositories are running it.
    together = threading.Barrier(len(repos), timeout=10)

    def slow_git(root: Path, *args: str) -> str | None:
        together.wait()
        if args[0] == "rev-parse":
            return "deadbeef\n"
        if args[0] == "ls-files":
            return f"A{root.name[1:]}.ts\0"
        if args[0] == "log":
            return f"A{root.name[1:]}.ts\0"
        return None

    with closing(db.connect(tmp_path / "state.db")) as conn:
        stats = sync.sync_repos(conn, tuple(repos), run_git=slow_git)
    assert stats.files == 4 and stats.parsed == 4


def _saved_graph(conn: sqlite3.Connection, cfg: WorkspaceConfig, target: str) -> tuple[object, ...]:
    """Everything a lookup can read from the linked graph, named by symbol instead of node ID."""
    nodes = {
        row[0]: row[1:]
        for row in conn.execute("SELECT node_id,repo_id,rel_path,kind,name,terms,line,attrs FROM code_nodes")
    }
    edges = sorted(
        (nodes[s][:4], nodes[d][:4], k) for s, d, k in conn.execute("SELECT src,dst,kind FROM code_edges")
    )
    constraints = sorted(
        (nodes[nid][:4], f, r, v)
        for nid, f, r, v in conn.execute("SELECT node_id,field,rule,value FROM schema_constraints")
    )
    links = sorted(
        (nodes[int(k.split(":")[-1])][:4], v)
        for k, v in conn.execute("SELECT key,value FROM meta WHERE key GLOB 'source:links:*'")
        if int(k.split(":")[-1]) in nodes
    )
    meta_keys = dict(
        conn.execute(
            "SELECT key,value FROM meta WHERE key GLOB 'knowledge:setting:*' "
            "OR key GLOB 'knowledge:guard:*' OR key GLOB 'knowledge:jump:*' OR key='source:aliases'"
        )
    )
    answer = explain(conn, cfg, target).rsplit(" ms=", 1)[0]
    return sorted(nodes.values()), edges, constraints, links, meta_keys, answer


def _assert_matches_full(
    conn: sqlite3.Connection, cfg: WorkspaceConfig, target: str, *, expect_delta: bool
) -> None:
    """Sync the edit, check which path saved it, and compare the result with a fresh full map."""
    git_calls: list[str] = []
    stale = "source:links:0"  # Belongs to no symbol. Only a relink clears it.
    db.put(conn, stale, "{}")

    def fake_git(root: Path, *args: str) -> str | None:
        git_calls.append(args[0])
        return None

    sync.sync_repos(conn, cfg.repos, run_git=fake_git)
    assert bool(db.meta(conn, stale)) is expect_delta
    conn.execute("DELETE FROM meta WHERE key=?", (stale,))
    with (
        tempfile.TemporaryDirectory() as folder,
        closing(db.connect(Path(folder) / "full.db")) as fresh,
    ):
        sync.sync_repos(fresh, cfg.repos, full=True, run_git=lambda *_: None)
        assert _saved_graph(conn, cfg, target) == _saved_graph(fresh, cfg, target)
    assert not (expect_delta and "log" in git_calls)
    assert db.meta(conn, "source:interfaces") == ""


def test_delta_sync_differential_parity_and_no_monolithic_interfaces(tmp_path: Path) -> None:
    web = tmp_path / "web"
    web.mkdir()
    (web / "barrel.ts").write_text("export * from './Leaf';\nexport * from './Alt';\n")
    (web / "Leaf.tsx").write_text("export function Leaf() { return <span>ok</span>; }\n")
    (web / "Alt.tsx").write_text("export function Alt() { return <em>alt</em>; }\n")
    (web / "Card.tsx").write_text(
        "import { Leaf, Alt } from './barrel';\n"
        "export function Card() { return <><Leaf /><input name='code' maxLength={8} /></>; }\n"
    )
    (web / "routes.tsx").write_text(
        "import { Card } from './Card';\nconst r = <Route path='/cards' element={<Card />} />;\n"
    )
    repos = (Repo("web", str(web), "frontend"),)
    cfg = WorkspaceConfig(app=App("https://app.example.test"), repos=repos)

    with closing(db.connect(tmp_path / "delta.db")) as conn:
        sync.sync_repos(conn, repos, run_git=lambda *_: None)
        assert db.meta(conn, "source:interfaces") == ""
        mod_count = conn.execute("SELECT count(*) FROM indexed_files WHERE module_json LIKE '{%'").fetchone()[
            0
        ]
        assert mod_count == 5
        card_id = conn.execute("SELECT node_id FROM code_nodes WHERE name='Card'").fetchone()[0]

        # 1. Pure body-only edit (no ref change): hits delta path, preserves node_id.
        (web / "Card.tsx").write_text(
            "import { Leaf, Alt } from './barrel';\n"
            "export function Card() { return <><Leaf /><input name='code' maxLength={12} /></>; }\n"
        )
        _assert_matches_full(conn, cfg, "/cards", expect_delta=True)
        assert conn.execute("SELECT node_id FROM code_nodes WHERE name='Card'").fetchone()[0] == card_id

        # 2. Edit changing JSX render refs (Leaf -> Alt): falls back to full link & matches full.
        (web / "Card.tsx").write_text(
            "import { Leaf, Alt } from './barrel';\n"
            "export function Card() { return <><Alt /><input name='code' maxLength={12} /></>; }\n"
        )
        _assert_matches_full(conn, cfg, "/cards", expect_delta=False)

        # 3. Export rename: falls back to full link & matches full.
        (web / "Alt.tsx").write_text("export function AltRenamed() { return <em>alt</em>; }\n")
        _assert_matches_full(conn, cfg, "/cards", expect_delta=False)

        # 4. Barrel edit dropping a star re-export nothing resolves through: stays on the delta path.
        (web / "barrel.ts").write_text("export * from './Leaf';\n")
        _assert_matches_full(conn, cfg, "/cards", expect_delta=True)

        # 5. Barrel export that changes only why another file's import of it fails.
        (web / "barrel.ts").write_text("export * from './Leaf';\nexport { Alt } from './gone';\n")
        _assert_matches_full(conn, cfg, "/cards", expect_delta=False)

        # 6. Symbol collision (duplicate Leaf in another file).
        (web / "Dup.tsx").write_text("export function Leaf() { return <div/>; }\n")
        _assert_matches_full(conn, cfg, "/cards", expect_delta=False)

        # 7. File deletion.
        (web / "Dup.tsx").unlink()
        _assert_matches_full(conn, cfg, "/cards", expect_delta=False)

        # 8. tsconfig edit.
        (web / "tsconfig.json").write_text('{"compilerOptions":{"paths":{"@ui/*":["./*"]}}}')
        _assert_matches_full(conn, cfg, "/cards", expect_delta=False)

        (web / "Leaf.tsx").rename(web / "Moved.tsx")
        _assert_matches_full(conn, cfg, "/cards", expect_delta=False)
        (web / "barrel.ts").write_text("export { Leaf } from '@ui/Moved';\n")
        _assert_matches_full(conn, cfg, "/cards", expect_delta=False)
        (web / "tsconfig.json").write_text('{"compilerOptions":{"paths":{"@ui/*":["./different/*"]}}}')
        _assert_matches_full(conn, cfg, "/cards", expect_delta=False)
        web.rename(tmp_path / "lost")
        _assert_matches_full(conn, cfg, "/cards", expect_delta=False)
        (tmp_path / "lost").rename(web)
        _assert_matches_full(conn, cfg, "/cards", expect_delta=False)


@pytest.mark.parametrize(
    ("before", "after", "expect_delta"),
    [
        pytest.param(
            "import {num} from './Far'\nexport function A(){ num(); return <i/>}\n",
            "// note\n\nimport {num} from './Far'\nexport function A(){ num(); return <i/>}\n",
            False,
            id="unresolved-link-line",
        ),
        pytest.param(
            "export function A(){ fetch('/api/status'); return <i/>}\n",
            "export function A(){ fetch('/api/status', {method: 'POST'}); return <i/>}\n",
            False,
            id="request-verb",
        ),
        pytest.param(
            "function B(){return <i/>}\nfunction B({x}){return x ? <Far/> : null}\n"
            "export function A(){ return <B/>}\n",
            "function B(){return <i/>}\nfunction B({x}){return x ? <Far/> : null}\n"
            "export function A(){ return <><B/><Far/></>}\n",
            False,
            id="repeated-declaration-effects",
        ),
        pytest.param(
            "import {memo} from 'react'\nimport {Far} from './Far'\nimport {Peer} from 'pkg/Peer'\n"
            "const W = memo(Far)\nexport function A({on}){ return <>{on && <W/>}<Peer/><Orders/></>}\n",
            "import {memo} from 'react'\nimport {Far} from './Far'\nimport {Peer} from 'pkg/Peer'\n\n"
            "const W = memo(Far)\nexport function A({on}){ return <>{!on && <W/>}<Peer/><Orders/></>}\n",
            True,
            id="wrapped-and-tentative-links",
        ),
    ],
)
def test_delta_sync_matches_full_for_link_facts(
    tmp_path: Path, before: str, after: str, expect_delta: bool
) -> None:
    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    (web / "Far.tsx").write_text("export function Far(){return <b/>}\nexport const num = 1\n")
    (web / "A.tsx").write_text(before)
    (web / "Route.tsx").write_text("import {A} from './A'\nconst r = <Route path='/a' element={<A/>}/>;\n")
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync.sync_repos(conn, cfg.repos, run_git=lambda *_: None)
        (web / "A.tsx").write_text(after)
        _assert_matches_full(conn, cfg, "/a", expect_delta=expect_delta)


def _rules(path: str, source: str) -> tuple[set[tuple[str, str, str]], set[tuple[str, int]]]:
    """Field Constraints and conditions extracted from one source file."""
    symbols = csharp.extract(source) if path.endswith(".cs") else ts.extract_source(source)
    rules = {rule for item in symbols for rule in item.rules}
    return rules, {(item.name, item.line) for item in symbols if item.kind == "guard"}


def test_repeated_guards_without_effects_are_kept_once_per_file() -> None:
    from dokimos.codemap.ts import extract_source

    checks = ["if (row.open) { count(); }"] * 3 + ["if (row.late) { count(); }"]
    source = "export function Panel({ row }) {\n" + "\n".join(checks) + "\nreturn <p/>; }"
    sites = [(s.name, s.line, s.ambiguous) for s in extract_source(source) if s.kind == "guard_site"]
    assert sites == [("row.open", 2, True), ("row.late", 5, False)]


def test_control_states_become_conditions_on_the_control() -> None:
    _, guards = _rules(
        "Admin.tsx",
        """export function Admin() {
  return <form>
    <input id="limit" disabled={saving} />
    <button className="primary" disabled={saving || !dirty}>Save changes</button>
    <TextField readOnly={!canEdit} name="note" />
    <section hidden={role !== 'Administrator'} aria-label="Danger zone" />
    <button disabled>Locked</button>
  </form>
}""",
    )
    assert {
        ("input (limit) disabled if saving", 3),
        ("button (Save changes) disabled if saving || !dirty", 4),
        ("TextField (note) readOnly if !canEdit", 5),
        ("section (Danger zone) hidden if role !== 'Administrator'", 6),
        ("button (Locked) disabled if true", 7),
    } <= guards


def test_saved_conditions_keep_compared_values_but_not_secret_ones() -> None:
    symbols = ts.extract_source(
        """import {Admin} from './Admin'
export function Panel() {
  return <>{user.role !== "admin" && <Admin/>}{user.plan === 'a1b2c3d4e5f6a7b8c9d0' && <Admin/>}</>
}"""
    )
    whens = {e.when for item in symbols for e in item.effects if e.action == "renders"}
    assert whens == {'(user.role !== "admin")', "(user.plan === ?)"}


def test_visible_labels_and_messages_become_ui_text() -> None:
    symbols = ts.extract_source(
        """export function Admin() {
  const save = () => { if (!ok) return setError('Could not save. Try again.'); toast("Saved " + n + " min") }
  console.error("Debug only text")
  return <form className="settings-form">
    <input aria-label="Offline threshold" placeholder="Minutes" title="Whole minutes" />
    <input aria-label="Enter your password" />
    <button disabled={saving}>Save   changes</button>
    <span>{count}</span> <i> 42 </i>
  </form>
}"""
    )
    texts = {(item.name, item.line) for item in symbols if item.kind == "ui_text"}
    assert texts == {
        ("Could not save. Try again.", 2),
        ("Saved min", 2),
        ("Offline threshold", 5),
        ("Minutes", 5),
        ("Whole minutes", 5),
        ("Save changes", 7),
    }
    many = "".join(f"<p>Label number {'x' * 200 if i == 0 else i}</p>" for i in range(200))
    symbols = ts.extract_source(f"export const Big = () => <>{many}</>")
    names = [item.name for item in symbols if item.kind == "ui_text"]
    assert 0 < len(names) <= 60 and max(map(len, names)) <= 80


def test_role_helpers_and_permission_calls_become_conditions() -> None:
    _, helpers = _rules(
        "accounts.ts",
        """export function canManageAlarms(role) {
  return role === 'Administrator' || role === 'Dispatcher'
}
export const isAdmin = (user) => user.role === 'Admin'
export function label(user) { return user.name }""",
    )
    assert helpers == {
        ("(role === 'Administrator' || role === 'Dispatcher')", 2),
        ("(user.role === 'Admin')", 4),
    }
    symbols = ts.extract_source(
        """import {canManageAlarms} from './accounts'
export function App() {
  const allowed = usePermission('alarms.manage')
  const mine = auth.can('edit', post)
  const admin = user.role === "Admin", label = user.name + "!"
  return <Routes>
    <Route path="/alarms" element={<Alarms canManage={canManageAlarms(page.role)}/>} />
  </Routes>
}"""
    )
    guards = {(item.name, item.line) for item in symbols if item.kind == "guard"}
    assert guards == {
        ("(usePermission('alarms.manage'))", 3),
        ("(auth.can('edit', post))", 4),
        ('(user.role === "Admin")', 5),
        ("(canManageAlarms(page.role))", 7),
    }
    route = next(item for item in symbols if item.kind == "route")
    assert {("guard", "(canManageAlarms(page.role))"), ("call", "./accounts#canManageAlarms")} <= set(
        route.refs
    )


def test_component_fields_keep_required_and_length_attributes() -> None:
    rules, _ = _rules(
        "Form.tsx",
        """export function Form() {
  return <form><TextField required name="email" /><input id="code" maxLength={8} minLength={2} /></form>
}""",
    )
    assert rules == {("email", "required", ""), ("code", "max", "8"), ("code", "min", "2")}


def test_date_bounds_require_literal_calendar_days_on_date_inputs() -> None:
    rules, _ = _rules(
        "Form.tsx",
        """export function Form({ earliest }) {
          return <>
            <input type="date" name="bad" min="2023-02-29" max="20240229"/>
            <input type="date" name="dynamic" min={earliest} max={2024-12-11}/>
            <input type="number" name="count" min="2024-02-29"/>
            <input type="date" name="valid" min="2024-02-29" max="2024-03-01 "/>
          </>
        }""",
    )
    assert rules == {("count", "type", "number"), ("valid", "min", "2024-02-29")}


def test_register_rules_from_the_form_library() -> None:
    rules, _ = _rules(
        "Signup.tsx",
        """export function Signup() {
  return <input {...register("email", {required: "Enter an email", maxLength: 80,
    minLength: {value: 3, message: "Too short"}, pattern: /@/})} />
}""",
    )
    assert rules == {
        ("email", "required", ""),
        ("email", "max", "80"),
        ("email", "min", "3"),
        ("email", "regex", "/@/"),
    }


def test_more_schema_rules_and_no_math_limits() -> None:
    rules, _ = _rules(
        "schema.ts",
        """export const signupSchema = z.object({
  email: z.string().email(), site: z.string().url().optional(), age: z.number().int().positive(),
})
export function zoomFor(width) { return {zoom: Math.max(1, width / 10), scale: Math.min(4, width)} }""",
    )
    assert rules == {
        ("email", "required", ""),
        ("email", "email", ""),
        ("site", "url", ""),
        ("age", "required", ""),
        ("age", "int", ""),
        ("age", "positive", ""),
    }


def test_only_a_fields_own_zod_chain_sets_its_rules() -> None:
    rules, _ = _rules(
        "schema.ts",
        """export const orderSchema = z.object({
          cart: z.object({note: z.string().min(/* shortest */ 2).optional()}),
          item: z.object({price: z.number().int().max(40)}).optional(),
          code: z.string().regex(/a{1,4}/).min(Math.max(2, width), "Try again"),
          discount: limits.max(1), placeholder: "z.string().email()",
        })""",
    )
    assert rules == {
        ("cart", "required", ""),
        ("note", "min", "2"),
        ("price", "int", ""),
        ("price", "max", "40"),
        ("price", "required", ""),
        ("code", "regex", "/a{1,4}/"),
        ("code", "min", "Math.max(2, width)"),
        ("code", "required", ""),
    }


def test_type_assertions_keep_direct_rules_and_only_zod_coercion_counts() -> None:
    rules, _ = _rules(
        "fields.ts",
        """const fields = {
          amount: {min: 2, required: true} as const,
          line: z.number().min(1) satisfies z.ZodNumber,
          count: z.coerce.number().min(1).max(10),
          other: data.coerce.number().min(2),
        }""",
    )
    assert rules == {
        ("amount", "min", "2"),
        ("amount", "required", "true"),
        ("line", "min", "1"),
        ("line", "required", ""),
        ("count", "min", "1"),
        ("count", "max", "10"),
        ("count", "required", ""),
    }


def test_form_rules_come_from_direct_members_only() -> None:
    rules, _ = _rules(
        "options.ts",
        """const fields = {group: {
          amount: {required: true, min: 1, "max": {value: 5, message: "Too large"}},
          note: {required: false, pattern: /a{2,5}/, hint: "min: 10"},
          range: {min: {required: true}, required: {value: false}},
        }}""",
    )
    assert rules == {
        ("amount", "required", "true"),
        ("amount", "min", "1"),
        ("amount", "max", "5"),
        ("note", "regex", "/a{2,5}/"),
        ("min", "required", "true"),
    }


def test_flags_and_query_parameters_on_objects() -> None:
    symbols = ts.extract_source("""
        export function Map() {
            const live = flags.isEnabled("live-map")
            const beta = features.HASFEATURE("beta")
            const tab = URLSearchParams(location.search).get("tab")
            const depot = query.get("depot")
            return null
        }
    """)
    assert [(s.kind, s.name) for s in symbols if s.kind in {"flag", "query_param"}] == [
        ("flag", "live-map"),
        ("flag", "beta"),
        ("query_param", "tab"),
        ("query_param", "depot"),
    ]


def test_csharp_data_annotations() -> None:
    symbols = csharp.extract(
        """public class CreateOrder {
  [Required]
  [StringLength(50, MinimumLength = 3)]
  public string Name { get; set; }
  [Range(1, 10)] public int Qty { get; set; }
  [MaxLength(200)] public string Note { get; set; }
  public string Plain { get; set; }
}"""
    )
    assert [(item.kind, item.name, item.line) for item in symbols] == [("input", "CreateOrder", 1)]
    assert set(symbols[0].rules) == {
        ("Name", "required", ""),
        ("Name", "max", "50"),
        ("Name", "min", "3"),
        ("Qty", "min", "1"),
        ("Qty", "max", "10"),
        ("Note", "max", "200"),
    }


def test_csharp_conditional_validators_and_refusals() -> None:
    symbols = csharp.extract(
        """class OrderValidator : AbstractValidator<CreateOrder> {
  public OrderValidator() {
    RuleFor(x => x.Name).NotEmpty().Must(n => IsValid(n, 2)).When(x => x.Kind == "Retail");
  }
}
[Route("api/orders")] class OrdersController {
  [HttpPost] public IActionResult Create(CreateOrder order) {
    if (order.Owner != User.Name) return Forbid();
    if (order.Qty > 10) {
      return BadRequest("Too many");
    }
    return Ok();
  }
}""",
    )
    validator = next(item for item in symbols if item.kind == "validator")
    assert set(validator.rules) == {
        ("Name", "required", ""),
        ("Name", "must", "n => IsValid(n, 2)"),
        ("Name", "when", 'x => x.Kind == "Retail"'),
    }
    guards = {(item.name, item.line) for item in symbols if item.kind == "guard"}
    assert guards == {("blocks if order.Owner != User.Name", 8), ("blocks if order.Qty > 10", 9)}


def test_relink_skips_unreadable_search_payloads(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    (tmp_path / "web/Label.tsx").write_text("export function Label(){return <span>Label</span>}")
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        initial = sync.sync_repos(conn, cfg.repos)
        edges = set(conn.execute("SELECT * FROM code_edges"))
        damaged = conn.execute("UPDATE code_nodes SET attrs='?' WHERE kind IN ('unresolved','ui_text')")
        assert damaged.rowcount >= 2
        (tmp_path / "web/New.tsx").write_text("export function New(){return null}")
        updated = sync.sync_repos(conn, cfg.repos)
        assert updated.unresolved == initial.unresolved
        assert set(conn.execute("SELECT * FROM code_edges")) == edges
        (tmp_path / "web/New.tsx").write_text("export function New(){return <Label/>}")
        sync.sync_repos(conn, cfg.repos)
        assert len(set(conn.execute("SELECT * FROM code_edges")) - edges) == 1


@pytest.mark.parametrize("full", [False, True])
def test_refresh_prunes_only_unreferenced_pages(tmp_path: Path, full: bool) -> None:
    from dokimos.core.models import Finding
    from dokimos.store import findings

    cfg = workspace(tmp_path)
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        sync.sync_repos(conn, cfg.repos)
        page = navigation.ensure_page(conn, "/saved")
        navigation.record_heal(conn, Locator(page, "submit"))
        frame = navigation.ensure_page(conn, "/frame")
        conn.execute("UPDATE pages SET frame_chain='#browser' WHERE page_id=?", (frame,))
        navigation.ensure_page(conn, "/visited")
        navigation.learn_route_sample(conn, "/visited", "/visited", "browser")
        findings.add_finding(conn, Finding("/broken", "Broken", "Crash"))
        conn.execute(
            "INSERT INTO nav_macros VALUES('go', ?, '[]', 0, 0, 0)", (navigation.ensure_page(conn, "/go"),)
        )
        route = tmp_path / "web/routes.tsx"
        route.write_text(route.read_text().replace("/other", "/renamed").replace("/orders", "/new"))
        (tmp_path / "specs/main.spec.ts").write_text("")
        sync.sync_repos(conn, cfg.repos, full=full)
        assert {row[0] for row in conn.execute("SELECT route_pattern FROM pages")} == {
            "/renamed",
            "/new",
            "/invoices",
            "/saved",
            "/visited",
            "/broken",
            "/go",
            "/frame",
        }


def test_html_bounds_preserve_step_any_and_skip_private_or_dynamic_literals() -> None:
    rules, _ = _rules(
        "Form.tsx",
        """export function Form() {
  return <form>
    <input name="weight" step="any" min={config.minimum} max={upperBound} />
    <input name="secretCode" pattern="[0-9]{4}" />
    <input name="user" pattern={userPattern} type={selectedType} />
    <input type="number" />
  </form>
}""",
    )
    assert rules == {("weight", "step", "any"), ("input:6", "type", "number")}


def test_sync_report_labels_browser_totals_kept_after_a_route_is_removed(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)

    def report() -> str:
        return sync_report(conn, cfg, sync.sync_repos(conn, cfg.repos))

    with closing(db.connect(tmp_path / "state.db")) as conn:
        out = report()
        assert " seeded_controls=3 " in out and " pages=3 locators=3 " in out and "Stored totals" not in out
        with db.write(conn):
            page = navigation.ensure_page(conn, "/other")
            navigation.learn_route_sample(conn, "/other", "/other", "browser")
            navigation.upsert_locator(conn, Locator(page, "ship", test_id="ship"))
            navigation.record_hit(conn, page, "ship")
        route = tmp_path / "web/routes.tsx"
        route.write_text(route.read_text().replace(',{path:"/other",Component:Other}', ""))
        stored = "Stored totals: pages=3 (2 declared in indexed source) locators=4 (1 used in a browser)\n"
        for _ in range(2):
            out = report()
            assert " seeded_controls=3 " in out and " pages=2 locators=4 " in out and stored in out


def test_oversized_input_leaves_the_saved_map_intact(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync.sync_repos(conn, cfg.repos)
        saved = conn.execute("SELECT * FROM indexed_files").fetchall()
        with (tmp_path / "web/generated.ts").open("wb") as stream:
            stream.truncate(32 * 1024 * 1024 + 1)
        with pytest.raises(SettingsError, match="32 MiB"):
            sync.sync_repos(conn, cfg.repos)
        assert conn.execute("SELECT * FROM indexed_files").fetchall() == saved


def test_sources_past_the_held_text_limit_are_read_in_full(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    padding = "// " + "x" * 1024 * 1024 + "\n"
    for i in range(6):
        (tmp_path / f"web/Large{i}.ts").write_text(f"\ufeff{padding}export const large{i} = () => {i};\n")
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync.sync_repos(conn, cfg.repos)
        names = {r[0] for r in conn.execute("SELECT name FROM code_nodes WHERE name LIKE 'large%'")}
    assert names == {f"large{i}" for i in range(6)}


def test_build_scripts_are_noted_and_unread_languages_stay_gaps(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    for name in ("a.mts", "b.cts", "c.mjs", "d.cjs", "e.sh", "tool.py", "Panel.vue"):
        (tmp_path / "web" / name).write_text("")
    with closing(db.connect(tmp_path / "state.db")) as conn:
        out = sync_report(conn, cfg, sync.sync_repos(conn, cfg.repos))
    assert "Note: Source 1 not indexed cjs=1 cts=1 mjs=1 mts=1 sh=1.\n" in out
    assert "Gap: Source 1 not indexed py=1 vue=1.\n" in out


def test_symbols_saved_twice_by_an_earlier_build_are_rebuilt(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)

    def effects(conn: sqlite3.Connection) -> str:
        sql = "SELECT attrs FROM code_nodes WHERE name='StatusBadge' AND kind='component'"
        return str(conn.execute(sql).fetchone()[0])

    (tmp_path / "web/Badge.tsx").write_text("export function StatusBadge({x}){return x ? <Far/> : null}\n")
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync.sync_repos(conn, cfg.repos)
        expected = effects(conn)
        doubled = json.loads(expected)
        assert doubled["effects"]
        doubled["effects"] *= 2
        conn.execute(
            "UPDATE code_nodes SET attrs=? WHERE name='StatusBadge' AND kind='component'",
            (json.dumps(doubled),),
        )
        # The revisions that 0.1.84 saved.
        db.put(conn, "knowledge:revision", "16")
        tests = json.loads(db.meta(conn, "test_extraction"))
        db.put(conn, "test_extraction", json.dumps(dict(tests, revision=17)))
        sync.sync_repos(conn, cfg.repos)
        assert effects(conn) == expected


@pytest.mark.parametrize(
    ("revision", "element", "rule"),
    [
        ("17", '<input name="code" required/>', "code required"),
        ("19", '<input type="date" name="arrival" min="2024-02-28"/>', "arrival min 2024-02-28"),
        ("19", '<input name="code" maxLength="5"/>', "code max 5"),
    ],
)
def test_sync_restores_missing_element_rules_once_and_keeps_a_browser_locator(
    tmp_path: Path, revision: str, element: str, rule: str
) -> None:
    cfg = workspace(tmp_path)
    (tmp_path / "web/Orders.tsx").write_text(f"export const Orders = () => ({{element: {element}}})")
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync.sync_repos(conn, cfg.repos)
        page = navigation.ensure_page(conn, "/orders")
        saved = Locator(page, "note", test_id="verified")
        navigation.upsert_locator(conn, saved)
        db.put(conn, "knowledge:revision", revision)
        conn.execute(
            "UPDATE code_nodes SET attrs=json_remove(attrs,'$.rules','$.control_rules') WHERE name='Orders'"
        )
        refreshed = sync.sync_repos(conn, cfg.repos)
        assert rule in explain(conn, cfg, "/orders")
        assert refreshed.parsed == refreshed.files - refreshed.test_files > 0
        assert navigation.get_locator(conn, page, "note") == saved
        repeat = sync.sync_repos(conn, cfg.repos)
        assert repeat.reused == refreshed.files and repeat.parsed == 0
        assert repeat.publication == refreshed.publication


def test_listed_files_under_a_moved_ancestor_are_skipped(tmp_path: Path) -> None:
    parent = tmp_path / "src/nested"
    parent.mkdir(parents=True)
    for name in ("a.ts", "b.ts"):
        (parent / name).touch()
    entries = sync.untracked_sources(tmp_path, "frontend", "src/nested/a.ts\0src/nested/b.ts")
    assert next(entries) == "src/nested/a.ts"
    (tmp_path / "src").rename(tmp_path / "moved")
    (tmp_path / "src").symlink_to(tmp_path / "moved")
    assert not list(entries)


@pytest.mark.parametrize("change", ["edit", "delete"])
def test_playwright_analysis_refuses_a_changed_input(tmp_path: Path, change: str) -> None:
    from blake3 import blake3

    from dokimos.codemap import pwtest

    path = "a.spec.ts"
    file = tmp_path / path
    file.write_text("test('before', async () => page.goto('/orders'))")
    digest = blake3(file.read_bytes()).hexdigest()
    if change == "edit":
        file.write_text("test('after', async () => page.goto('/other'))")
    else:
        file.unlink()
    with pytest.raises(sync.MapChanged, match="Map inputs changed"):
        list(pwtest.analyze({path: None}, {path: digest}, {}, tmp_path))


def test_link_substituted_after_listing_stops_source_read(tmp_path: Path) -> None:
    root = tmp_path / "src"
    root.mkdir()
    file = root / "page.ts"
    file.write_text("export const Page = () => null")
    outside = tmp_path / "moved.ts"

    def swap(*args: object, **kwargs: object) -> tuple[str, bool]:
        file.unlink()
        file.symlink_to(outside)
        return "", False

    with closing(db.connect(tmp_path / "state.db")) as conn, patch.object(store.RepoBaseline, "check", swap):
        with pytest.raises(sync.MapChanged, match="Map inputs changed"):
            sync.sync_repos(conn, (Repo("web", str(root), "frontend"),), run_git=lambda *_: None)
        assert not conn.execute("SELECT 1 FROM indexed_files").fetchall()


def test_unrelated_deletion_preserves_verified_route_sample(tmp_path: Path) -> None:
    from dokimos.core.report import Live, Visit

    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    history(web)
    (web / "routes.tsx").write_text('const page = <Route path="/orders/:id" element={<Orders/>}/>')
    (tmp_path / "specs/main.spec.ts").write_text('test("order", async () => {await page.goto("/orders/42")})')
    live = Live("/orders/:id", ("#user", "QA"), ("#agency", "North"), ("#role", "Viewer"), ("h1", "Order"))
    visit = Visit(live, 51, "#order", 42)
    stamp = 1
    env = store.WorkspaceEnv(now_ns=lambda: stamp * 1_000_000)
    with closing(db.connect(tmp_path / "state.db")) as conn:
        initial = sync.sync_repos(conn, cfg.repos, env=env)
        assert store.verify_route(conn, visit, cfg.app.base_url) == 1
        stamp = 2
        (web / "Invoices.tsx").unlink()
        refreshed = sync.sync_repos(conn, cfg.repos, env=env)
        assert refreshed.files == initial.files - 1 and not refreshed.history_refreshed
        assert store.verify_route(conn, visit, cfg.app.base_url) == 1


def test_render_walk_stays_within_selected_components(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync.sync_repos(conn, cfg.repos)
        generation, _ = store.check_workspace(conn, cfg)
        graph = store.SourceGraph(conn, generation, max_nodes=100, max_links=100, check=lambda: None)
        nodes = dict(conn.execute("SELECT name,node_id FROM code_nodes WHERE kind='component'"))
        within = {nodes["StatusBadge"], nodes["Orders"]}
        assert graph.raw("render", {nodes["StatusBadge"]}, within=within) == within
