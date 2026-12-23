"""Synthetic app. Every route, document and service lives inside a temporary workspace."""

import re
from contextlib import closing
from pathlib import Path
from typing import Literal

import pytest

from dokimos.codemap.sync import sync_repos
from dokimos.codemap.trace import TraceQuery
from dokimos.codemap.ts import Projects
from dokimos.core.config import load_config
from dokimos.store import codemap_store as store
from dokimos.store import db
from dokimos.store.codemap_store import SyncResult, check_workspace, compute_impact
from dokimos.surface.map_report import chain_lines
from sample_code import command, explain, sync_peak, workspace


def write(root: Path, path: str, text: str) -> Path:
    file = root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text)
    return file


def app(root: Path) -> Path:
    workspace(root)
    web = root / "web"
    write(web, "lib/tsconfig.json", '{"extends":"../tsconfig.base.json"}')
    write(web, "routes.tsx", "")
    write(
        web,
        "tsconfig.base.json",
        """{
      // literal /* patterns
      "compilerOptions":{"baseUrl":".","paths":{
        "pages/*":["apps/site/src/pages/*"],"shared/*":["lib/*"],"@lib":["lib/index"],
      }}, /* end */
    }""",
    )
    write(
        web,
        "apps/site/tsconfig.json",
        """{"extends":"../../tsconfig.base.json","files":[],"include":[],
        "references":[{"path":"./tsconfig.app.json"},{"path":"./tsconfig.spec.json"},]}""",
    )
    write(web, "apps/site/tsconfig.spec.json", '{"extends":"./tsconfig.json","include":["src"]}')
    write(web, "apps/site/tsconfig.app.json", '{"extends":"./tsconfig.json","include":["src/**/*"]}')
    write(
        web,
        "apps/site/src/routes.tsx",
        """
    const Orders=Wrapper(lazy(()=>import('pages/Area/Orders')))
    const views=[{path:'/orders',element:<Orders/>,children:[{path:':id',element:null}]}]
    """,
    )
    write(web, "lib/test/Orders.ts", "export class Orders { show(){return <Decoy/>} } function Decoy(){}")
    write(
        web,
        "apps/site/src/pages/Area/Orders.tsx",
        """
    import {Leaf} from '@lib'
    function OrdersInner(){return ready && <Leaf/>}
    export default withPermission(OrdersInner,'view')
    """,
    )
    write(web, "lib/index.ts", "export {Leaf} from './Leaf'")
    write(
        web,
        "lib/Leaf.tsx",
        """import {openItem} from 'shared/action'
        export function Leaf(){return <button onClick={openItem}>{row.label}</button>}""",
    )
    write(web, "lib/action.ts", "export function openItem(){fetch('/api/details')}")
    return web


def test_upgrade_and_aliases(tmp_path: Path) -> None:
    web = app(tmp_path)
    cfg = load_config(tmp_path / ".dokimos/config.toml")
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:

        def sync() -> SyncResult:
            return sync_repos(conn, cfg.repos)

        def ask() -> str:
            return explain(conn, cfg, TraceQuery("/orders", focus="Leaf"))

        first = sync()
        assert first.unresolved == 0
        db.put(conn, "knowledge:revision", "2")
        with pytest.raises(ValueError, match="Refresh"):
            check_workspace(conn, cfg)
        assert sync().parsed == first.files - first.test_files
        assert sync().parsed == 0
        trace = ask()
        for fact in (
            "wrapped component, permission unverified",
            "if ready",
            "requests /api/details",
            "Focus web:lib/Leaf",
        ):
            assert fact in trace, trace
        for mode in ("impact", "context"):
            text = command(tmp_path, mode, "Leaf")
            assert "/orders" in text and "[tentative: wrapped component, permission unverified]" in text, text
            assert "/orders" not in command(tmp_path, mode, "Decoy")
        assert "wrapped component" in command(
            tmp_path, "trace", "--focus", "component:web:lib/Leaf.tsx#Leaf", "/orders"
        )
        before = db.meta(conn, "knowledge:generation")
        write(web, "manual.md", "ignored")
        assert sync().parsed == 0 and db.meta(conn, "knowledge:generation") == before
        config = web / "tsconfig.base.json"
        original = config.read_text()
        config.write_text(original.replace("lib/*", "outside/*"))
        sync()
        assert "configured alias unresolved" in ask() and "requests /api/details" not in ask()
        assert "alias=1" in command(tmp_path, "map", "unresolved", "--source", "1")
        config.write_text(original)
        sync()
        assert "requests /api/details" in ask()
        write(web, "lib/index.ts", "export * from './Leaf'")
        sync()
        assert "requests /api/details" in ask()
        write(web, "lib/index.ts", "export * from './loop'")
        write(web, "lib/loop.ts", "export * from './index'")
        sync()
        assert "export cycle" in command(tmp_path, "map", "unresolved", "--source", "1")
        assert "Focus web:lib/Leaf" not in ask()


@pytest.mark.parametrize(
    "line",
    [
        "",
        "const OrdersDoc=gql`query Orders { orders }`",
        "export function useOrders(){}",
        "export function orders(){}",
    ],
)
@pytest.mark.parametrize("local", [True, False])
def test_exact_imports(tmp_path: Path, line: str, local: bool) -> None:
    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    body = "export function Orders(){return <Leaf/>}\nfunction Leaf(){return <b/>}\n" + line
    write(web, "Orders.tsx", "" if local else body)
    write(
        web,
        "routes.tsx",
        (body if local else "import {Orders} from './Orders'")
        + "\nconst r=<Route path='/orders' element={<Orders/>}/>",
    )
    with closing(db.connect(tmp_path / "map.db")) as conn:
        assert sync_repos(conn, cfg.repos).unresolved == 0
        assert "Component Leaf" in explain(conn, cfg, TraceQuery("/orders", focus="Leaf"))
        assert compute_impact(conn, cfg, "Leaf").pages[0].route_pattern == "/orders"


def test_default_swap_and_reexport(tmp_path: Path) -> None:
    web = app(tmp_path)
    file = web / "apps/site/src/pages/Area/Orders.tsx"
    file.unlink()
    write(file.parent, "Orders/index.ts", "export {default} from '../Screen'")
    target = write(file.parent, "Screen.tsx", "function One(){} function Two(){} export default One")
    for selected in ("One", "Two"):
        target.write_text(target.read_text().replace("default One", "default " + selected))
        command(tmp_path, "map", "sync")
        text = command(tmp_path, "trace", "/orders")
        assert "Component " + selected in text, text
        command(tmp_path, "map", "sync", "--full")
        assert text.split(" ms=")[0] == command(tmp_path, "trace", "/orders").split(" ms=")[0]


def documents(web: Path) -> Path:
    fragment = "export const OrderFragmentDoc=gql`fragment Order on Order { id status }`"
    op = "query Orders($id:Int!){ orders(id:$id){ ...Order } }"
    write(web, "lib/fragments.ts", fragment)
    write(
        web,
        "lib/hand.ts",
        "import {OrderFragmentDoc} from 'shared/fragments'\n"
        + "export const OrdersQueryDoc=gql`\n${\nOrderFragmentDoc\n}\n"
        + op
        + "`",
    )
    generated = write(
        web,
        "__generated__/graphql.ts",
        "import * as Client from 'client-lib'\n"
        + fragment
        + "\nexport const OrdersDocument=gql`"
        + op
        + "\n${OrderFragmentDoc}`\n"
        + "\n".join(
            "export function useOrders"
            + mode
            + "Query(opts){return Client.use"
            + mode
            + "Query<Data, Vars>(OrdersDocument,opts)}"
            for mode in ("", "Lazy", "Suspense")
        ),
    )
    write(
        web.parent,
        "api/Queries.cs",
        """
    [ExtendObjectType(OperationTypeNames.Query)]
    public class OrderQueries {
    public async Task<OrderDto> GetOrders([Service] IService service)=> await service.List(); }
    """,
    )
    write(web.parent, "api/Decoy.cs", "public class Wrong {public string GetOrders()=>null;}")
    return generated


def test_documents(tmp_path: Path) -> None:
    web = app(tmp_path)
    generated = documents(web)
    cfg = load_config(tmp_path / ".dokimos/config.toml")
    with closing(db.connect(tmp_path / "map.db")) as conn:

        def trace() -> str:
            return explain(conn, cfg, "/orders")

        for name in (
            "useOrdersQuery",
            "useOrdersLazyQuery",
            "useOrdersSuspenseQuery",
            "OrdersDocument",
            "OrdersQueryDoc",
        ):
            hand = name == "OrdersQueryDoc"
            source = "shared/hand" if hand else "__generated__/graphql"
            call = name + "(opts)" if name.startswith("use") else "useQuery(" + name + ",opts)"
            write(web, "lib/Leaf.tsx", f"import {{{name}}} from '{source}'\nexport function Leaf(){{{call}}}")
            sync_repos(conn, cfg.repos)
            out = trace()
            for fact in (
                "Candidate resolver GetOrders (api:Queries.cs",
                "Candidate operation Orders",
                "Candidate fragment Order",
                "web:lib/hand.ts:6" if hand else "web:__generated__/graphql.ts:3",
            ):
                assert fact in out, out
            assert ("web:lib/fragments.ts:1" in out) == hand
            assert not compute_impact(conn, cfg, "api:Decoy.cs").pages
            assert compute_impact(conn, cfg, "api:Queries.cs").pages
        conn.execute("UPDATE code_nodes SET attrs='' WHERE rel_path='Queries.cs'")
        assert "resolver binding unverified" in trace()
        assert not compute_impact(conn, cfg, "api:Decoy.cs").pages
        sync_repos(conn, cfg.repos, full=True)
        generated.write_text(generated.read_text().replace("id status", "id price"))
        assert sync_repos(conn, cfg.repos).parsed == 1
        assert "web:lib/fragments.ts:1" in trace()


def test_paged_gaps(tmp_path: Path) -> None:
    web = app(tmp_path)
    file = write(web, "Panels.tsx", "\n".join(f"function LanternPanel{i}(){{}}" for i in range(17)))
    command(tmp_path, "map", "sync")
    out = command(tmp_path, "find", "Lantern Panel")
    cursor = ""
    seen = []
    while True:
        assert len(out.encode()) <= 1200
        seen += re.findall(r"No mapped render for [^\n]+", out)
        more = re.search(r"--gaps (\S+)", out)
        if not more:
            break
        cursor = more[1]
        assert len(seen) < 17
        out = command(tmp_path, "find", "--gaps", cursor, "--", "Lantern Panel")
    assert cursor
    assert len(set(seen)) == len(seen) == 17
    assert "Restart" in command(tmp_path, "find", "--gaps", cursor, "Lantern")
    file.write_text(file.read_text() + "\n")
    command(tmp_path, "map", "sync")
    assert "Restart" in command(tmp_path, "find", "--gaps", cursor, "Lantern Panel")


@pytest.mark.parametrize("failure", ["limit", "wide", "external", "dynamic", "conflict", "cycle", "blocked"])
def test_barrel_gap(tmp_path: Path, failure: str) -> None:
    web = app(tmp_path)
    if failure == "wide":
        body = "\n".join(f"export * from './branch{i}'" for i in range(65))
        for i in range(65):
            write(web, f"lib/branch{i}.ts", f"export const value{i}=0")
    elif failure == "limit":
        body = "export * from './step0'"
        for i in range(9):
            write(web, f"lib/step{i}.ts", f"export * from './step{i + 1}'")
    elif failure == "conflict":
        write(web, "lib/other.tsx", "export function Leaf(){}")
        body = "export * from './Leaf';export * from './other'"
    else:
        body = {
            "external": "export * from 'pkg'",
            "dynamic": "module.exports=load()",
            "cycle": "export * from './index'",
            "blocked": "export * from '../../lib/Leaf'",
        }[failure]
    write(web, "lib/index.ts", body)
    cfg = load_config(tmp_path / ".dokimos/config.toml")
    with closing(db.connect(tmp_path / "state.db")) as conn:
        for full in (False, False, True):
            assert sync_repos(conn, cfg.repos, full).unresolved == 0
            answer = explain(conn, cfg, "/orders")
            assert "configured alias unresolved" in answer and "Component Leaf" not in answer, answer
            assert not compute_impact(conn, cfg, "Leaf").pages
            assert "no matching export" not in answer


def test_namespace_and_breakdown(tmp_path: Path) -> None:
    web = app(tmp_path)
    write(web, "lib/empty.ts", "export type State = string")
    src = write(
        web,
        "lib/Leaf.tsx",
        """import * as x from './empty'
import * as y from 'shared/empty'
import * as z from 'lib/empty'
import * as external from 'react'
export function Leaf(){return [x,y,z,external]}""",
    )
    assert "unresolved=0" in command(tmp_path, "map", "sync")
    for change, reason in (
        ("missing", "no local target"),
        ("ambiguous", "multiple candidates"),
        ("blocked", "outside root"),
    ):
        if change == "missing":
            (web / "lib/empty.ts").unlink()
        elif change == "ambiguous":
            write(web, "lib/empty.ts", "")
            write(web, "lib/empty/index.ts", "")
        else:
            src.write_text(
                src.read_text()
                .replace("./empty", "../../empty")
                .replace("shared/empty", "shared/../../empty")
            )
        result = command(tmp_path, "map", "sync")
        assert "unresolved=1" in result and reason in result, result
        rows = command(tmp_path, "map", "unresolved", "--source", "1")
        assert "alias=" in rows and "unresolved=1" in rows and str(web) not in rows


def test_resolver_registration(tmp_path: Path) -> None:
    web = app(tmp_path)
    documents(web)
    write(
        web,
        "lib/Leaf.tsx",
        """import {useOrdersQuery} from '__generated__/graphql'
export function Leaf(){ useOrdersQuery() }""",
    )
    cfg = load_config(tmp_path / ".dokimos/config.toml")
    queries = tmp_path / "api/Queries.cs"
    original = queries.read_text()
    queries.write_text(original.replace("[ExtendObjectType(OperationTypeNames.Query)]", ""))
    with closing(db.connect(tmp_path / "state.db")) as conn:
        for name, expected in (("OrderQueries", "Queries"), ("Wrong", "Decoy"), ("", "")):
            startup = tmp_path / "api/Startup.cs"
            if name:
                startup.write_text(f"services.AddGraphQLServer().AddType<{name}>();")
            else:
                startup.unlink()
            for full in (False, True):
                sync_repos(conn, cfg.repos, full)
                for target in ("Queries", "Decoy"):
                    assert bool(compute_impact(conn, cfg, f"api:{target}.cs").pages) == (expected == target)
        queries.write_text(original.replace("Names.Query", "Names.Mutation"))
        sync_repos(conn, cfg.repos)
        assert not compute_impact(conn, cfg, "api:Queries.cs").pages
        assert "Candidate resolver GetOrders (api:Queries" not in explain(conn, cfg, "/orders")


def test_same_operation_name(tmp_path: Path) -> None:
    web = app(tmp_path)
    write(
        web,
        "lib/Leaf.tsx",
        """
const First=gql`query List { orders }`
const Second=gql`query List { archive }`
export function Leaf(){return useQuery(First)}
""",
    )
    command(tmp_path, "map", "sync")
    answer = command(tmp_path, "trace", "/orders")
    assert "ambiguous document" in answer and "resolver" not in answer, answer


def test_continuation_limits(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    with closing(db.connect(tmp_path / "state.db")) as conn:
        for short, count in ((False, 6), (False, 7), (False, 17), (True, 2), (True, 3), (True, 17)):
            kind: Literal["route", "phrase"]
            if short:
                # Unmapped primary phrase components produce compact (1200B, 2-per-page) replies.
                code = "\n".join(f"export function Notice{i:02}Panel(){{return null}}" for i in range(count))
                write(web, "routes.tsx", code)
                target, kind = "Notice Panel", "phrase"
                pattern = r"No mapped render for \S+"
                cap = 1200
            else:
                reads = "".join(f'readSetting("notice_{i:02}_{"x" * 40}");' for i in range(count))
                write(
                    web,
                    "routes.tsx",
                    f"const r=<Route path='/orders' element={{<Main/>}}/>\n"
                    f"function Main(){{{reads}return null}}",
                )
                target, kind = "/orders", "route"
                pattern = r"No indexed writer for notice_\d+_\w+"
                cap = 3000
            sync_repos(conn, cfg.repos)
            cursor = None
            seen: list[str] = []
            for _ in range(20):
                page = explain(conn, cfg, TraceQuery(target, kind=kind, cursor=cursor))
                assert len(page.encode()) <= cap, (short, count, len(page.encode()), page)
                seen.extend(re.findall(pattern, page))
                match = re.search(r"--gaps (\S+)", page)
                if not match:
                    break
                cursor = match[1]
            assert len(seen) == len(set(seen)) == count, (short, count, seen)


def test_project_selection(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    write(web, "routes.tsx", "")
    write(web, "tsconfig.base.json", '{"compilerOptions":{"baseUrl":".","paths":{"ui/*":["common/*"]}}}')
    config = write(
        web,
        "app/tsconfig.json",
        '{"extends":"../tsconfig.base.json","compilerOptions":{"paths":{"ui/*":["common/*"]}}}',
    )
    write(
        web,
        "app/src/view.tsx",
        """import {Link} from 'react'
import {Card} from 'ui/Card'
const route=<Route path="/view" element={<Card/>}/>""",
    )
    for prefix in ("", "app/", "app/src/"):
        write(web, prefix + "common/Card.tsx", "export function Card(){return null}")
    with closing(db.connect(tmp_path / "state.db")) as conn:
        for expected in ("common/Card.tsx", "app/common/Card.tsx", "app/src/common/Card.tsx"):
            if expected == "app/common/Card.tsx":
                config.write_text('{"extends":"../tsconfig.base.json","compilerOptions":{"baseUrl":"."}}')
            elif expected == "app/src/common/Card.tsx":
                write(
                    web,
                    "app/src/tsconfig.json",
                    '{"compilerOptions":{"paths":{"ui/*":["common/*"],"*":["types/*"]}}}',
                )
            for full in (False, True):
                sync_repos(conn, cfg.repos, full)
                result = explain(conn, cfg, "/view")
                assert "web:" + expected in result and "configured alias" not in result, result
        write(web, "app/src/tsconfig.json", '{"extends":"./tsconfig.json"}')
        sync_repos(conn, cfg.repos)
        assert "unsupported project config" in explain(conn, cfg, "/view")


def test_git_generated_eligibility(tmp_path: Path) -> None:
    from sample_code import fixture_git

    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    generated = documents(web)
    fixture_git(web, "status", "--short")
    with closing(db.connect(tmp_path / "state.db")) as conn:
        initial = sync_repos(conn, cfg.repos)
        write(web, ".gitignore", "__generated__/\n")
        assert sync_repos(conn, cfg.repos).files == initial.files - 1
        fixture_git(web, "add", "-f", str(generated.relative_to(web)))
        assert sync_repos(conn, cfg.repos).files == initial.files
        assert "No mapped render" not in explain(conn, cfg, TraceQuery("Order Fragment", kind="phrase"))


def test_source_summary(tmp_path: Path) -> None:
    workspace(tmp_path)
    settings = tmp_path / ".dokimos/config.toml"
    with settings.open("a") as f:
        for i in range(24):
            path = f"root{i}"
            f.write(f'\n[[repos]]\nid="{path}"\nroot="{path}"\nrole="backend"\n')
            name = {0: "only.md", 1: "Only.java", 2: "Only.cs"}.get(i, "remote.ts")
            write(tmp_path, path + "/" + name, "class Only{}" if i < 3 else "import(foo)")
    out = command(tmp_path, "map", "sync")
    assert "Source 4 files=0 nodes=0" in out and "Source 5 files=0 nodes=0" in out
    assert "Note: Source 4 not indexed md=1" in out and "Gap: Source 5 not indexed java=1" in out
    assert "Source 6 unsupported" not in out
    assert "Source 6 files=1 nodes=0" in out and "7 additional source summaries omitted" in out
    assert "unresolved=22" in out.splitlines()[1]
    assert "2 groups omitted. Visible unresolved=20 alias=0. Omitted unresolved=2 alias=0." in out
    assert "Source 24 ts unresolved=1" in command(tmp_path, "map", "unresolved", "--source", "24")
    (tmp_path / "root23").rename(tmp_path / "offline")
    assert "Gap: Source 27 (root23) offline" in command(tmp_path, "map", "sync")
    assert "Gap: Source 27 (root23) offline" in command(tmp_path, "map", "unresolved", "--source", "27")


def test_setup_reports_unsupported_expressions_until_fixed(tmp_path: Path) -> None:
    workspace(tmp_path)
    source = tmp_path / "web/private-marker.ts"
    source.write_text("export function choose(){ switch(x){ default:return y } }")
    for parsed in (9, 0):
        summary = command(tmp_path, "map", "sync")
        assert (
            f"parsed={parsed}" in summary
            and "Note: Source 1 dynamic expressions not summarized in 1 file" in summary
        )
        assert "private-marker" not in summary
    source.write_text("export function choose(){ return y }")
    assert "dynamic expressions" not in command(tmp_path, "map", "sync")


def test_multidocument_scale_and_cycle(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    write(
        web,
        "Orders.tsx",
        """import { useListQuery } from './generated'
export function Orders(){useListQuery()}""",
    )
    write(
        web,
        "generated.ts",
        """
const ADoc=gql`fragment A on Row { ...B } ${BDoc}`
const BDoc=gql`fragment B on Row { ...A } ${ADoc}`
const ListDocument=gql`query List { rows { ...A } } ${ADoc}`
export function useListQuery(){return Client.useQuery(ListDocument)}
"""
        + "\n".join(f"export const Copy{i}=gql`query Fetch{i} {{ item{i} }}`" for i in range(270)),
    )
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        assert sync_repos(conn, cfg.repos).parsed == 0
        out = explain(conn, cfg, "/orders")
        assert "cyclic fragment" in out and "Candidate operation List" in out and "Fetch" not in out, out


@pytest.mark.parametrize("specifier", ["./Leaf.js", "./Leaf.jsx", "./"])
def test_static_barrel_spelling(tmp_path: Path, specifier: str) -> None:
    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    write(web, "index.ts", "export * from './dom';export * from './Leaf';export * from './other'")
    write(web, "dom.ts", "export function body(){return <HTMLElement>document.body}")
    write(web, "other.ts", "export default unknown(x,y)")
    write(web, "Leaf.tsx", "export function Leaf(){}")
    write(
        web,
        "routes.tsx",
        f"import {{Leaf}} from '{specifier}';const r=<Route path='/leaf' element={{<Leaf/>}}/>",
    )
    with closing(db.connect(tmp_path / "state.db")) as conn:
        assert sync_repos(conn, cfg.repos).unresolved == 0
        assert "Component Leaf" in explain(conn, cfg, TraceQuery("/leaf", focus="Leaf"))
        assert compute_impact(conn, cfg, "Leaf").pages


def test_lazy_guard_and_named_path(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    write(
        web,
        "Page.tsx",
        "export function Inner(){fetch('/details')}\nexport default withPermission(Inner,'view')",
    )
    for fn in ("lazy", "React.lazy"):
        write(
            web,
            "routes.tsx",
            f"""import {{Inner as Plain}} from './Page'
const Lazy={fn}(()=>import('./Page'))
function Main(){{return ready && <Lazy value={{item}}/>}}
const routes=<><Route path='/guard' element={{<Main/>}}/><Route path='/plain' element={{<Plain/>}}/></>""",
        )
        with closing(db.connect(tmp_path / "state.db")) as conn:
            sync_repos(conn, cfg.repos)
            out = explain(conn, cfg, TraceQuery("/guard", focus="Inner"))
            assert "permission unverified at web:Page.tsx:2" in out and "if ready" in out, out
            assert "wrapped component" not in explain(conn, cfg, TraceQuery("/plain", focus="Inner"))
            conn.execute("UPDATE code_nodes SET attrs=? WHERE name='Inner'", ("x" * 65537,))
            assert "oversized" in explain(conn, cfg, "/guard")
            sync_repos(conn, cfg.repos, full=True)


def test_imported_hook_document(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    write(
        web,
        "routes.tsx",
        """import {useOrdersQuery} from './hooks'
function View(){useOrdersQuery();return null}
const r=<Route path='/orders' element={<View/>}/>""",
    )
    write(
        web,
        "docs.ts",
        """export const Doc=gql`# café
query Orders{orders{...A ...B}} fragment A on Order{id} ${B}`
export const B=gql`fragment B on Order{status}`""",
    )
    with closing(db.connect(tmp_path / "state.db")) as conn:
        for body in (
            "useQuery(Doc)",
            "useQuery(ok ? Doc : Other)",
            "useQuery((ok ? Doc : Other))",
            "useQuery(Doc as Document)",
            "useQuery(Doc!)",
            "useQuery((Doc))",
        ):
            write(
                web,
                "hooks.ts",
                f"import {{Doc}} from './docs';export function useOrdersQuery(){{return {body}}}",
            )
            for full in (False, True):
                assert sync_repos(conn, cfg.repos, full).unresolved == 0
                out = explain(conn, cfg, "/orders")
                if "?" in body:
                    assert "computed operation document" in out, out
                else:
                    for fact in (
                        "calls useOrdersQuery",
                        "Candidate operation Orders",
                        "Candidate fragment A",
                        "Candidate fragment B",
                    ):
                        assert fact in out, out
                    assert "Focus" in explain(conn, cfg, TraceQuery("/orders", focus="B"))
        write(web, "docs.ts", "export const Doc=gql`query Orders{orders{id}} ${Missing}`")
        sync_repos(conn, cfg.repos)
        assert "unresolved fragment interpolation" in explain(conn, cfg, "/orders")


@pytest.mark.parametrize("marker", ['("Query")', "(typeof(Query))", "<Query>", "(OperationTypeNames.Query)"])
def test_marker_variants(marker: str) -> None:
    from dokimos.codemap import csharp

    data = csharp.extract(f"""[ExtendObjectType{marker}] public class OrderQueries{{
 public string GetOrders([Service] IService a,[Service] IOther b)=>null;}}
class Startup{{void Configure(){{server.AddType<Ns.OrderQueries>();}}}}""")
    assert any(x.kind == "resolver" and x.category == "query" for x in data)
    assert any(x.kind == "registration" and x.name == "OrderQueries" for x in data)


def test_warm_hook_errors(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    write(
        web,
        "routes.tsx",
        "import {useOrdersQuery} from './generated';export function Main(){useOrdersQuery()}",
    )
    with closing(db.connect(tmp_path / "state.db")) as conn:
        target = web / "generated.ts"
        for exists in (False, True, False):
            if exists:
                target.write_text("export function useOrdersQuery(){return other()}")
            elif target.exists():
                target.unlink()
            states = []
            for full in (False, True):
                stats = sync_repos(conn, cfg.repos, full)
                states.append(
                    (
                        stats.unresolved,
                        conn.execute("SELECT attrs FROM code_nodes WHERE name='Main'").fetchone()[0],
                    )
                )
            assert states[0] == states[1]


def test_base_only_and_escape(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    write(
        web,
        "routes.tsx",
        """import {Leaf as Child} from 'ui/Leaf'
import {openItem} from 'actions'
import {Button} from 'react'
function Main(){return ready && <Child onClick={openItem}/>}
const r=<Route path='/orders' element={<Main/>}/>""",
    )
    write(web, "src/ui/Leaf.tsx", "export function Leaf(){return null}")
    write(tmp_path, "api/Leaf.tsx", "export function Leaf(){return <Decoy/>} function Decoy(){}")
    write(web, "src/actions.ts", "export function openItem(){fetch('/clicked')}")
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        for target in ("", "../../api/*", "missing/*"):
            mapping = ',"paths":{"ui/*":["' + target + '"]}' if target else ""
            write(web, "tsconfig.json", '{"compilerOptions":{"baseUrl":"src"' + mapping + "}}")
            assert sync_repos(conn, cfg.repos).unresolved == 0
            out = explain(conn, cfg, "/orders")
            if target:
                warning = "configured alias unresolved"
                assert warning in out, out
                for full in (False, True):
                    sync_repos(conn, cfg.repos, full)
                    impact = compute_impact(conn, cfg, "Leaf")
                    assert not impact.pages and chain_lines(impact)[0].startswith(warning)
                    assert warning in command(tmp_path, "context", "Leaf")
                    assert warning not in command(tmp_path, "context", "Decoy")
            else:
                assert "if ready" in out and "requests /clicked" in out, out
            assert not compute_impact(conn, cfg, "Decoy").pages


def test_trace_gap_redaction(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    write(
        tmp_path / "web",
        "routes.tsx",
        "function Main(){return <Missing/>} const r=<Route path='/x' element={<Main/>}/>",
    )
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        sync_repos(conn, cfg.repos)
        conn.execute(
            "INSERT OR REPLACE INTO meta SELECT 'source:links:'||node_id,json_object('issues',json(?)) "
            "FROM code_nodes WHERE name='Main'",
            ('["A","B","C","D","E","F","G","Z password=hidden"]',),
        )
    first = command(tmp_path, "trace", "/x")
    cursor = first.split("--gaps ")[1].split()[0]
    page = command(tmp_path, "trace", "--gaps", cursor, "/x")
    assert "hidden" not in page and "[masked]" in page, page


def test_shortcut_and_private_wrapper_site(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        for file in ("PasswordReset", "pages/123456/Card"):
            write(
                web,
                file + ".tsx",
                "export function Inner(){return <Leaf/>}\nfunction Leaf(){}\n"
                "export default withPermission(Inner)",
            )
            write(
                web,
                "routes.tsx",
                f"""import View from './{file}'
const Lazy=lazy(()=>import('./{file}'))
function Main(){{return React.createElement(View)}}
const routes=[{{path:'/shortcut',element:<Main/>}},{{path:'/lazy',element:<Lazy/>}}]""",
            )
            sync_repos(conn, cfg.repos)
            out = explain(conn, cfg, TraceQuery("/lazy", focus="Leaf"))
            assert "wrapped component, permission unverified at [withheld]" in out, out
            assert "123456" not in out and "PasswordReset" not in out and "[withheld] at" not in out, out
            assert "/shortcut [tentative: wrapped" in command(tmp_path, "context", "Leaf")


def test_http_and_parent_client_scope(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    write(web, "client.ts", "export const useOrderLoader=()=>fetch('/api')")
    write(
        web,
        "routes.tsx",
        """import {useOrderLoader} from './client'
function Main(){useQuery({queryKey:['data'],queryFn:useOrderLoader});return <Leaf/>}
function Leaf(){}
const r=<Route path='/one' element={<Main/>}/>""",
    )
    with closing(db.connect(tmp_path / "map.db")) as conn:
        sync_repos(conn, cfg.repos)
        assert "computed operation" not in explain(conn, cfg, "/one")
        assert compute_impact(conn, cfg, "web:client.ts").pages
        file = web / "routes.tsx"
        file.write_text(
            "const Doc=gql`query MainQuery{orders}`\n"
            + file.read_text().replace(
                "useQuery({queryKey:['data'],queryFn:useOrderLoader})", "useQuery(Doc)"
            )
        )
        sync_repos(conn, cfg.repos)
        assert "Main calls useQuery" in explain(conn, cfg, "/one")
        assert "Main calls useQuery" not in explain(conn, cfg, TraceQuery("/one", focus="Leaf"))


def test_mapped_star_and_type_barrel(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    write(web, "tsconfig.json", '{"compilerOptions":{"baseUrl":"."}}')
    write(
        web,
        "routes.tsx",
        """import {Leaf} from './barrel'
import {Row} from 'types'
function Main(row:Row){return <Leaf/>}
const r=<Route path='/one' element={<Main/>}/>""",
    )
    write(web, "types/index.ts", "export * from './row'")
    write(web, "types/row.ts", "export interface Row {id:number}")
    write(
        web,
        "slice.ts",
        "export function pick(s:string):void;export function pick(s:any){}\n"
        "export const {increment}=actions;register({exportLabel:1});export * as ns from './Badge'",
    )
    write(web, "barrel.ts", "export * from 'slice'")
    with closing(db.connect(tmp_path / "map.db")) as conn:
        for state in ("missing", "found", "ambiguous"):
            if state == "found":
                write(web, "card.tsx", "export function Leaf(){}")
                write(web, "barrel.ts", "export * from 'slice';export * from './card'")
            if state == "ambiguous":
                write(web, "twin.tsx", "export function Leaf(){}")
                write(web, "conflict.ts", "export * from './card'; export * from './twin'")
                write(web, "barrel.ts", "export {Leaf} from 'conflict'")
            for full in (False, True):
                assert sync_repos(conn, cfg.repos, full).unresolved == 0
                out = explain(conn, cfg, "/one")
                assert ("configured alias unresolved" in out) == (state != "found"), out
                assert ("Component Leaf" in out) == (state == "found"), out
                meta = db.meta(conn, "source:aliases")
                assert meta.count("barrel.ts") == int(state != "found") and "routes.tsx" not in meta, meta


def test_warning_files(tmp_path: Path) -> None:
    import msgspec

    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    write(web, "routes.tsx", "")
    write(web, "view.js", "import {cfg} from './options'; function View(){return [cfg,cfg]}")
    write(web, "options.js", "Object.assign(exports,{cfg:2})")
    write(web, "bad.graphql", "query {")
    write(web, "visible.ts", "import(name)")
    write(web, "PasswordReset.ts", "import(name)\nimport(other)")
    write(web, "pages/[id].ts", "import(name)")
    write(tmp_path / "api", "visible.ts", "import(name)\nimport(other)")
    args = ("map", "unresolved", "--source", "1")
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        sync_repos(conn, cfg.repos)
        db.put(
            conn,
            "source:aliases",
            msgspec.json.encode(
                [("web", "auth/token.ts", "no local target"), ("web", "visible.ts", "no local target")]
            ).decode(),
        )
        before = list(conn.iterdump())
        counts = command(tmp_path, *args)
        assert "visible.ts" not in counts and "ts unresolved=4 (nonliteral import)" in counts
        files = command(tmp_path, *args, "--files")
        assert "ts unresolved=1 (nonliteral import) visible.ts" in files
        assert "ts unresolved=3 (nonliteral import) [withheld] files=2" in files
        assert "ts alias=1 (no local target) [withheld] files=1" in files
        assert "js unresolved=1 (unknown) view.js" in files
        assert not any(s in files for s in ("PasswordReset", "[id]", "token.ts", str(web), "./options"))
        assert "unresolved=2 (nonliteral import) visible.ts" in command(
            tmp_path, "map", "unresolved", "--source", "2", "--files"
        )
        selected = command(tmp_path, *args, "--files", "--reason", "GraphQL parse failure")
        assert (
            "bad.graphql" in selected and "could not be parsed" in selected and "visible.ts" not in selected
        )
        empty = command(tmp_path, *args, "--files", "--reason", "export limit")
        assert "No matching" in empty and "lookup limit" in empty
        assert list(conn.iterdump()) == before


def test_summary_boundaries(tmp_path: Path) -> None:
    import msgspec

    from dokimos.surface.map_report import _breakdown

    cfg = workspace(tmp_path)
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        repos = [f"src{i}" for i in range(30)] + ["web"]

        def summary(n: int) -> list[str]:
            aliases = [(f"src{i}", "file.ts", "no local target") for i in range(n)]
            db.put(conn, "source:aliases", msgspec.json.encode(aliases).decode())
            return _breakdown(store.warnings(conn, repos))

        for n in (19, 20):
            rows = summary(n)
            assert len(rows) == n + 1 and "unresolved=1" in rows[-1]
        rows = summary(21)
        assert len(rows) == 21 and "2 groups omitted" in rows[-1]
        assert "Visible unresolved=0 alias=20. Omitted unresolved=1 alias=1." in rows[-1]
        assert "Sources 21, 31. Use map unresolved --source 21" in rows[-1]
        assert "alias=1" in _breakdown(store.warnings(conn, repos, 21), 21)[0]
        assert "unresolved=1" in _breakdown(store.warnings(conn, repos, 31), 31)[0]
        conn.execute("DELETE FROM code_nodes WHERE kind='unresolved'")
        assert not summary(0)
        footer = summary(30)[-1]
        assert "Omitted unresolved=0 alias=10" in footer and "21, 22, 23, 24, 25 and 5 more" in footer


def test_mixed_warning_pages(tmp_path: Path) -> None:
    workspace(tmp_path)
    web = tmp_path / "web"
    write(web, "routes.tsx", "")
    assert "unresolved=0 alias=0 warnings=0" in command(tmp_path, "map", "sync")
    write(web, "tsconfig.json", '{"compilerOptions":{"paths":{"ui/*":["missing/*"]}}}')
    write(web, "alias.ts", "import {a} from 'ui/a'; function first(){return a}")
    write(web, "last.tsx", "import {b} from 'ui/b'; function last(){return b}")
    for i in range(49):
        write(web, f"file{i}.ts", "import {c} from './gone'; function read(){return c}")
    assert "unresolved=49 alias=2 warnings=51" in command(tmp_path, "map", "sync")
    args = ("map", "unresolved", "--source", "1", "--files", "--reason", "no local target")
    first = command(tmp_path, *args)
    assert "1 row remaining across unresolved and alias file groups" in first
    assert first.count("ts alias=1") == 1 and first.count("ts unresolved=1") == 49
    second = command(tmp_path, *args, "--after", first.split("--after ")[1].split()[0])
    assert "tsx alias=1 (no local target) last.tsx" in second and "--after" not in second


def test_endpoint_actions_load_in_one_query(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    write(
        tmp_path / "api",
        "Orders.cs",
        """[Route("api/orders")]
class OrdersController {
  [HttpGet] public string List() => "ok";
  [HttpPost] public string Create() => "ok";
}""",
    )
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        statements: list[str] = []
        conn.set_trace_callback(statements.append)
        try:
            out = explain(conn, cfg, "/api/orders")
        finally:
            conn.set_trace_callback(None)
        assert "GET" in out and "POST" in out
        assert sum("FROM code_nodes WHERE node_id IN" in sql for sql in statements) == 1


def test_spindle_overlap(tmp_path: Path) -> None:
    workspace(tmp_path)
    write(
        tmp_path,
        "web/loom/tsconfig.json",
        '{"include":["*.ts"],"references":[{"path":"./tsconfig.thread.json"}]}',
    )
    other = write(tmp_path, "web/loom/tsconfig.thread.json", '{"include":["*.spec.ts"]}')
    write(tmp_path, "web/loom/coil.spec.ts", 'test("Twist",async()=>{})')
    write(tmp_path, "web/loom/wick.ts", "export const wick=()=>true")
    for pattern, count in (("*.spec.ts", 1), ("*.ts", 2), ("*.ts", 2), ("blank.ts", 0)):
        other.write_text('{"compilerOptions":{"paths":{"@loom":["./wick"]}},"include":["' + pattern + '"]}')
        text = command(tmp_path, "map", "sync")
        assert "unsupported syntax" not in text
        assert (
            f"overlapping project configurations in {count} file" in text
            if count
            else "overlapping project" not in text
        )
    write(tmp_path, "web/loom/wick.ts", "export function ( {")
    assert "parse errors in 1 file" in command(tmp_path, "map", "sync")


def test_sibling_owners(tmp_path: Path) -> None:
    workspace(tmp_path)
    web = tmp_path / "web"
    c = {
        "tsconfig.json": b'{"extends": "./tsconfig.base.json"}',
        "tsconfig.base.json": (
            b'{"compilerOptions": {"baseUrl": ".", "paths": {"@app/ui": '
            b'["libs/ui/src/index.ts"], "@app/features/*": '
            b'["./apps/site/src/app/features/*"], "components/*": '
            b'["./apps/site/src/app/components/*"]}},"exclude":["node_modules","tmp"]}'
        ),
        "apps/site/tsconfig.json": (
            b'{"extends":"../../tsconfig.base.json","files":[],"include":[],'
            b'"references":[{"path":"./tsconfig.app.json"},'
            b'{"path":"./tsconfig.spec.json"},],}'
        ),
        "apps/site/tsconfig.app.json": (
            b'{"extends":"./tsconfig.json","include":["src/**/*.js","src/**/*.jsx",'
            b'"src/**/*.ts","src/**/*.tsx"],"exclude":["src/**/*.spec.ts",'
            b'"src/**/*.spec.tsx","src/**/*.test.ts","src/**/*.test.tsx"]}'
        ),
        "apps/site/tsconfig.spec.json": (
            b'{"extends":"./tsconfig.json","include":["src","jest.config.ts","src/test-setup.ts"]}'
        ),
    }
    f = {
        "apps/site/src/app/pages/Home.tsx": (
            "import {Card} from 'components/Card'; import {Button} from '@app/ui'; "
            "import React from 'react'; export function Home(){ return "
            "<Card><Button/></Card> }"
        ),
        "apps/site/src/app/components/Card.tsx": "export function Card(){ return <div/> }",
        "apps/site/src/app/pages/Home.spec.tsx": "it('renders', () => {})",
        "libs/ui/src/index.ts": "export const Button = () => null",
    }
    for name, data in c.items():
        write(web, name, data.decode())
    for name, src in f.items():
        write(web, name, src)
    home, card, spec, lib = f
    projects = Projects(c, f, set())
    assert [projects.owner(k).error for k in f] == [""] * 4
    options = projects.owner(home)
    assert projects.resolve(home, "components/Card", options) == (card, "", True)
    assert projects.resolve(home, "@app/ui", options) == (lib, "", True)
    assert projects.resolve(home, "react", options) == ("", "", False)
    for flags in (("--full",), ()):
        out = command(tmp_path, "map", "sync", *flags)
        assert "overlapping project" not in out and "ambiguous project" not in command(
            tmp_path, "map", "unresolved", "--source", "1"
        )
    other = "apps/site/tsconfig.spec.json"
    c[other] = (
        b'{"extends":"./tsconfig.json","include":["src"],"compilerOptions":{"paths":{"components/*":["other/*"]}}}'
    )
    write(web, other, c[other].decode())
    projects = Projects(c, f, set())
    assert projects.owner(home).error == "ambiguous project"
    assert not projects.owner(spec).error and not projects.owner(lib).error
    out = command(tmp_path, "map", "sync")
    assert "overlapping project configurations in 2 files" in out and "ambiguous project" in out
    assert "ambiguous project" in command(tmp_path, "map", "unresolved", "--source", "1")


def test_sibling_paths_replace_parent() -> None:
    projects = Projects(
        {
            "tsconfig.json": (
                b'{"extends":"./base.json","compilerOptions":{"paths":{"b/*":["lib/*"],'
                b'"missing":["generated/gone"]}}}'
            ),
            "base.json": b'{"compilerOptions":{"paths":{"a/*":["lib/*"]}}}',
        },
        ["leaf.ts", "lib/x.ts"],
        set(),
    )
    opts = projects.owner("leaf.ts")
    assert projects.resolve("leaf.ts", "b/x", opts)[0] == "lib/x.ts"
    assert not projects.resolve("leaf.ts", "a/x", opts)[0]
    assert projects.resolve("leaf.ts", "missing", opts)[1]


def test_mixed_limits(tmp_path: Path) -> None:
    workspace(tmp_path)
    web = tmp_path / "web"
    for file in ("index.md", "site.yaml", "README.md"):
        write(web, file, "Frost")
    a = write(web, "Pane.tsx", "export function Pane({open}){ return open && <Outline/> }")
    b = write(web, "Form.tsx", "export function Form({uid}){ return <input data-testid={uid}/> }")
    for _ in range(2):
        report = command(tmp_path, "map", "sync")
        assert "Note: Source 1 not indexed md=2 yaml=1" in report
        assert "Note: Source 1 dynamic expressions not summarized in 1 file" in report
        assert "Gap: Source 1 unsupported analysis in 1 file" in report
    b.unlink()
    a.write_text("export function Pane(){return null}")
    report = command(tmp_path, "map", "sync")
    assert "Gap: Source 1" not in report and "dynamic expressions" not in report


def test_dynamic_test_id_needs_a_fixed_name() -> None:
    from dokimos.codemap.ts import extract_source

    pane = "export function Pane({id, label}){ return <button data-testid={id}>%s</button> }"
    [named] = [s for s in extract_source(pane % "Archive") if s.kind == "component"]
    [(control, _)] = named.controls
    assert (control.test_id, control.aria_role, control.aria_name) == (None, "button", "Archive")
    assert "dynamic control or unsafe identity" not in named.issues
    [unnamed] = [s for s in extract_source(pane % "{label}") if s.kind == "component"]
    assert not unnamed.controls and "dynamic control or unsafe identity" in unnamed.issues


def test_nested_page_paths(tmp_path: Path) -> None:
    from dokimos.codemap.ts import extract_source

    web = app(tmp_path)
    source = """
    export function routes() {
      return [
        {path:'/frost', element:<Snow/>, children:[
          {children:[{path:'glow', element:<Glow/>, children:[{path:':id', element:<Item/>}]}]},
          {path:'detail/:part?',element:<Shard/>}, {path:'',element:<Navigate to="glow"/>},
          {path:'/clear',element:<Clear/>}, {path:'skip',element:null}
        ]},
        {path:'/thaw',children:[{path:'detail/:part?',element:<Breeze/>}]},
        {path:computed,children:[{path:'missing',element:<Lost/>}]}
      ]
    }
    function Snow(){return <div/>}
    function Glow(){return <div/>}
    function Item(){return <section/>}
    function Breeze(){return <section/>}
    function Shard(){return <section/>}
    function Clear(){return <section/>}
    """
    expected = {
        "/frost",
        "/frost/glow",
        "/frost/glow/:id",
        "/frost/detail/:part?",
        "/thaw/detail/:part?",
        "/clear",
    }
    symbols = extract_source(source)
    routes = [s.name for s in symbols if s.kind == "route"]
    assert len(routes) == len(expected) and set(routes) == expected
    write(web, "apps/site/src/routes.tsx", source)
    text = command(tmp_path, "map", "sync", "--full")
    assert "unresolved route parent in 1 file" in text
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        cfg = load_config(tmp_path / ".dokimos/config.toml")
        pages = {route for (route,) in conn.execute("SELECT route_pattern FROM pages")}
        assert expected <= pages and "/detail/:part?" not in pages
        assert "Item" in explain(conn, cfg, "/frost/glow/:id")


def test_nested_jsx_routes() -> None:
    from dokimos.codemap.ts import extract_source

    tree = """<Routes><Route path="/ice" element={<Panel/>}>
    <Route path="mist" element={<Frost/>}/><Route path="/wind" element={<Breeze/>}/>
    </Route></Routes>"""
    assert {s.name for s in extract_source(tree) if s.kind == "route"} == {"/ice", "/ice/mist", "/wind"}


def test_scale_tree(tmp_path: Path) -> None:
    from statistics import median
    from time import perf_counter

    web = app(tmp_path)
    cfg = load_config(tmp_path / ".dokimos/config.toml")
    for index in range(2000):
        lines = 7300 if index == 0 else 605 if index < 120 else 0
        link = "import {Leaf} from '@lib'\n" if index % 3 == 0 else ""
        body = "  0,\n" * lines
        write(web, f"apps/site/src/tiles/f{index}.ts", f"{link}export const Tile{index} = [\n{body}]")
    for index in range(60):
        exports = "".join(f"export * from './f{n}'\n" for n in range(index, 250, 60))
        write(web, f"apps/site/src/tiles/barrel{index}.ts", exports)
    write(
        web,
        "apps/site/src/tiles/Glow.tsx",
        """
    export function Glow(){return <h1>Frozen Vines</h1>}
    const entry = [{path:'/frozen',element:<Glow/>}]
    """,
    )
    cold, warm = [], []
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        for _ in range(3):
            start = perf_counter()
            initial = sync_repos(conn, cfg.repos, full=True)
            after = perf_counter()
            repeat = sync_repos(conn, cfg.repos)
            done = perf_counter()
            cold.append(after - start)
            warm.append(done - after)
            assert initial.parsed >= 2061 and repeat.parsed == 0
        print(f"Median full {median(cold):.3f}s, unchanged {median(warm):.3f}s")
        assert median(warm) < median(cold) / 2
        text = explain(conn, cfg, "/frozen")
        assert "Glow" in text and "partial:" not in text
        write(web, "apps/site/src/tiles/f711.ts", "export const Tile711 = [2]")
        assert sync_repos(conn, cfg.repos).parsed == 1
    text = command(tmp_path, "find", "Frozen Vines")
    assert "Glow" in text and "partial:" not in text
    app(tmp_path / "warm")
    parsed, peak = sync_peak(tmp_path, tmp_path / "warm")
    print(f"Peak memory rise {peak / 2**20:.1f} MiB")
    # About 32 MiB on Linux. Holding every syntax tree takes 48 MiB.
    assert parsed >= 2061 and peak < 44 * 2**20


def test_ice_alias_seeds(tmp_path: Path) -> None:
    web = app(tmp_path)
    write(
        web,
        "apps/site/src/routes.tsx",
        """
    import {Pond} from 'pages/Pond'
    export function views(){return [{path:'/pond',element:<Pond/>}]}
    """,
    )
    write(
        web,
        "apps/site/src/pages/Pond.tsx",
        """
    export function Pond(){return <button data-testid="drop">Ripple</button>}
    """,
    )
    cfg = load_config(tmp_path / ".dokimos/config.toml")
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        result = sync_repos(conn, cfg.repos, full=True)
        text = explain(conn, cfg, "/pond")
        controls = conn.execute("""SELECT intent FROM locator_cache JOIN pages USING(page_id)
            WHERE route_pattern='/pond'""")
        assert [r[0] for r in controls] == ["drop"]
        assert "Pond" in text and "ambiguous project" not in text and result.seeded_controls >= 1


@pytest.mark.parametrize(
    ("paths", "other", "overlap"),
    [
        ('"ui/*":["one/*"],"lib/*":["two/*"]', '"lib/*":["two/*"],"ui/*":["one/*"]', False),
        ('"ui/*":["one/*","two/*"]', '"ui/*":["two/*","one/*"]', True),
        ('"ui/*":["one/*"],"ui/*ice":["two/*"]', '"ui/*ice":["two/*"],"ui/*":["one/*"]', True),
    ],
)
def test_ice_path_order(paths: str, other: str, overlap: bool) -> None:
    def config(mapping: str) -> bytes:
        return ('{"include":["src"],"compilerOptions":{"baseUrl":".","paths":{' + mapping + "}}}").encode()

    root = b'{"files":[],"include":[],"references":[{"path":"./a.json"},{"path":"./b.json"}]}'
    p = Projects(
        {
            "tsconfig.json": root,
            "a.json": config(paths),
            "b.json": config(other),
        },
        ["src/flake.ts", "one/ice.ts"],
        set(),
    )
    choice = p.owner("src/flake.ts")
    assert choice.error == ("ambiguous project" if overlap else "")
    assert p.resolve("src/flake.ts", "ui/ice", choice)[0] == ("" if overlap else "one/ice.ts")


def test_floe_permission_patterns(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    conf = tmp_path / ".dokimos/config.toml"
    original = conf.read_text()
    web = tmp_path / "web"
    write(
        web,
        "routes.tsx",
        "const routes=[{path:'/drift',element:<Drift/>}]; function Drift({level}){"
        "if(!hasViewPermission(level) || !hasReadPermission(level)) return null;"
        "if(!hasAccess`view`) return null; return <div/>}",
    )
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        assert "permission unverified" not in explain(conn, cfg, "/drift")
        for pattern, count in [
            ("has*Permission", 2),
            ("hasViewPermission", 1),
            ("hasAccess", 1),
            ("other*", 0),
        ]:
            conf.write_text(original + f'\n[map]\npermission_helpers=["{pattern}"]\n')
            out = explain(conn, load_config(conf), "/drift")
            assert ("permission unverified" in out) == bool(count), out
            if count:
                assert f"permission unverified, calls={count}" in out
        assert sync_repos(conn, cfg.repos).parsed == 0


@pytest.mark.parametrize("bad", ["*", "read.*", "has**Role", "has[A-Z]", "x" * 65])
def test_floe_pattern_bounds(tmp_path: Path, bad: str) -> None:
    from dokimos.core import SettingsError

    workspace(tmp_path)
    conf = tmp_path / ".dokimos/config.toml"
    conf.write_text(conf.read_text() + f'\n[map]\npermission_helpers=["{bad}"]\n')
    with pytest.raises(SettingsError, match="map"):
        load_config(conf)
