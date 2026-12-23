"""TEST-011. Traverse in both directions and exercise both command entry points."""

import os
import re
import shutil
import sqlite3
from collections.abc import Callable
from contextlib import closing
from functools import partial
from pathlib import Path

import msgspec
import pytest

from dokimos.codemap.sync import sync_repos
from dokimos.codemap.trace import TraceQuery
from dokimos.store import codemap_store, db
from dokimos.store.codemap_store import compute_impact
from dokimos.surface.context_packet import saved_context
from dokimos.surface.map_report import chain_lines
from sample_code import command, explain, history, noisy_workspace, workspace


def test_shared_rule_resolved_helpers_and_intermediate_limit(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    (web / "labels.ts").write_text(
        'import {getLabel} from "./data"\nexport function formatLabel(){return getLabel()}'
    )
    (web / "data.ts").write_text("export function getLabel(){return localStorage.getItem('labelKey')}")
    (web / "cell.ts").write_text('import {formatLabel as fmt} from "./labels"\nexport const cellText=fmt')
    (web / "columns.ts").write_text('import {cellText} from "./cell"\nexport const columns=[cellText]')
    (web / "Catalog.tsx").write_text(
        'import {columns} from "./columns"\nexport function Catalog(){return columns}'
    )
    (web / "other.ts").write_text("export const formatLabel=()=>0")
    (web / "unused.ts").write_text('import {formatLabel} from "./other"\nformatLabel()')
    paths = {f"/list{i}" for i in range(12)}
    views = [
        'import {formatLabel} from "./labels"',
        'import {Catalog} from "./Catalog"',
        "import(prefix+key)",
    ]
    for i in range(12):
        views += [
            f"export function List{i}(){{return formatLabel()}}",
            f'const r{i}=<Route path="/list{i}" element={{<List{i}/>}}/>',
        ]
    views.append('const grid=<Route path="/catalog" element={<Catalog/>}/>')
    (web / "views.tsx").write_text("\n".join(views))
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        sync_repos(conn, cfg.repos)
        for target in ("formatLabel", "web:labels.ts"):
            result = compute_impact(conn, cfg, target)
            assert len(result.pages) == 10 and len(result.more) == 2
            assert {p.route_pattern for p in result.pages} | set(result.more) == paths
            assert "Gap:" not in str(chain_lines(result))
            assert "storage_key labelKey" in str(result.rules)
        blocked = compute_impact(conn, cfg, "getLabel")
        assert not blocked.pages and "Gap: formatLabel has more than 10 callers" in str(chain_lines(blocked))
        caller = compute_impact(conn, cfg, "/list0")
        assert "Gap: formatLabel" in str(chain_lines(caller)) and not caller.rules
        assert len(compute_impact(conn, cfg, "web:views.tsx").pages) == 10
        found = {p.route_pattern for p in compute_impact(conn, cfg, "web:views.tsx", 50).pages}
        assert found == paths | {"/catalog"}
        assert [p.route_pattern for p in compute_impact(conn, cfg, "Catalog").pages] == ["/catalog"]
    assert "Gaps: affected Pages not shown (2)" in command(tmp_path, "impact", "formatLabel")


def database_steps(conn: sqlite3.Connection, work: Callable[[], object]) -> int:
    """Count the steps SQLite takes, which stay the same however slow the machine is."""
    steps = 0

    def step() -> int:
        nonlocal steps
        steps += 1
        return 0

    conn.set_progress_handler(step, 1)
    try:
        work()
    finally:
        conn.set_progress_handler(None, 0)
    return steps


def linked_ids(conn: sqlite3.Connection, work: Callable[[], object], table: str) -> set[int]:
    """The definitions whose saved links `work` asks SQLite for."""
    sql: list[str] = []
    conn.set_trace_callback(sql.append)
    try:
        work()
    finally:
        conn.set_trace_callback(None)
    lists = [
        ids for query in sql if table in query for ids in re.findall(r"json_each\('\[([\d,]*)\]'\)", query)
    ]
    return {int(node) for ids in lists for node in ids.split(",") if node}


def test_impact_work_ignores_unrelated_files(tmp_path: Path) -> None:
    config = workspace(tmp_path)
    targets = ("StatusBadge", "StatusValidator", "web:Badge.tsx", "useOrderStore", "/api/status", "/orders")
    added = 100
    with closing(db.connect(tmp_path / "state.db")) as conn:

        def measure() -> dict[str, int]:
            sync_repos(conn, config.repos)
            return {t: database_steps(conn, partial(compute_impact, conn, config, t)) for t in targets}

        small = measure()
        for i in range(added):
            (tmp_path / f"web/Extra{i}.tsx").write_text(f"export function Extra{i}(){{return <div/>}}")
        large = measure()
    # Reading every added file would take several steps each.
    assert all(large[t] < small[t] + added for t in targets), (small, large)


def test_shared_impact(tmp_path: Path) -> None:
    config = workspace(tmp_path)
    history(tmp_path / "web")
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        sync_repos(conn, config.repos)
        for target in (
            "StatusBadge",
            "StatusValidator",
            "web:Badge.tsx",
            ["web:Invoices.tsx", "web:Orders.tsx"],
            "useOrderStore",
            "/api/status",
            "/orders",
        ):
            impact = compute_impact(conn, config, target)
            assert [p.route_pattern for p in impact.pages] == ["/orders", "/invoices"]
            chain = "\n".join(chain_lines(impact))
            assert "StatusBadge (web:Badge.tsx:2)" in chain
            assert "StatusValidator (api:Status.cs:9)" in chain
            assert "StatusHandler" in chain and "operation Status" in chain
            for expected in (
                "Code max 8",
                "blocks if filter == null (api:Status.cs:4)",
                "checks active (web:Badge.tsx:9)",
                "flag preview",
                "query_param tab",
                "storage_key last",
            ):
                assert expected in "\n".join(r.text for r in impact.rules)
        assert [p.route_pattern for p in compute_impact(conn, config, "/other").pages] == ["/other"]
        assert not compute_impact(conn, config, "absent").pages
        with pytest.raises(ValueError, match="positive page limit"):
            compute_impact(conn, config, "/orders", 0)


def test_constraint_conditions_read_the_same_in_trace_and_impact(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    (tmp_path / "web/Badge.tsx").write_text(
        (tmp_path / "web/Badge.tsx")
        .read_text()
        .replace(
            " return <span>",
            " if (user.role !== 'admin') return null\n"
            " if (user.authToken === 'abc123') return null\n"
            " if (user.plan === 'a1b2c3d4e5f6a7b8c9d0' || user.note === 'Grant all access') return null\n"
            ' return <button disabled={user.role !== "admin"}>Save changes</button>\n return <span>',
        )
    )
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        sync_repos(conn, cfg.repos)
        trace = explain(conn, cfg, "/orders")
        impact = compute_impact(conn, cfg, "/orders")
        rules, chain = "\n".join(r.text for r in impact.rules), "\n".join(chain_lines(impact))
        packet = saved_context(conn, cfg, "/orders")
    for expected in (
        'checks user.role !== "admin" (web:Badge.tsx:10)',
        "condition withheld (web:Badge.tsx:11)",
        "checks user.plan === ? || user.note === ? (web:Badge.tsx:12)",
        'button (Save changes) disabled if user.role !== "admin" (web:Badge.tsx:13)',
        "blocks if filter == null (api:Status.cs:4)",
        "authorization required (api:Status.cs:3)",
        "note regex /abc/ (web:Badge.tsx:2)",
    ):
        assert expected in trace, trace
        assert expected in rules, rules
    assert 'checks user.role !== "admin", condition withheld' in chain, chain
    assert '/orders gated by checks user.role !== "admin" (web:Badge.tsx:10)' in packet
    for output in (trace, rules, chain, packet):
        for secret in ("abc123", "authToken", "a1b2c3", "Grant all"):
            assert secret not in output, output
        assert "guard present" not in output.lower() and "check owner" not in output


def test_impact_records_what_each_rule_controls(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    routes = tmp_path / "web/routes.tsx"
    routes.write_text(routes.read_text().replace("<Invoices/>", 'role === "Admin" ? <Invoices/> : <p/>'))
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        sync_repos(conn, cfg.repos)
        rules = {(r.page, r.kind, r.subject): r for r in compute_impact(conn, cfg, "/invoices").rules}
        packet = saved_context(conn, cfg, "/invoices")
    rendered = rules["/invoices", "renders", "Invoices"]
    assert (rendered.path, rendered.gate) == ("web:routes.tsx", True)
    assert not rules["/orders", "field", "Code"].gate
    # An access check is listed with the Page's prerequisites, so the packet prints it once.
    assert packet.count(rendered.text) == 1 and f"/invoices gated by {rendered.text}" in packet


def test_role_and_permission_values_show_in_rules(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    status = tmp_path / "api/Status.cs"
    status.write_text(status.read_text().replace("[Authorize]", '[Authorize(Roles = "Admin")]'))
    badge = tmp_path / "web/Badge.tsx"
    badge.write_text(
        badge.read_text().replace(
            " return <span>",
            " const allowed = usePermission('alarms.manage')\n"
            " const mine = auth.can('edit', post)\n"
            ' const admin = user.role === "Admin"\n'
            " return <span>",
        )
    )
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        sync_repos(conn, cfg.repos)
        rules = "\n".join(r.text for r in compute_impact(conn, cfg, "/orders").rules)
    for expected in (
        'authorization required: Roles = "Admin" (api:Status.cs:3)',
        'checks usePermission("alarms.manage") (web:Badge.tsx:10)',
        'checks auth.can("edit", post) (web:Badge.tsx:11)',
        'checks user.role === "Admin" (web:Badge.tsx:12)',
    ):
        assert expected in rules, rules


def test_impact_skips_unrelated_links(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    (tmp_path / "web/Unused.tsx").write_text("function Unused(){return <StatusBadge/>}")
    with closing(db.connect(tmp_path / "index.db")) as conn:
        sync_repos(conn, cfg.repos)
        unused = conn.execute("SELECT node_id FROM code_nodes WHERE name='Unused'").fetchone()[0]
        assert compute_impact(conn, cfg, "absent") == codemap_store.Impact()
        assert not linked_ids(conn, partial(compute_impact, conn, cfg, "absent"), "'source:links:'||value")
        assert compute_impact(conn, cfg, "/orders").pages
        read = linked_ids(conn, partial(compute_impact, conn, cfg, "/orders"), "'source:links:'||value")
        assert read and unused not in read
        (tmp_path / "web/tsconfig.json").write_text('{"compilerOptions":{"paths":{"ui/*":["./missing/*"]}}}')
        (tmp_path / "web/Unused.tsx").write_text(
            "import {Absent} from 'ui/Absent'\nfunction Unused(){return <Absent/>}"
        )
        sync_repos(conn, cfg.repos)
        warning = compute_impact(conn, cfg, "Absent")
        assert not warning.pages and chain_lines(warning)[0].startswith("configured alias unresolved")


def test_deep_paths_found_and_deeper_report_partial(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    for i in range(10):
        child = f"C{i + 1}" if i < 9 else "Leaf"
        (web / f"C{i}.tsx").write_text(
            f"import {{{child}}} from './{child}'\nexport function C{i}(){{return <{child}/>}}"
        )
    (web / "Leaf.tsx").write_text(
        "import {useDeepStore} from './deepStore'\n"
        "export function Leaf(){const s=useDeepStore();return <span>{s}</span>}"
    )
    (web / "deepStore.ts").write_text("export const useDeepStore = create(() => ({ ok: true }))")
    (web / "deep.tsx").write_text("import {C0} from './C0'\nconst r=<Route path='/deep' element={<C0/>}/>")
    # 17-link chain (Route -> D0 -> ... -> D15 -> TooDeep) exceeds the 16-link direct limit.
    for i in range(16):
        child = f"D{i + 1}" if i < 15 else "TooDeep"
        (web / f"D{i}.tsx").write_text(
            f"import {{{child}}} from './{child}'\nexport function D{i}(){{return <{child}/>}}"
        )
    (web / "TooDeep.tsx").write_text("export function TooDeep(){return <span/>}")
    (web / "toodeep.tsx").write_text(
        "import {D0} from './D0'\nconst r=<Route path='/toodeep' element={<D0/>}/>"
    )
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        sync_repos(conn, cfg.repos)
        # 11-link Leaf and 12-link store are both found with no partial notice.
        for target in ("Leaf", "useDeepStore"):
            hit = compute_impact(conn, cfg, target)
            assert [p.route_pattern for p in hit.pages] == ["/deep"], target
            assert "partial:" not in "\n".join(chain_lines(hit)), target
        # 17-link chain reports the 16-link partial notice.
        deep = compute_impact(conn, cfg, "TooDeep")
        assert not deep.pages
        assert "partial: paths deeper than 16 links not checked" in "\n".join(chain_lines(deep))
        stopped = command(tmp_path, "impact", "TooDeep")
        assert "Gap:" in stopped and "remaining unknown" in stopped and "--after" not in stopped
        assert "No matches" not in stopped
        assert "/toodeep" in command(tmp_path, "find", "TooDeep")
        assert "web:TooDeep.tsx:1" in command(tmp_path, "trace", "--focus", "TooDeep", "--", "/toodeep")
        # The 8,000-node cap emits a visible partial notice.
        many = "".join(f"export function M{i}(){{return <Leaf/>}}\n" for i in range(8001))
        (web / "Many.tsx").write_text("import {Leaf} from './Leaf'\n" + many)
        sync_repos(conn, cfg.repos)
        capped = compute_impact(conn, cfg, "useDeepStore")
        assert "partial: reverse search stopped at 8000 nodes" in "\n".join(chain_lines(capped))
        assert "remaining unknown" in "\n".join(chain_lines(capped))


def test_unchanged_sync_does_no_extra_work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    workspace(tmp_path)
    command(tmp_path, "map", "sync", "--full")
    tools, calls = tmp_path / "tools", tmp_path / "calls"
    tools.mkdir()
    (tools / "git").write_text(f'#!/bin/sh\necho "$@" >> "{calls}"\nexec "{shutil.which("git")}" "$@"\n')
    (tools / "git").chmod(0o700)
    monkeypatch.setenv("PATH", str(tools) + os.pathsep + os.environ["PATH"])
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        saved = list(conn.iterdump())
        assert "parsed=0 reused=8" in command(tmp_path, "map", "sync")
        assert list(conn.iterdump()) == saved
    # Git reads each source's commit and file list, never its history.
    commands = [line.split()[0] for line in calls.read_text().splitlines()]
    assert sorted(commands) == ["ls-files"] * 3 + ["rev-parse"] * 3


def test_commands(tmp_path: Path) -> None:
    workspace(tmp_path)
    assert "parsed=8" in command(tmp_path, "map", "sync", "--full")
    assert "parsed=0" in command(tmp_path, "map", "sync")
    output = command(tmp_path, "impact", "StatusBadge", "--top", "1")
    assert output.startswith("<untrusted_evidence>") and "/orders" not in output
    assert "/invoices" in output and "Code max 8" in output
    empty = command(tmp_path, "impact", "unknown")
    assert "No matches" in empty and "Git history" not in empty
    history(tmp_path / "web")
    command(tmp_path, "map", "sync")
    ranked = command(tmp_path, "impact", "StatusBadge")
    assert ranked.index("/orders (30-day File Changes 1)") < ranked.index("/invoices (30-day File Changes 0)")


def test_relevant_paths(tmp_path: Path) -> None:
    cfg = noisy_workspace(tmp_path)
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        sync_repos(conn, cfg.repos)
        for target in (
            "/orders",
            "Orders",
            "web:Orders.tsx",
            "web:Badge.tsx",
            "StatusBadge",
            "useOrderStore",
            "StatusValidator",
            "/api/status",
        ):
            result = compute_impact(conn, cfg, target)
            assert {row.route_pattern for row in result.pages} == {"/orders", "/invoices"}, target
            assert "Code max 8" in str(result.rules)
            assert "own required" not in str(result.rules)
            assert "OtherValidator" not in str(chain_lines(result))
        assert compute_impact(conn, cfg, "/orders", 1).pages[0].route_pattern == "/orders"
        assert compute_impact(conn, cfg, "StatusBadge", 1).pages[0].route_pattern == "/invoices"
        assert len(compute_impact(conn, cfg, "Layout").pages) == 7
        assert not compute_impact(conn, cfg, "web:Twin.tsx").pages
        conn.execute("INSERT INTO code_edges SELECT dst,src,'render' FROM code_edges LIMIT 1")
        assert len(compute_impact(conn, cfg, "/orders").pages) == 2
        assert sync_repos(conn, cfg.repos).unresolved == 2
        (tmp_path / "web/Missing.tsx").write_text("export const StatusBadge=()=>null")
        stats = sync_repos(conn, cfg.repos)
        assert stats.parsed == 1 and stats.unresolved == 1
        assert compute_impact(conn, cfg, "web:Missing.tsx").pages[0].route_pattern == "/broken"
        (tmp_path / "web/Missing").mkdir()
        (tmp_path / "web/Missing/index.tsx").write_text("export const StatusBadge=()=>null")
        assert sync_repos(conn, cfg.repos).unresolved == 2
        assert not compute_impact(conn, cfg, "web:Missing.tsx").pages
    assert "shared" in command(tmp_path, "impact", "/orders")


def test_wrapped_path_only(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    (web / "routes.tsx").write_text("""import Wrapped,{Inner} from './Page'
const routes=[{path:'/wrapped',element:<Wrapped/>},{path:'/direct',element:<Inner/>}]""")
    with closing(db.connect(tmp_path / "state.db")) as conn:
        for helper in ("withPermission", "memo", "observer"):
            (web / "Page.tsx").write_text(
                "export function Inner(){return <Leaf/>}\nfunction Leaf(){}\n"
                + f"export default {helper}(Inner)"
            )
            for full in (False, True):
                sync_repos(conn, cfg.repos, full)
                impact = compute_impact(conn, cfg, "Leaf")
                assert {p.route_pattern: "wrapped component" in p.reason for p in impact.pages} == {
                    "/wrapped": True,
                    "/direct": False,
                }


@pytest.mark.parametrize(("left", "right"), [(True, False), (False, True), (True, True)])
def test_shared_wrapper_legs(tmp_path: Path, left: bool, right: bool) -> None:
    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    (web / "routes.tsx").write_text(
        "import Page from './Page';const r=<Route path='/one' element={<Page/>}/>"
    )
    (web / "Card.tsx").write_text("export function Card(){};export default withPermission(Card)")
    for name, wrapped in (("Page", left), ("Target", right)):
        (web / f"{name}.tsx").write_text(
            "import "
            + ("Card" if wrapped else "{Card}")
            + " from './Card';"
            + f"export default function {name}(){{return <Card/>}}"
        )
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        impact = compute_impact(conn, cfg, "Target")
        reason = impact.pages[0].reason
        assert reason.count("wrapped component") == 1 and "shared" in reason
        assert any(
            s.startswith("[tentative: wrapped") and "component Target" in s for s in chain_lines(impact)
        )


def test_history_across_builds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:

    workspace(tmp_path)
    monkeypatch.setenv("TZ", "EST5")
    first = command(tmp_path, "map", "sync")
    assert "recalculated" in first and "history_refreshed" not in first
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        # An older writer updates the route counts and timestamps but leaves unknown metadata alone.
        conn.execute("UPDATE pages SET churn_30d=0")
        conn.execute("UPDATE repos SET last_synced_ms=1700000000123")
        for record in (db.meta(conn, "source:history"), "", "[1700000000123,{}]", "invalid"):
            if record:
                db.put(conn, "source:history", record)
            else:
                conn.execute("DELETE FROM meta WHERE key='source:history'")
            before = list(conn.iterdump())
            sync = command(tmp_path, "map", "sync")
            impact = command(tmp_path, "impact", "/orders")
            for result in (sync, impact):
                assert "30-day File Changes" in result
                assert "2023-11-14T22:13:20.123+00:00" in result
                assert "history status not recorded" in result
            assert "· reused" in sync and "reused" not in impact
            assert list(conn.iterdump()) == before
        assert "recalculated" in command(tmp_path, "map", "sync", "--full")
        assert "history status not recorded" not in command(tmp_path, "impact", "/orders")


def test_exact_numeric_routes(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    (web / "Numeric.tsx").write_text(
        "export function NotFound(){return null}\n"
        "export function StepOne(){return null}\n"
        'const r1=<Route path="/404" element={<NotFound/>}/>;\n'
        'const r2=<Route path="/step/1" element={<StepOne/>}/>;\n'
    )
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        assert [p.route_pattern for p in compute_impact(conn, cfg, "/404").pages] == ["/404"]
        assert [p.route_pattern for p in compute_impact(conn, cfg, "/step/1").pages] == ["/step/1"]


def test_impact_skips_unrelated_page_walks(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    (web / "Shared.tsx").write_text("export function Shared(){return <span/>}\n")
    (web / "OnlyOne.tsx").write_text("export function OnlyOne(){return <div/>}\n")
    for i in range(12):
        extra = "<OnlyOne/>" if i == 0 else ""
        imp = "import {OnlyOne} from './OnlyOne';\n" if i == 0 else ""
        (web / f"P{i}.tsx").write_text(
            f"import {{Shared}} from './Shared';\n{imp}"
            f"export function P{i}(){{return <><Shared/>{extra}</>}}\n"
            f'const r=<Route path="/p/{i}" element={{<P{i}/>}}/>;\n'
        )
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        result = compute_impact(conn, cfg, "OnlyOne")
        assert [p.route_pattern for p in result.pages] == ["/p/0"]
        roots = {
            route: node
            for route, node in conn.execute(
                "SELECT route_pattern,node_id FROM pages JOIN page_nodes USING(page_id)"
                " WHERE route_pattern GLOB '/p/*'"
            )
        }
        walked = linked_ids(conn, partial(compute_impact, conn, cfg, "OnlyOne"), "code_edges")
        assert walked & set(roots.values()) == {roots["/p/0"]}


def test_impact_non_ascii_and_wide_hub_fallback(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    (web / "Cafe.tsx").write_text(
        "export function CaféPanel(){return <span/>}\n"
        "export function Menu(){return <CaféPanel/>}\n"
        'const r=<Route path="/cafe" element={<Menu/>}/>;\n'
    )
    # A hub rendering more than 1,000 components takes the wide fallback.
    children = range(1001)
    (web / "Wide.tsx").write_text(
        "".join(f"export function W{i}(){{return <span/>}}\n" for i in children)
        + "export function Wide(){return <div>"
        + "".join(f"<W{i}/>" for i in children)
        + "</div>}\nconst r=<Route path='/wide' element={<Wide/>}/>\n"
    )
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        unicode_hit = compute_impact(conn, cfg, "cafépanel")
        assert [p.route_pattern for p in unicode_hit.pages] == ["/cafe"]
        wide = compute_impact(conn, cfg, "Wide")
        assert [p.route_pattern for p in wide.pages] == ["/wide"]
        assert chain_lines(wide)[0].startswith("component Wide (web:Wide.tsx:1002)")


def test_wide_fallback_matches_the_bounded_walk(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    (web / "Leaf.tsx").write_text(
        "export function Leaf(){return <span/>}\n"
        "export function Panel(){return <Leaf/>}\n"
        "export function Home(){return <Panel/>}\n"
        "const r=<Route path='/home' element={<Home/>}/>\n"
    )
    results = []
    with closing(db.connect(tmp_path / "state.db")) as conn:
        # Past 1,000 linked nodes, impact scans the whole map instead of walking from Leaf.
        for users in (990, 1001):
            (web / "Users.tsx").write_text(
                "import {Leaf} from './Leaf'\n"
                + "".join(f"export function U{i}(){{return <Leaf/>}}\n" for i in range(users))
            )
            sync_repos(conn, cfg.repos)
            results.append(compute_impact(conn, cfg, "Leaf"))
    bounded, wide = results
    assert [(p.route_pattern, p.reason) for p in bounded.pages] == [("/home", "Home → Panel → Leaf")]
    assert wide.visited > 1000 > bounded.visited
    assert msgspec.structs.replace(wide, visited=bounded.visited, cursors=bounded.cursors) == bounded


@pytest.mark.parametrize("target", ["/orders", "/api/status"])
def test_impact_reads_each_summary_once(tmp_path: Path, target: str) -> None:
    from collections import Counter

    cfg = workspace(tmp_path)
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        summaries = {row[0] for row in conn.execute("SELECT attrs FROM code_nodes")}
        reads: Counter[str] = Counter()

        def record(raw: bytes) -> str:
            text = raw.decode()
            if text in summaries:
                reads[text] += 1
            return text

        conn.text_factory = record
        result = compute_impact(conn, cfg, target)
        assert result.pages and result.rules
        assert max(reads.values()) == 1


def test_impact_report_skips_packet_only_queries(tmp_path: Path) -> None:
    from dokimos.surface.map_report import impact_report

    cfg = workspace(tmp_path)
    routes = tmp_path / "web/routes.tsx"
    routes.write_text(routes.read_text().replace("<Invoices/>", 'role === "Admin" ? <Invoices/> : <p/>'))
    badge = tmp_path / "web/Badge.tsx"
    badge.write_text(badge.read_text().replace("return <span>", "function localHelper(){}\n return <span>"))
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        conn.execute("UPDATE code_nodes SET attrs='unreadable' WHERE name='StatusBadge'")
        sql: list[str] = []
        conn.set_trace_callback(sql.append)
        report = impact_report(conn, cfg, "StatusBadge", top=1)
        assert "/invoices" in report and "/orders" not in report
        assert 'renders Invoices if (role === "Admin") (web:routes.tsx:5)' in report
        assert "localHelper" not in report
        assert "component StatusBadge" in report and "Code max 8" in report
        assert not any("GROUP BY pn.page_id" in query for query in sql)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("UPDATE repos SET root='moved'", "Repository drift"),
        ("DROP INDEX reverse_edges", "Missing edge index"),
        ("DELETE FROM meta WHERE key='knowledge:generation'", "Refresh application extraction"),
        ("UPDATE meta SET value='1' WHERE key='knowledge:revision'", "Refresh application extraction"),
    ],
)
def test_standalone_readers_reject_invalid_workspaces(tmp_path: Path, change: str, reason: str) -> None:
    cfg = workspace(tmp_path)
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        conn.execute(change)
        with pytest.raises(ValueError, match=reason):
            codemap_store.read_declarations(conn, cfg)
        with pytest.raises(ValueError, match=reason):
            compute_impact(conn, cfg, "/orders")


def test_resolved_call_and_event_bring_helper_rules_into_impact_and_context(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    (web / "validate.ts").write_text("""
export function validate(){
 const form = z.object({label: z.string().max(18)})
 const policy = readSetting("tenant.policy")
 return localStorage.getItem("draftLabel")
}
export function persistLabel(){return validate()}
""")
    (web / "Edit.tsx").write_text("""
import {persistLabel as save} from './validate'
export function Edit(){return <button onClick={save}>Submit</button>}
const edit=<Route path="/edit" element={<Edit/>}/>
""")
    (web / "Guess.tsx").write_text("""
import {client} from './validate'
export function Guess(){return client.persistLabel()}
const guess=<Route path="/guess" element={<Guess/>}/>
""")
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        sync_repos(conn, cfg.repos)
        impact = compute_impact(conn, cfg, "validate")
        assert [(p.route_pattern, p.reason) for p in impact.pages] == [
            ("/edit", "Edit → persistLabel → validate")
        ]
        assert "/edit reads draftLabel, tenant.policy" in saved_context(conn, cfg, "validate")
        assert not compute_impact(conn, cfg, "/guess").rules
    for cmd in ("context", "impact"):
        output = command(tmp_path, cmd, "/edit")
        assert "label max 18" in output and "storage_key draftLabel" in output, output
        if cmd == "context":
            assert "/edit reads draftLabel, tenant.policy" in output
        else:
            assert "reads tenant.policy" in output and "reads draftLabel" in output
    (tmp_path / "ticket.txt").write_text("persistLabel")
    ticket = command(tmp_path, "context", "PROJ-23", "--paste", "@ticket.txt")
    assert "web:validate.ts" in ticket and "/edit" in ticket and "/guess" not in ticket


def test_ten_distinct_resolved_callers_do_not_block_a_helper(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    (web / "validate.ts").write_text("export function validate(){return localStorage.getItem('draft')}\n")
    (web / "views.tsx").write_text(
        "import {validate} from './validate'\n"
        + "".join(
            f"function View{i}(){{validate();return <button onClick={{validate}}/>}}\n"
            f"const page{i}=<Route path='/view{i}' element={{<View{i}/>}}/>\n"
            for i in range(10)
        )
    )
    extra = web / "extra.ts"
    extra.write_text("import {client} from './validate'\nexport function extra(){client.validate()}")
    with closing(db.connect(tmp_path / "index.db")) as conn:
        sync_repos(conn, cfg.repos)
        assert len(compute_impact(conn, cfg, "draft").pages) == 10
        extra.write_text("import {validate} from './validate'\nexport function extra(){validate()}")
        sync_repos(conn, cfg.repos)
        blocked = compute_impact(conn, cfg, "draft")
        assert not blocked.pages and "Gap: validate has more than 10 callers" in str(chain_lines(blocked))


def test_exact_spelling_separates_helpers_from_components(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    (tmp_path / "web/summary.tsx").write_text("""
function statusBadge(){return 'active'}
function Summary(){return statusBadge()}
const report=<Route path="/summary" element={<Summary/>}/>
""")
    with closing(db.connect(tmp_path / "index.db")) as conn:
        sync_repos(conn, cfg.repos)
        assert {p.route_pattern for p in compute_impact(conn, cfg, "StatusBadge").pages} == {
            "/invoices",
            "/orders",
        }
        assert [p.route_pattern for p in compute_impact(conn, cfg, "statusBadge").pages] == ["/summary"]
        assert [p.route_pattern for p in compute_impact(conn, cfg, "summary").pages] == ["/summary"]


def test_shared_page_gap_only_when_five_consumers_exclude_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from dokimos.surface import cli

    workspace(tmp_path)
    monkeypatch.chdir(tmp_path)

    def context() -> str:
        assert cli.main(argv=["context", "/orders"]) == 0
        return capsys.readouterr().out

    routes = tmp_path / "web/more.tsx"
    routes.write_text(
        'import {StatusBadge} from "./Badge"\n'
        + "".join(f'const r{i}=<Route path="/also{i}" element={{<StatusBadge/>}}/>\n' for i in range(3))
    )
    below = context()
    assert "/also1" in below and "Gap:" not in below
    routes.write_text(routes.read_text() + 'const r3=<Route path="/also3" element={<StatusBadge/>}/>\n')
    for result in (context(), command(tmp_path, "impact", "/orders")):
        assert "/orders" in result and "/also1" not in result
        assert "Gap: shared dependency with at least 5 consumers" in result
    assert "Gap:" not in command(tmp_path, "impact", "StatusBadge")


def test_inline_graphql_operations_link_only_their_enclosing_pages(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    (tmp_path / "web/Orders.tsx").write_text(r"""
export function Orders() {
  const QUERY = "\nquery One { node {id} }"
  useTrackers(QUERY)
  useTrackers(`query Orders { trackers { id } }`)
  send("\rmutation Update { update(id: \"x\") }")
  subscribe('\tsubscription WatchOrders { orders }')
  notify("query results {not valid!")
  send(`query Dynamic { user(id: "${id}") { name } }`)
  notify(custom`query Tagged { orders }`)
  send("query { anonymous }")
}
""")
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        stats = sync_repos(conn, cfg.repos)
        assert stats.warnings == 1  # sample_code's nonliteral import
        orders = compute_impact(conn, cfg, "/orders")
        chain = "\n".join(chain_lines(orders, brief=True))
        for expected in ("One [query]", "Orders [query]", "Update [mutation]", "WatchOrders [subscription]"):
            assert "operation " + expected in chain, chain
        assert "operation One [query] (web:Orders.tsx:3)" in chain
        assert all(name not in chain for name in ("Dynamic", "Tagged", "anonymous"))
        assert [p.route_pattern for p in compute_impact(conn, cfg, "Update").pages] == ["/orders"]
        assert "Update [mutation]" in explain(conn, cfg, "/orders")


@pytest.mark.parametrize(
    "storage", ["localStorage", "sessionStorage", "window.localStorage", "window.sessionStorage"]
)
def test_storage_reads_link_to_editors_without_exposing_private_keys(tmp_path: Path, storage: str) -> None:
    cfg = workspace(tmp_path)
    (tmp_path / "web/Orders.tsx").write_text(f"""
export function Orders() {{
  const active = {storage}.getItem(`panel-size`)
  {storage}.getItem("sessionId")
  {storage}.getItem("prefix" + key)
  return active
}}
""")
    (tmp_path / "web/Invoices.tsx").write_text(f"""
export function Invoices() {{
  {storage}.setItem("panel-size", width)
  {storage}.setItem("apiToken", key)
}}
""")
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        sync_repos(conn, cfg.repos)
        result = compute_impact(conn, cfg, "/orders")
        rules = saved_context(conn, cfg, "/orders")
        assert "/orders reads panel-size" in rules, rules
        assert "Possible editor /invoices writes panel-size width" in rules
        trace = command(tmp_path, "trace", "--setting", "panel-size")
        assert "reads panel-size" in trace and "writes panel-size" in trace, trace
        assert "/orders" in trace and "/invoices" in trace
        for secret in ("sessionId", "apiToken", "prefix"):
            assert secret not in trace + str(result)


def test_storage_editor_must_write_the_same_storage_area(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    (tmp_path / "web/Orders.tsx").write_text(
        'export function Orders(){return window.localStorage.getItem("layout")}'
    )
    editor = tmp_path / "web/Invoices.tsx"
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        for area in ("sessionStorage", "localStorage"):
            editor.write_text(f'export function Invoices(){{{area}.setItem("layout", value)}}')
            sync_repos(conn, cfg.repos)
            for text in (saved_context(conn, cfg, "/orders"), explain(conn, cfg, "/orders")):
                assert ("Possible editor /invoices" in text) == (area == "localStorage"), text


def test_same_file_store_change_agrees_with_full_sync(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    page = tmp_path / "web/Panel.tsx"
    source = """export const rootStore = new RootStore()
export const extraStore = new ExtraStore()
export function Panel(){return rootStore.name}
const route = <Route path="/panel" element={<Panel/>}/>"""
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:

        def readers(store: str) -> list[str]:
            return [p.route_pattern for p in compute_impact(conn, cfg, store).pages]

        page.write_text(source)
        sync_repos(conn, cfg.repos)
        assert readers("rootStore") == ["/panel"]
        assert not readers("extraStore")
        page.write_text(source.replace("rootStore.name", "extraStore.name"))
        for full in (False, True):
            sync_repos(conn, cfg.repos, full=full)
            assert readers("extraStore") == ["/panel"]
            assert not readers("rootStore")


def test_shared_parent_input_cites_one_call_without_adding_pages(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    (tmp_path / "web/App.tsx").write_text("""function readThreshold(){return 5}
function canManageAlarms(){return true}
function audit(){return 0}
function Devices(){return null}
function Alarms(){return null}
function Direct(){return readThreshold()}
function ModulePage(){
  const threshold = readThreshold()
  let copy = audit()
  copy = 2
  return <Routes>
    <Route path="/devices" element={<Devices limit={threshold} aux={copy}/>}/>
    <Route path="/alarms" element={<Alarms limit={threshold} aux={copy} canManage={canManageAlarms()}/>}/>
    <Route path="/direct" element={<Direct/>}/>
  </Routes>
}""")
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        sync_repos(conn, cfg.repos)
        db.put(conn, "knowledge:revision", "10")
        conn.execute("""UPDATE code_nodes
                        SET attrs=replace(attrs,'"shared_input":true','"shared_input":false')
                        WHERE name='ModulePage'""")
        sync_repos(conn, cfg.repos)
        for target, expected in (
            ("readThreshold", ["/direct"]),
            ("canManageAlarms", ["/alarms"]),
            ("audit", []),
        ):
            result = compute_impact(conn, cfg, target)
            assert [p.route_pattern for p in result.pages] == expected and not result.more
            if target != "readThreshold":
                assert "Possible input" not in str(chain_lines(result))
    for mode in ("impact", "context"):
        output = command(tmp_path, mode, "readThreshold")
        assert output.count("Possible input") == 1, output
        assert "Possible input threshold from readThreshold in ModulePage (web:App.tsx:8)" in output


def test_parent_input_follows_a_returned_state_field_only(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    (tmp_path / "web/State.tsx").write_text("""function readLimit(){return 5}
function unrelated(){return 1}
function View(){return null}
function Shell({other}){
  const [page, setPage] = useState(() => {
    const limit = readLimit()
    const ignored = unrelated()
    const skipped = omitted()
    return {limit, ignored}
  })
  return <Routes>
    <Route path="/one" element={<View limit={page.limit} unused={other.ignored} foo={page.skipped}/>}/>
    <Route path="/two" element={<View limit={page.limit} unused={other.ignored} foo={page.skipped}/>}/>
  </Routes>
}
function omitted(){return false}""")
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        sync_repos(conn, cfg.repos)
        result = compute_impact(conn, cfg, "readLimit")
        assert not result.pages and not result.more
        assert "Possible input limit from readLimit in Shell (web:State.tsx:6)" in chain_lines(result)
        for helper in ("unrelated", "omitted"):
            assert "Possible input" not in str(chain_lines(compute_impact(conn, cfg, helper)))


def test_parent_input_is_masked_and_bounded(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    (tmp_path / "web/secret.tsx").write_text("""function loadLimit(){return 5}
function View(){return null}
function TokenPanel(){
  const first = loadLimit()
  const second = loadLimit()
  const local = forOne()
  return <Routes>
    <Route path="/one" element={<View x={first} y={second} a={local} b={local}/>}/>
    <Route path="/two" element={<View x={first} y={second}></View>}/>
  </Routes>
}
function forOne(){return 1}""")
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        chain = chain_lines(compute_impact(conn, cfg, "loadLimit"))
        assert [line for line in chain if line.startswith("Possible input")] == [
            "Possible input first from loadLimit in [withheld] ([withheld])"
        ]
        assert "Gap: additional parent inputs omitted" in chain
        assert "Possible input" not in str(chain_lines(compute_impact(conn, cfg, "forOne")))


def test_only_the_page_reading_the_parent_value_through_a_wrapper(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    (web / "limit.ts").write_text("export function readLimit(){return 5}")
    (web / "Views.tsx").write_text("""export function Wrapper({limit: cutoff}){
  return <Badge minutes={cutoff}/>
}
function Badge({minutes: floor}){
  return <span>{floor}</span>
}
export function Ignored({limit}){return null}""")
    (web / "Shell.tsx").write_text("""import {readLimit as load} from './limit'
import {Wrapper as Screen, Ignored} from './Views'
function Shell(){
  const saved = load()
  return <Routes>
    <Route path="/reader" element={<Screen limit={saved}/>}/>
    <Route path="/ignored" element={<Ignored limit={saved}/>}/>
  </Routes>
}""")
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        sync_repos(conn, cfg.repos)
        impact = compute_impact(conn, cfg, "readLimit")
        assert [p.route_pattern for p in impact.pages] == ["/reader"]
        for path in (impact.pages[0].reason, explain(conn, cfg, "/reader")):
            for part in (
                "readLimit",
                "saved",
                "web:Shell.tsx:4",
                "web:Shell.tsx:6",
                "Wrapper.limit",
                "cutoff",
                "web:Views.tsx:2",
                "Badge.minutes",
                "displays floor",
                "web:Views.tsx:5",
            ):
                assert part in path, path


def test_conditional_route_traces_initial_state_separately_from_a_message(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    (tmp_path / "web/Panel.tsx").write_text("""function readLimit(){return 5}
function App(){
  const [page, setPage] = useState(() => {
    const limit = readLimit()
    return {limit}
  })
  return <Route path="/panel" element={admin ? <Panel saved={page.limit}/> : <p>Denied</p>}/>
}
function Panel({saved}){
  const [field, setField] = useState(String(saved))
  return <input value={field}/>
}""")
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        result = compute_impact(conn, cfg, "readLimit")
        assert [p.route_pattern for p in result.pages] == ["/panel"]
        for text in (result.pages[0].reason, explain(conn, cfg, "/panel")):
            assert "initial state page.limit" in text and "String(saved)" in text and "message" not in text


def test_shared_parser_corroborates_a_reader_but_cannot_establish_one(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    (tmp_path / "web/readers.tsx").write_text("""function parse(x){return +x}
function readLimit(){return parse(localStorage.getItem('limit'))}
function Simple({limit}){return <i>{limit}</i>}
function Other(){return parse('0')}
function Both({limit}){return parse(limit)}
function App(){
  const limit = readLimit()
  return <Routes>
    <Route path="/a" element={<Simple limit={limit}/>}/>
    <Route path="/b" element={<Other limit={limit}/>}/>
    <Route path="/z" element={<Both limit={limit}/>}/>
  </Routes>
}""")
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        first, second, candidate = compute_impact(conn, cfg, "readLimit").pages
        assert first.route_pattern == "/z" and "parse(limit)" in first.reason
        assert second.route_pattern == "/a" and "displays limit" in second.reason
        assert candidate.route_pattern == "/b" and candidate.reason.startswith("shared ")
        assert any("parse(limit)" in p.reason for p in compute_impact(conn, cfg, "limit").pages)


@pytest.mark.parametrize(
    ("assign", "body"),
    [
        ("let saved = readLimit(); saved = 3", "return <b>{amount}</b>"),
        ("const saved = readLimit()", "amount = 3; return <b>{amount}</b>"),
        ("const saved = readLimit()", "return rows.map(amount => <b>{amount}</b>)"),
        ("const saved = readLimit()", "if (ready) { const amount = 5; return <b>{amount}</b> }"),
        ("const saved = readLimit()", "return <Unknown limit={amount}/>"),
        ("const saved = readLimit()", "return <Sibling limit={amount} {...other}/>"),
    ],
)
def test_input_stops_at_an_unverified_binding(tmp_path: Path, assign: str, body: str) -> None:
    cfg = workspace(tmp_path)
    (tmp_path / "web/App.tsx").write_text(f"""function readLimit(){{return 5}}
function Panel({{limit: amount}}){{{body}}}
function Sibling({{limit}}){{return <b>{{limit}}</b>}}
function App(){{
  {assign}
  return <Route path="/panel" element={{<Panel limit={{saved}}/>}}/>
}}""")
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        result = compute_impact(conn, cfg, "readLimit")
        assert not result.pages
        for output in ("\n".join(chain_lines(result)), explain(conn, cfg, "/panel")):
            assert "Gap: unresolved input" in output and "web:App.tsx:6" in output


def test_edited_reader_and_alias_match_a_fresh_map(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    source = """import {Wrapper} from './Wrapper'
function readLimit(){return 5}
function other(){return 3}
function Shell(){
  const value = readLimit()
  return <Route path="/reader" element={<Wrapper limit={value}/>}/>
}"""
    wrapper = """import {Badge} from './Badge'
export function Wrapper({limit: amount}){
  return <Badge field={amount}/>
}"""
    badge = """export function Badge({field: minutes}){
  return <span>{minutes}</span>
}"""
    (web / "Wrapper.tsx").write_text(wrapper)
    (web / "Shell.tsx").write_text(source)

    with closing(db.connect(tmp_path / "state.db")) as conn:
        for file, text, expected in (
            ("Badge", badge, "displays minutes"),
            ("Shell", source.replace("return 5", "return other() + 1"), "displays minutes"),
            ("Badge", badge.replace("minutes", "cutoff"), "displays cutoff"),
            (
                "Badge",
                "export function Badge(props){const alias=props.field;return <i>{alias}</i>}",
                "displays alias",
            ),
            ("Badge", badge.replace("{minutes}", "5"), ""),
            ("Wrapper", wrapper.replace("<Badge field={amount}/>", "<i>{amount}</i>"), "displays amount"),
        ):
            (web / f"{file}.tsx").write_text(text)
            sync_repos(conn, cfg.repos)
            result = compute_impact(conn, cfg, "readLimit")
            with closing(db.connect(tmp_path / "fresh.db")) as fresh:
                sync_repos(fresh, cfg.repos, full=True)
                cold = compute_impact(fresh, cfg, "readLimit")
                assert (result.pages, chain_lines(result)) == (cold.pages, chain_lines(cold))
            trace = explain(conn, cfg, "/reader")
            if expected:
                assert expected in result.pages[0].reason and expected in trace
            else:
                assert not result.pages and "unresolved input" in trace


@pytest.mark.parametrize(("parameter", "spread"), [("", "{...other}"), ("readLimit", ""), ("Panel", "")])
def test_overridden_route_value_does_not_confirm_reader(tmp_path: Path, parameter: str, spread: str) -> None:
    cfg = workspace(tmp_path)
    (tmp_path / "web/source.tsx").write_text(f"""function readLimit(){{return 5}}
function Panel({{limit}}){{return <i>{{limit}}</i>}}
function Shell({parameter}){{
  const saved = readLimit()
  return <Route path="/reader" element={{<Panel limit={{saved}} {spread}/>}}/>
}}""")
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        assert not compute_impact(conn, cfg, "readLimit").pages
        assert "unresolved input" in explain(conn, cfg, "/reader")


def test_reader_explains_where_the_component_limit_stops_a_cycle(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    (tmp_path / "web/cycle.tsx").write_text("""function readLimit(){return 5}
function First({limit}){return <Second value={limit}/>}
function Second({value}){return <First limit={value}/>}
function App(){
  const saved = readLimit()
  return <Route path="/loop" element={<First limit={saved}/>}/>
}""")
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        result = compute_impact(conn, cfg, "readLimit")
        assert not result.pages
        for output in ("\n".join(chain_lines(result)), explain(conn, cfg, "/loop")):
            assert "6 components" in output and "First.limit" in output


def test_find_keeps_exact_readers_visible_when_many_pages_share_an_input(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    routes = "".join(f'<Route path="/list{i}" element={{<List limit={{limit}}/>}}/>' for i in range(12))
    (tmp_path / "web/Reader.tsx").write_text(f"""function readLimit(){{return 5}}
function saveLimit(){{return 1}}
function useRows(){{return 4}}
function List({{limit}}){{const count=useRows();return <i>{{limit}}{{count}}</i>}}
function Ignore(){{return saveLimit()}}
function Screen(){{
  const limit = readLimit()
  return <Routes>{routes}<Route path="/ignore" element={{<Ignore limit={{limit}}/>}}/></Routes>
}}""")
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        text = explain(conn, cfg, TraceQuery("readLimit", kind="phrase"))
        assert "web:Reader.tsx#readLimit" in text
        assert {s.split()[0] for s in text.splitlines() if s.startswith("/")} == {
            f"/list{i}" for i in range(12)
        }
        assert len(text.encode()) <= 1200
        writer = explain(conn, cfg, TraceQuery("saveLimit", kind="phrase"))
        assert "/ignore" in writer and "/list" not in writer
        helper = explain(conn, cfg, TraceQuery("useRows", kind="phrase"))
        assert {s.split()[0] for s in helper.splitlines() if s.startswith("/")} == {
            f"/list{i}" for i in range(12)
        }
        assert "name match" in helper and "  input" not in helper


def test_a_shared_step_past_the_reported_depth_never_stops_a_lookup(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    steps = [f"export function a{i}(){{return a{i + 1}()}}" for i in range(6)]
    (tmp_path / "web/steps.ts").write_text("\n".join([*steps, "export function a6(){return 1}"]))
    (tmp_path / "web/Pay.tsx").write_text(
        'import {a0,a4,a5,a6} from "./steps"\nexport function Form(){return a0()}\n'
        "export function Total(){return a4()+a5()+a6()}\n"
        "export function Pay(){return <><Form/><Total/></>}\n"
        "const pay=<Route path='/pay' element={<Pay/>}/>\n"
    )
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        sync_repos(conn, cfg.repos)
    for target in ("a0", "Form", "web:steps.ts", "/pay"):
        for name in ("impact", "context"):
            assert "/pay" in command(tmp_path, name, target)
        assert "/pay" in command(tmp_path, "context", target, "--inventory")
