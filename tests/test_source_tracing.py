"""Synthetic app. Every route, document and service lives inside a temporary workspace."""

import re
import time
from contextlib import closing
from pathlib import Path

import pytest

from dokimos.codemap.graph import check_workspace
from dokimos.codemap.impact import compute_impact
from dokimos.codemap.sync import sync_repos
from dokimos.codemap.trace import query
from dokimos.core.config import load_config
from dokimos.store import db, evidence
from sample_code import command, workspace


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
        "references":[{"path":"./tsconfig.app.json"}]}""",
    )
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

        def sync() -> dict[str, int]:
            return sync_repos(conn, cfg.repos)

        def ask() -> str:
            return query(conn, cfg, time.monotonic(), "/orders", "Leaf")

        first = sync()
        assert first["unresolved"] == 0
        evidence.put(conn, "knowledge:revision", "2")
        with pytest.raises(ValueError, match="Refresh"):
            check_workspace(conn, cfg)
        assert sync()["parsed"] == first["files"] - first["test_files"]
        assert sync()["parsed"] == 0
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
        before = evidence.meta(conn, evidence.GENERATION)
        write(web, "manual.md", "ignored")
        assert sync()["parsed"] == 0 and evidence.meta(conn, evidence.GENERATION) == before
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
        assert sync_repos(conn, cfg.repos)["unresolved"] == 0
        assert "Component Leaf" in query(conn, cfg, time.monotonic(), "/orders", "Leaf")
        assert compute_impact(conn, "Leaf").pages[0]["route_pattern"] == "/orders"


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
            return query(conn, cfg, time.monotonic(), "/orders")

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
            assert not compute_impact(conn, "api:Decoy.cs").pages
            assert compute_impact(conn, "api:Queries.cs").pages
        conn.execute("UPDATE code_nodes SET attrs='' WHERE rel_path='Queries.cs'")
        assert "resolver binding unverified" in trace()
        assert not compute_impact(conn, "api:Decoy.cs").pages
        sync_repos(conn, cfg.repos, full=True)
        generated.write_text(generated.read_text().replace("id status", "id price"))
        assert sync_repos(conn, cfg.repos)["parsed"] == 1
        assert "web:lib/fragments.ts:1" in trace()


def test_paged_gaps(tmp_path: Path) -> None:
    web = app(tmp_path)
    file = write(web, "Panels.tsx", "\n".join(f"function LanternPanel{i}(){{}}" for i in range(17)))
    command(tmp_path, "map", "sync")
    out = command(tmp_path, "find", "Lantern Panel")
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
            assert sync_repos(conn, cfg.repos, full)["unresolved"] == 0
            answer = query(conn, cfg, time.monotonic(), "/orders")
            assert "configured alias unresolved" in answer and "Component Leaf" not in answer, answer
            assert not compute_impact(conn, "Leaf").pages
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
                    assert bool(compute_impact(conn, f"api:{target}.cs").pages) == (expected == target)
        queries.write_text(original.replace("Names.Query", "Names.Mutation"))
        sync_repos(conn, cfg.repos)
        assert not compute_impact(conn, "api:Queries.cs").pages
        assert "Candidate resolver GetOrders (api:Queries" not in query(
            conn, cfg, time.monotonic(), "/orders"
        )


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


def test_continuation_limits() -> None:
    from dokimos.codemap.trace import output

    for short, limit in ((True, 2), (False, 6)):
        for count in (limit, limit + 1, 17):
            gaps = {f"Notice{i:02}" + "x" * 180 for i in range(count)}
            cursor = None
            seen = []
            for _ in range(20):
                page = output(
                    [], gaps, time.monotonic(), short, "partial: deadline", scope="a" * 24, cursor=cursor
                )
                assert "deadline" in page and len(page.encode()) <= (1200 if short else 3000)
                seen.extend(re.findall(r"Notice\d+", page))
                match = re.search("--gaps (\\S+)", page)
                if not match:
                    break
                cursor = match[1]
            assert len(seen) == len(set(seen)) == count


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
                result = query(conn, cfg, time.monotonic(), "/view")
                assert "web:" + expected in result and "configured alias" not in result, result
        write(web, "app/src/tsconfig.json", '{"extends":"./tsconfig.json"}')
        sync_repos(conn, cfg.repos)
        assert "unsupported project config" in query(conn, cfg, time.monotonic(), "/view")


def test_git_generated_eligibility(tmp_path: Path) -> None:
    from sample_code import fixture_git

    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    generated = documents(web)
    fixture_git(web, "status", "--short")
    with closing(db.connect(tmp_path / "state.db")) as conn:
        initial = sync_repos(conn, cfg.repos)
        write(web, ".gitignore", "__generated__/\n")
        assert sync_repos(conn, cfg.repos)["files"] == initial["files"] - 1
        fixture_git(web, "add", "-f", str(generated.relative_to(web)))
        assert sync_repos(conn, cfg.repos)["files"] == initial["files"]
        assert "No mapped render" not in query(conn, cfg, time.monotonic(), "Order Fragment", phrase=True)


def test_source_summary(tmp_path: Path) -> None:
    workspace(tmp_path)
    settings = tmp_path / ".dokimos/config.toml"
    with settings.open("a") as f:
        for i in range(21):
            path = f"root{i}"
            f.write(f'\n[[repos]]\nid="{path}"\nroot="{path}"\nrole="backend"\n')
            name = {0: "only.md", 1: "Only.java", 2: "Only.cs"}.get(i, "remote.ts")
            write(tmp_path, path + "/" + name, "class Only{}" if i < 3 else "import(foo)")
    out = command(tmp_path, "map", "sync")
    assert "Source 4 files=0 nodes=0" in out and "Source 5 files=0 nodes=0" in out
    assert "Source 6 files=1 nodes=0" in out and "4 additional source summaries omitted" in out
    assert "Source 24 ts unresolved=1" in command(tmp_path, "map", "unresolved", "--source", "24")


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
        assert sync_repos(conn, cfg.repos)["parsed"] == 0
        out = query(conn, cfg, time.monotonic(), "/orders")
        assert "cyclic fragment" in out and "Candidate operation List" in out and "Fetch" not in out, out
