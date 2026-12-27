"""Static map regressions using disposable synthetic source trees."""

from collections.abc import Callable
from pathlib import Path

import pytest

from sample_code import command as in_process_command
from sample_code import launch, workspace


@pytest.fixture
def command() -> Callable[..., str]:
    """Run map sync and lookup commands in-process; subprocess parity is checked separately."""
    return in_process_command


def test_subprocess_sync_matches_in_process(tmp_path: Path) -> None:
    workspace(tmp_path)
    synced = launch(tmp_path, "map", "sync")
    assert synced.returncode == 0, synced.stderr
    assert "parsed=8" in synced.stdout
    packet = launch(tmp_path, "context", "--no-sync", "/orders")
    assert packet.returncode == 0, packet.stderr
    assert packet.stdout == in_process_command(tmp_path, "context", "--no-sync", "/orders")


def test_symbol_trace_explains_route_scope(tmp_path: Path, command: Callable[..., str]) -> None:
    workspace(tmp_path)
    command(tmp_path, "map", "sync")
    for name in ("rootStore", "Row", "StatusBadge", "privateToken"):
        text = command(tmp_path, "trace", "--", name)
        assert "route" in text and "find --" in text and "impact --" in text and "trace --focus" in text
        assert "ValueError" not in text and name not in text
    assert "StatusBadge" in command(tmp_path, "trace", "--focus", "StatusBadge", "--", "/orders")


def test_signed_route_literals_stay_bounded(tmp_path: Path, command: Callable[..., str]) -> None:
    workspace(tmp_path)
    (tmp_path / "web/routes.tsx").write_text("""function First(){} function Other(){}
const r=<Route path="/view" component={mode===-1?First:Other}/>
const s=<Route path="/masked" component={mode===-12345?First:Other}/>""")
    command(tmp_path, "map", "sync")
    for action in ("trace", "impact", "context"):
        assert "mode === -1" in command(tmp_path, action, "/view")
        text = command(tmp_path, action, "/masked")
        assert "mode === ?" in text and "12345" not in text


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


def test_scoped_package_cannot_borrow_a_widget(tmp_path: Path, command: Callable[..., str]) -> None:
    workspace(tmp_path)
    web = tmp_path / "web"
    (web / "widgets").mkdir()
    (web / "widgets/Box.tsx").write_text("""const Header = styled('h1')
const Box = () => <Header/>
export function Widget(){ return <Box/> }""")
    (web / "routes.tsx").write_text("""import {Box,Header} from '@acme/design-system'
function Report(){return <><Box/><Header/></>}
const r=<Route path="/report" component={Report}/>""")
    (web / "Box.tsx").write_text("const Box = () => null")
    command(tmp_path, "map", "sync")
    for action in ("impact", "context", "trace"):
        text = command(tmp_path, action, "/report")
        assert "Box.tsx" not in text and "name-only binding" not in text.lower(), text
    for target in ("Box", "Header"):
        assert "/report" not in command(tmp_path, "impact", target)
    assert "Header" in command(tmp_path, "impact", "Widget")
    (web / "widgets/Box.tsx").write_text("export const Box = () => null; export const Header = () => null")
    command(tmp_path, "map", "sync")
    assert "widgets/Box.tsx" not in command(tmp_path, "impact", "/report")
    (web / "tsconfig.json").write_text(
        '{"compilerOptions":{"paths":{"@acme/design-system":["./widgets/Box.tsx"]}}}'
    )
    command(tmp_path, "map", "sync")
    assert "widgets/Box.tsx" in command(tmp_path, "impact", "/report")


def test_matching_definitions_survive_truncation(tmp_path: Path, command: Callable[..., str]) -> None:
    workspace(tmp_path)
    web, api = tmp_path / "web", tmp_path / "api"
    (web / "Toast.ts").write_text("export class Toast {}\nexport const toast = new Toast();")
    (web / "routes.tsx").write_text(
        "import {toast} from './Toast';\n"
        + "".join(f"const LongPanel{i} = () => <span/>;\n" for i in range(600))
        + "function Dashboard(){toast.show(); return <>"
        + "".join(f"<LongPanel{i}/>" for i in range(600))
        + "</>;} const r=<Route path='/dashboard' component={Dashboard}/>;"
    )
    (api / "ToastStore.ts").write_text("export const toast = new Toast();")
    (api / "DataStore.ts").write_text(
        "import {toast} from './ToastStore'; class DataStore {run(){toast.show()}} "
        "export default new DataStore()"
    )
    (api / "Auth.tsx").write_text(
        "import data from './DataStore'; function SignIn(){data.run()} "
        "const r=<Route path='/in' component={SignIn}/>;"
    )
    command(tmp_path, "map", "sync")
    for action in ("impact", "context"):
        result = command(tmp_path, action, "--", "toast")
        assert "Additional lines omitted" in result
        assert "value toast (api:ToastStore.ts:1)" in result
        assert "value toast (web:Toast.ts:2)" in result and "component Toast (web:Toast.ts:1)" in result
        assert "SignIn → DataStore → toast (api:ToastStore.ts:1)" in result
        assert "Dashboard → toast (web:Toast.ts:2)" in result
    assert "/in " not in command(tmp_path, "impact", "--", "web:Toast.ts")
    assert "/dashboard " not in command(tmp_path, "impact", "--", "api:ToastStore.ts")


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


def test_exported_values_and_base_classes(tmp_path: Path, command: Callable[..., str]) -> None:
    workspace(tmp_path)
    web = tmp_path / "web"
    (web / "Values.ts").write_text("""export abstract class FrameBase {}
export const adapter = class extends FrameBase {}
export const ids = items.map(i => i.id) as unknown as Readonly<[X, ...X[]]>
export const props = ({ color: C } satisfies Props)
export const priorities = [High, Low] as const
const events = new Emitter()
export {events as stream}
class Utils {}
const utils = new Utils()
export default utils
function unrelated() { const utils = new Other(); const secretLocal = new Utils() }
""")
    (web / "Barrel.ts").write_text("export {default as tools, stream} from './Values'")
    (web / "routes.tsx").write_text("""import {tools, stream} from './Barrel'
import {FrameBase, adapter, ids, props, priorities} from './Values'
class View extends FrameBase {
  render(){
    tools.run(); stream.send()
    return <Widget {...props} items={priorities.map(f)} ids={ids} adapter={new adapter()}/>
  }
}
const r=<Route path="/view" component={View}/>""")
    for flags in [(), (), ("--full",)]:
        result = command(tmp_path, "map", "sync", *flags)
        assert "warnings=0" in result, result
        text = command(tmp_path, "impact", "/view")
        for name in ("FrameBase", "adapter", "ids", "props", "priorities", "events", "utils"):
            assert f" {name} (web:Values.ts:" in text, text
        assert "utils (web:Values.ts:9)" in text
        assert "No matches" in command(tmp_path, "impact", "secretLocal")


def test_calling_imported_value_keeps_binding_and_call_uncertainty(
    tmp_path: Path, command: Callable[..., str]
) -> None:
    workspace(tmp_path)
    web = tmp_path / "web"
    (web / "ids.ts").write_text("export const anchorId = makeId('prefix-')")
    (web / "routes.tsx").write_text("""import {anchorId} from './ids'
function Page(){return <Widget id={anchorId(x)} getId={anchorId} />}
const r=<Route path="/view" component={Page}/>""")
    result = command(tmp_path, "map", "sync")
    assert "warnings=0" in result, result
    assert "value anchorId (web:ids.ts:1)" in command(tmp_path, "impact", "/view")
    assert "unresolved call" in command(tmp_path, "trace", "/view")


def test_nested_wrapped_default(tmp_path: Path, command: Callable[..., str]) -> None:
    workspace(tmp_path)
    web = tmp_path / "web"
    (web / "routes.tsx").write_text(
        "import Main from './View'; const r=<Route path='/view' component={Main}/>"
    )
    for wrap in ("withRouter(observer(View))", "observer(withRouter(View))", "observer(pick(View))"):
        (web / "View.tsx").write_text(f"function View(){{}} export default {wrap}")
        result = command(tmp_path, "map", "sync")
        text = command(tmp_path, "impact", "/view")
        if "pick" in wrap:
            assert "warnings=1" in result and "web:View.tsx" not in text
        else:
            assert "warnings=0" in result and "web:View.tsx" in text
            assert "wrapped component, permission unverified" in text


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


def test_controller_keeps_absolute_action_ownership(tmp_path: Path, command: Callable[..., str]) -> None:
    workspace(tmp_path)
    (tmp_path / "api/Banners.cs").write_text("""[Route("banners")] class BannersController {
[HttpGet] public void List(){}
[HttpPost] public void Add(){}
[HttpPut("{id}")] public void Change(){}
[HttpDelete("{id}")] public void Remove(){}
[HttpGet("/banners/{id}")] public void One(){}
[HttpGet("~/banners/groups/{group}")] public void Group(){}
}""")
    command(tmp_path, "map", "sync")
    for action in ("impact", "context"):
        text = command(tmp_path, action, "/banners")
        assert text.count("Banners.cs:") == 6, text
        assert "api /banners/{id} GET" in text and "api /banners/groups/{group} GET" in text
    assert "Banners.cs:7" in command(tmp_path, "impact", "/banners/groups/{group}")
    assert "No matches" in command(tmp_path, "impact", "/banners/banners/groups/{group}")


def test_controller_and_action_routes_survive_reordering(tmp_path: Path, command: Callable[..., str]) -> None:
    workspace(tmp_path)
    (tmp_path / "web/routes.tsx").write_text("""function Edit(){axios.post('/api/v2/bookings/save',{})}
function View(){fetch('/api/v1/bookings/active')}
function Miss(){fetch('/api/v1/bookings/save'); fetch('/api/v2/bookings/top')}
const app=<Route path="/edit" component={Edit}/>
const view=<Route path="/view" component={View}/>
const other=<Route path="/miss" component={Miss}/>""")
    controller = tmp_path / "api/Bookings.cs"
    for first, second, a, b in (("v1", "v2", "live", "active"), ("v2", "v1", "active", "live")):
        controller.write_text(f"""[Route("api/{first}/bookings")][Route("api/{second}/bookings")]
public class BookingsController : ControllerBase {{
    [HttpPost("save")] public void Save() {{}}
    [HttpGet, Route("{a}"), Route("{b}")] public void List() {{}}
    [HttpGet("/top")] public void Absolute() {{}}
}}""")
        command(tmp_path, "map", "sync", "--full")
        for prefix in ("/api/v1/bookings", "/api/v2/bookings"):
            for method, verb, line in (("save", "POST", 3), ("active", "GET", 4), ("live", "GET", 4)):
                path = f"{prefix}/{method}"
                assert f"api {path} {verb} (api:Bookings.cs:{line})" in command(tmp_path, "impact", path)
            owned = command(tmp_path, "impact", prefix)
            assert owned.count("Bookings.cs:") == 4 and "api /top GET" in owned, owned
        assert command(tmp_path, "impact", "/top").count("Bookings.cs:5") == 1
        assert "handles Save POST" in command(tmp_path, "trace", "/edit")
        assert "handles List GET" in command(tmp_path, "trace", "/view")
        assert "handles" not in command(tmp_path, "trace", "/miss")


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
    from contextlib import closing

    from dokimos.codemap.sync import sync_repos
    from dokimos.codemap.trace import Budget, TraceQuery
    from dokimos.store import db
    from sample_code import explain

    cfg = workspace(tmp_path)
    route = "/edit/:kind(red|blue)/:id"
    missing = "".join(f'readSetting("missing.key{i}");' for i in range(12))
    (tmp_path / "web/routes.tsx").write_text(
        "const r=<Route path='" + route + "' component={Main}/>\n"
        f"function Main(){{{missing}return <Missing/>}}"
    )
    command(tmp_path, "map", "sync")
    text = command(tmp_path, "trace", route)
    assert "Saved " + route in text and text.index("Saved") < text.index("Gap:"), text
    cursor = text.split("--gaps ")[1].split()[0]
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        incomplete = explain(
            conn, cfg, TraceQuery(route, cursor=cursor), budget=Budget(started=0.0, clock=lambda: 2.0)
        )
        assert "deadline" in incomplete and "retry" in incomplete.lower() and "invalid" not in incomplete
        (tmp_path / "web/routes.tsx").write_text(
            "const r=<Route path='" + route + "' component={Main}/>\nfunction Main(){return <Missing/>}"
        )
        sync_repos(conn, cfg.repos)
        assert "Restart" in explain(conn, cfg, TraceQuery(route, cursor=cursor))


def test_dynamic_json_and_png_use_the_asset_inventory(tmp_path: Path, command: Callable[..., str]) -> None:
    workspace(tmp_path)
    web = tmp_path / "web"
    (web / "Emblem.svg").write_text("unindexed art")
    (web / "routes.tsx").write_text("""import logo from './logo.png'
import emblem from './Emblem.svg?raw'
async function load(){return [emblem,logo, await import('./Schema'), await import('./Schema.json'),
                             await import('./Missing'), await import(source)]}""")
    schema = web / "Schema.json"
    logo = web / "logo.png"
    schema.write_text("sensitive asset contents")
    logo.write_bytes(b"\x89PNG\x00")
    args = ("map", "unresolved", "--source", "1", "--files", "--details", "--reason")
    for flags in [(), (), ("--full",)]:
        text = command(tmp_path, "map", "sync", *flags)
        assert "Note: Source 1 assets not indexed=4" in text and "asset import" not in text
        assert "unresolved=2 alias=0 warnings=2" in text and "unresolved=1 (nonliteral import)" in text
        assets = command(tmp_path, *args, "asset import")
        assert "Emblem.svg" in assets and "unindexed art" not in assets
        assert "Schema#" in assets and "Schema.json#*" in assets and "logo.png#logo" in assets
        missing = command(tmp_path, *args, "no local target")
        assert "Missing#" in missing and "Schema" not in missing and "logo.png" not in missing
    schema.rename(web / "Moved.json")
    logo.rename(web / "Moved.png")
    text = command(tmp_path, "map", "sync")
    assert "unresolved=4 (no local target)" in text and "asset import" not in text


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
        counts = command(tmp_path, "map", "unresolved", "--source", "1")
        assert "tsx unresolved=3 (asset import)" in counts and "ts unresolved=1 (asset import)" in counts
        text = command(tmp_path, *args)
        assert "(asset import)" not in text and "unknown" not in text and "Logo" not in text, text
        note = 'Left out 4 asset imports. To list them, add --reason "asset import".'
        assert text.count(note) == 1 and "(no local target)" in text, text
        text = command(tmp_path, *args, "--reason", "asset import")
        assert "tsx unresolved=3 (asset import) routes.tsx" in text and "Left out" not in text, text
        text = command(tmp_path, *args, "--details", "--reason", "asset import")
        assert "Schema#schema" in text and "Logo.svg?raw#logo" in text and "Left out" not in text, text
        text = command(tmp_path, *args, "--details")
        assert "@app/types#Status" in text and "Schema" not in text and note in text, text
        assert "PrivateToken" not in text and "[withheld]" in text and "asset contents" not in text, text
    schema.rename(web / "Other.json")
    command(tmp_path, "map", "sync")
    text = command(tmp_path, *args, "--details", "--reason", "no local target")
    assert "Schema#schema" in text and "Logo.svg" not in text and "Left out" not in text


def test_file_pages_repeat_the_asset_note(tmp_path: Path, command: Callable[..., str]) -> None:
    workspace(tmp_path)
    web = tmp_path / "web"
    (web / "Logo.svg").write_text("art")
    (web / "routes.tsx").write_text("import logo from './Logo.svg'\nexport const x=()=>[logo]")
    args = ("map", "unresolved", "--source", "1", "--files")
    command(tmp_path, "map", "sync")
    only = command(tmp_path, *args)
    note = 'Left out 1 asset import. To list it, add --reason "asset import".'
    assert note in only and "No matching warnings." in only
    for i in range(51):
        (web / f"m{i:02}.ts").write_text(
            f"import a from './Logo.svg'\nimport b from './gone{i}'\nexport {{a,b}}"
        )
    command(tmp_path, "map", "sync")
    page = command(tmp_path, *args)
    rest = command(tmp_path, *args, "--after", page.split("--after ")[1].split()[0])
    note = 'Left out 52 asset imports. To list them, add --reason "asset import".'
    assert note in page and note in rest and "1 row remaining" in page and "remaining" not in rest
    assert page.count("(no local target)") == 50 and rest.count("(no local target)") == 1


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
    from contextlib import closing

    from dokimos.codemap.sync import sync_repos
    from dokimos.codemap.trace import Budget, TraceQuery
    from dokimos.store import db
    from sample_code import explain

    cfg = workspace(tmp_path)
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        sync_repos(conn, cfg.repos)
        expired = explain(conn, cfg, "/orders", budget=Budget(started=0.0, clock=lambda: 2.0))
        assert "250 ms deadline" in expired and "--gaps " in expired, expired
        token = expired.split("--gaps ")[1].split()[0]
        again = explain(
            conn, cfg, TraceQuery("/orders", cursor=token), budget=Budget(started=0.0, clock=lambda: 2.0)
        )
        assert "1000 ms deadline" in again and "Retry" in again and "invalid" not in again
        completed = explain(conn, cfg, TraceQuery("/orders", cursor=token))
        assert "Gap list restarted" in completed and "Gap:" in completed and "invalid" not in completed, (
            completed
        )
        changed = explain(conn, cfg, TraceQuery("/invoices", cursor=token))
        assert "Restart the original query" in changed
