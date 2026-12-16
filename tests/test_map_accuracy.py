"""Static map regressions using disposable synthetic source trees."""

import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from dokimos.surface import cli
from sample_code import command as launch
from sample_code import workspace


@pytest.fixture(params=["fresh", "same-process"])
def command(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
    capsys: pytest.CaptureFixture[str],
) -> Callable[..., str]:
    """Check both isolated CLI launches and repeated lookups by a long-lived client."""
    monkeypatch.setenv("HOME", str(tmp_path_factory.mktemp("owner")))
    if request.param == "fresh":
        return launch

    def invoke(root: Path, *args: str) -> str:
        monkeypatch.chdir(root)
        monkeypatch.setattr(sys, "argv", ["dokimos", *args])
        status = cli.main()
        captured = capsys.readouterr()
        assert status == 0, captured.err
        return captured.out

    return invoke


def test_conditional_routes(tmp_path: Path, command: Callable[..., str]) -> None:
    workspace(tmp_path)
    web = tmp_path / "web"
    for name in ("LoginComponent", "ValidateComponent", "Next"):
        (web / f"{name}.js").write_text(f"const {name}=()=> <p/>; export default observer({name})")
    layout = web / "Layout.js"
    for first, second in (
        ("ValidateComponent", "LoginComponent"),
        ("LoginComponent", "ValidateComponent"),
        ("Next", "LoginComponent"),
    ):
        layout.write_text(f"""import {first} from './{first}'
import {second} from './{second}'
const Layout=()=> <Route
  path="/login"
  component={{mode === 3 ? {first} : {second}}}
/>""")
        command(tmp_path, "map", "sync")
        for action in ("impact", "context", "trace"):
            text = command(tmp_path, action, "--", "/login")
            assert "Layout.js:3" in text and first in text and second in text, text
            assert first + " if (mode === 3)" in text and second + " if !((mode === 3))" in text, text
            assert "permission unverified" not in text
    layout.write_text("""const X=()=> <div/>
const Layout=()=> <><RouteHelper path="/bogus" component={X}/>
<Route path="/also-bogus" SomeComponent={X}/></>""")
    command(tmp_path, "map", "sync", "--full")
    for route in ("/bogus", "/also-bogus"):
        assert "No source root" in command(tmp_path, "trace", route)


def test_route_wrapper_requires_forwarding(tmp_path: Path, command: Callable[..., str]) -> None:
    workspace(tmp_path)
    web = tmp_path / "web"
    wrapper = web / "PrivateRoute.jsx"
    source = """export const PrivateRoute=({component:C,...rest})=>{
    const user=getItem('user')
    return <Route {...rest} render={props=>user ? <><Timer/><C {...props}/></>
      : <Redirect to={{pathname:'/validate', state:{from:props.location}}}/>}/> }"""
    wrapper.write_text(source)
    (web / "Layout.js").write_text("""import {PrivateRoute} from './PrivateRoute'
function List(){return <div/>}
function Layout(){return (mode===0 || mode===3) && <Container>
    <PrivateRoute exact path="/list" component={List}/>
</Container>}""")
    command(tmp_path, "map", "sync")
    for action in ("trace", "impact", "context"):
        text = command(tmp_path, action, "/list")
        assert "Layout.js:4" in text and "List" in text and "mode === 3" in text
        assert "user" in text and "permission unverified" in text and "/validate" in text
        assert "Possible parameter match" not in text
    wrapper.write_text(source.replace("{...rest}", 'path="/fixed"'))
    command(tmp_path, "map", "sync")
    assert "No source root" in command(tmp_path, "trace", "/list")


def test_package_and_store_boundaries(tmp_path: Path, command: Callable[..., str]) -> None:
    workspace(tmp_path)
    web = tmp_path / "web"
    (web / "routes.tsx").write_text("""import {Row} from 'reactstrap'
import {Icon} from '@lib/design'
function Login(){return <Row><Icon/><Box/></Row>}
const app=<Route path='/login' component={Login}/>""")
    (web / "Wrong.tsx").write_text("export function Row(){ return null }")
    (tmp_path / "api/Shared.tsx").write_text("""export const rootStore = new RootStore()
export function Row(){return <Box/>}
export function Icon(){return <Box/>}
export function Box(){return rootStore.name}
function Foo(){const rootStore=useStore();return rootStore.name}""")
    command(tmp_path, "map", "sync")
    for action in ("impact", "context", "trace"):
        text = command(tmp_path, action, "/login")
        assert "Shared.tsx" not in text and "Wrong.tsx" not in text, text
    (web / "Mock.ts").write_text("export const rootStore=new RootStore()")
    command(tmp_path, "map", "sync")
    text = command(tmp_path, "impact", "rootStore")
    assert text.count("multiple matching definitions") == 2 and "Mock.ts:1" in text, text
    assert "Shared.tsx:1" in text and "Shared.tsx:5" not in text and "/login" not in text, text


def test_named_value_exports(tmp_path: Path, command: Callable[..., str]) -> None:
    workspace(tmp_path)
    web = tmp_path / "web"
    (web / "values.ts").write_text("""export const snack=new Snack()
export const cfg={a:1}, ids=[1,2], client=createClient(), selected=observable.box()
""")
    (web / "routes.tsx").write_text("""import {snack,cfg,ids,client, selected} from './values'
function Page(){ return [snack,cfg,ids,client,selected] }
const app=<Route path="/page" component={Page}/>""")
    for flags in [(), (), ("--full",)]:
        assert "unresolved=0" in command(tmp_path, "map", "sync", *flags)
        text = command(tmp_path, "impact", "/page")
        for name in ("snack", "cfg", "ids", "client", "selected"):
            assert "value " + name + " (" in text, text


def test_same_named_helpers_in_sibling_blocks(tmp_path: Path, command: Callable[..., str]) -> None:
    workspace(tmp_path)
    (tmp_path / "web/routes.tsx").write_text("""function Big(){
if(a){const flagPlans=()=> readSetting('day'); flagPlans()}
if(b){const flagPlans=()=> readSetting('night'); flagPlans()}
}
const app=<Route path="/big" component={Big}/>""")
    command(tmp_path, "map", "sync")
    text = command(tmp_path, "trace", "/big")
    assert "merged" not in text and "day" in text and "night" in text, text


def test_http_methods_templates_and_callers(tmp_path: Path, command: Callable[..., str]) -> None:
    workspace(tmp_path)
    site = tmp_path / "api/wwwroot"
    site.mkdir()
    (site / "app.js").write_text("\nfetch('/api/Status')")
    (tmp_path / "api/Status.cs").write_text("""[Route("api/[controller]")] class StatusController {
[HttpGet(Name = "Status")] public void Read(){}
}
[Route("api/[controller]")] class ViewsController {
[HttpGet("{team}/{id}", Name = "View")] public void Show(){}
[HttpPut("{team}/{id}")] public void Change(){}
[HttpDelete, Route("{team}/{id}/{type}")] public void Drop(){}
}
[Route("api/v{version:apiVersion}/[controller]")] class ReportsController {
[HttpGet] public void All(){}
}""")
    (tmp_path / "web/routes.tsx").write_text("""function Edit(){ axios.put('/api/Views/red/3',{}) }
const app=<Route path='/edit' component={Edit}/>""")
    command(tmp_path, "map", "sync")
    for action in ("impact", "context"):
        text = command(tmp_path, action, "/api/Status")
        assert "wwwroot/app.js:2" in text and "GET" in text and "Status.cs:2" in text, text
        text = command(tmp_path, action, "/edit")
        assert "Status.cs:6" in text and "PUT" in text and "Status.cs:5" not in text, text
    endpoint = command(tmp_path, "trace", "/api/Status")
    assert "wwwroot/app.js:2" in endpoint and "Status.cs:2" in endpoint and "GET" in endpoint, endpoint
    text = command(tmp_path, "trace", "/edit")
    assert "handles Change PUT" in text and "handles Show GET" not in text, text
    for path in ("/api/Views", "/api/Views/{team}/{id}", "/api/Views/red/3"):
        text = command(tmp_path, "impact", path)
        assert "GET" in text and "Status.cs:5" in text and "PUT" in text and "Status.cs:6" in text, text
        assert ("DELETE" in text) == (path == "/api/Views"), text
    for path in ("/api/v1/Reports", "/api/v{version:apiVersion}/Reports"):
        assert "Status.cs:10" in command(tmp_path, "impact", path)


def test_store_base_path(tmp_path: Path, command: Callable[..., str]) -> None:
    workspace(tmp_path)
    web = tmp_path / "web"
    (web / "routes.tsx").write_text("""import dbStore from './db'
function Login(){axios.post(`${dbStore.baseUrl}/Users/Authenticate`, {})}
const app=<Route path="/login" component={Login}/>""")
    (web / "db.ts").write_text("""import {base as prefix} from './settings'
export class DbStore { public baseUrl: string = prefix; }
export default new DbStore()""")
    settings = web / "settings.ts"
    settings.write_text("export const base=`${rawBase}/Api`")
    (tmp_path / "api/Users.cs").write_text("""[Route("Api/Users")] class UsersController {
[HttpPost("Authenticate")] public void Login(){}
[HttpGet("Authenticate")] public void Read(){}
}""")
    command(tmp_path, "map", "sync")
    text = command(tmp_path, "trace", "/login")
    assert "requests /Api/Users/Authenticate POST" in text and "handles Login POST" in text, text
    assert "base" in text and "handles Read" not in text
    for action in ("impact", "context"):
        text = command(tmp_path, action, "/login")
        assert "POST" in text and "Users.cs:2" in text and "Users.cs:3" not in text, text
    settings.write_text("export const base=unknown()")
    command(tmp_path, "map", "sync")
    text = command(tmp_path, "trace", "/login")
    assert "requests ? POST" in text and "handles Login" not in text, text


def test_route_label_and_deadline_continuation(tmp_path: Path, command: Callable[..., str]) -> None:
    import time

    from dokimos.codemap.trace import output

    workspace(tmp_path)
    route = "/edit/:kind(red|blue)/:id"
    (tmp_path / "web/routes.tsx").write_text(
        "const r=<Route path='" + route + "' component={Main}/>\nfunction Main(){return <Missing/>}"
    )
    command(tmp_path, "map", "sync")
    text = command(tmp_path, "trace", route)
    assert "Saved " + route in text and text.index("Saved") < text.index("Gap:"), text
    scope = "a" * 64
    gaps = {f"missing {i}" for i in range(12)}
    first = output([], gaps, time.monotonic(), False, scope=scope)
    cursor = first.split("--gaps ")[1].split()[0]
    incomplete = output(
        [],
        {"one"},
        time.monotonic(),
        True,
        stop="partial: page stopped (250 ms deadline)",
        scope=scope,
        cursor=cursor,
        timed_out=True,
    )
    assert "deadline" in incomplete and "retry" in incomplete.lower() and "invalid" not in incomplete
    assert "Restart" in output([], {"one"}, time.monotonic(), True, scope=scope, cursor=cursor)


def test_asset_warnings_and_private_details(tmp_path: Path, command: Callable[..., str]) -> None:
    workspace(tmp_path)
    web = tmp_path / "web"
    (web / "tsconfig.json").write_text('{"compilerOptions":{"paths":{"@app/types":["./missing.ts"]}}}')
    (web / "routes.tsx").write_text("""import schema from "./Schema"
import logo from "./Logo.svg?raw"
import {A} from './icons'
import {Status} from '@app/types'
import {Value} from './PrivateToken'
function Page(){return [schema,logo,A,Value,Status]}""")
    (web / "icons.ts").write_text("import A from './Logo.svg'; export {A}")
    (web / "Logo.svg").write_text("never show asset contents")
    schema = web / "Schema.json"
    schema.write_text("never show asset contents")
    args = ("map", "unresolved", "--source", "1", "--files")
    for flags in [(), (), ("--full",)]:
        command(tmp_path, "map", "sync", *flags)
        text = command(tmp_path, *args)
        assert "asset import" in text and "unknown" not in text and "Logo" not in text, text
        text = command(tmp_path, *args, "--details")
        assert "Schema#schema" in text and "Logo.svg?raw#logo" in text and "@app/types#Status" in text, text
        assert "PrivateToken" not in text and "[withheld]" in text and "asset contents" not in text, text
    schema.rename(web / "Other.json")
    command(tmp_path, "map", "sync")
    text = command(tmp_path, *args, "--details", "--reason", "no local target")
    assert "Schema#schema" in text and "Logo.svg" not in text


def test_ambiguous_endpoint_never_selects_an_action(tmp_path: Path, command: Callable[..., str]) -> None:
    workspace(tmp_path)
    (tmp_path / "web/routes.tsx").write_text("""function Login(){axios.post('/api/start')}
const app=<Route path="/login" component={Login}/>""")
    for name in ("One", "Two"):
        (tmp_path / f"api/{name}.cs").write_text(f"""[Route("api")] class {name}Controller {{
[HttpPost("start")] public void Start(){{}} }}""")
    command(tmp_path, "map", "sync")
    for action in ("impact", "trace", "context"):
        text = command(tmp_path, action, "/login")
        assert "endpoint method ambiguous" in text and "One.cs" not in text and "Two.cs" not in text, text
    (tmp_path / "api/Two.cs").write_text("")
    command(tmp_path, "map", "sync")
    assert "handles Start POST" in command(tmp_path, "trace", "/login")


def test_nested_store_reference_is_not_an_import(tmp_path: Path, command: Callable[..., str]) -> None:
    workspace(tmp_path)
    web = tmp_path / "web"
    (web / "State.ts").write_text("export const rootStore=new RootStore()")
    (web / "routes.tsx").write_text("""import {rootStore} from './State'
function Real(){return rootStore.name}
function Mock(){const rootStore=useStore(); return rootStore.name}
const routes=[{path:'/real',component:Real},{path:'/mock',component:Mock}]""")
    command(tmp_path, "map", "sync")
    text = command(tmp_path, "impact", "rootStore")
    assert "State.ts:1" in text and "/real" in text and "/mock" not in text, text


def test_warning_target_pages(tmp_path: Path, command: Callable[..., str]) -> None:
    workspace(tmp_path)
    web = tmp_path / "web"
    (web / "routes.tsx").write_text(
        "\n".join(f"import {{A{i}}} from './missing{i}'; A{i}()" for i in range(54))
        + "\nimport {Other} from '../outside'; Other()"
    )
    command(tmp_path, "map", "sync")
    args = ("map", "unresolved", "--source", "1", "--files", "--details")
    first = command(tmp_path, *args)
    assert "outside" not in first.replace("outside root", "") and "--details --after" in first
    second = command(tmp_path, *args, "--after", first.split("--after ")[1].split()[0])
    assert (first + second).count("#A") == 54 and "[withheld]" in first + second


def test_deadline_restarts_gap_list_without_losing_earlier_groups(tmp_path: Path) -> None:
    import time
    from contextlib import closing

    from dokimos.codemap.sync import sync_repos
    from dokimos.codemap.trace import query
    from dokimos.store import db

    cfg = workspace(tmp_path)
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        sync_repos(conn, cfg.repos)
        expired = query(conn, cfg, time.monotonic() - 2, "/orders")
        assert "250 ms deadline" in expired and "--gaps " in expired, expired
        token = expired.split("--gaps ")[1].split()[0]
        again = query(conn, cfg, time.monotonic() - 2, "/orders", cursor=token)
        assert "1000 ms deadline" in again and "Retry" in again and "invalid" not in again
        completed = query(conn, cfg, time.monotonic(), "/orders", cursor=token)
        assert "Gap list restarted" in completed and "Gap:" in completed and "invalid" not in completed, (
            completed
        )
        changed = query(conn, cfg, time.monotonic(), "/invoices", cursor=token)
        assert "Restart the original query" in changed
