"""Cross-application links in the saved Source Map."""

from contextlib import closing
from pathlib import Path

import pytest

from dokimos.codemap.sync import sync_repos
from dokimos.codemap.trace import TraceQuery
from dokimos.core.config import Repo, WorkspaceConfig
from dokimos.store import db
from dokimos.store.codemap_store import compute_impact
from sample_code import command, explain, workspace

HOST = """import frames from './views.config.json'
import {accepts, load, frame} from './store'
export function Host(){
  const [all] = useState(() => Object.entries(frames).map(([id, c]) => ({id, ...c, ref: createRef()})))
  const selected = all.find(item => accepts(item.paths, route))
  function send(){
    const quota = load()
    selected.ref.current?.contentWindow?.postMessage({route, quota}, selected.origin)
  }
  send()
  return all.map(item => frame(item.id, item, selected === item, {ref: item.ref}))
}"""
RECEIVER = """import frames from '@ui/views.config.json'
import {Host as Shell} from '@ui/host'
import {accepts, load} from './store'
function View({config}){
  const [data, update] = useState(() => {
    const quota = load()
    return {quota}
  })
  useEffect(() => {
    function receive(e){
      if (e.origin !== import.meta.env.HOST || e.source !== window.parent) return
      const {route, quota} = e.data ?? {}
      if (!accepts(config.paths, route) || !valid(quota)) return
      update({route, quota})
    }
    window.addEventListener('message', receive)
  }, [config])
  return <Route path="/current" element={<Meter max={data.quota}/>}/>
}
function Meter({max}){return <span>{max}</span>}
function Main(){
  const current = Object.values(frames).find(item => item.origin === location.origin)
  return current ? <View config={current}/> : ready && <Shell/>
}"""
VITE = """import frames from './views.config.json'
const server = {host:'app.example.test',port:5173,strictPort:true}
const origin = `http://${server.host}:${server.port}`
for(const {origin} of Object.values(frames)) serve(origin)
export default defineConfig({define:{'import.meta.env.HOST':JSON.stringify(origin)}, server:{...server}})
"""
CONFIG = '{"a":{"paths":["/current"],"origin":"https://frame.example.test"}}'


def frame_app(web: Path) -> None:
    (web / "store.ts").write_text("""export function accepts(paths, route){return paths.includes(route)}
export function load(){return localStorage.getItem('quota')}
import {createElement} from 'react'
export function frame(id,{origin},visible,attrs){
  return createElement('iframe',{key:id,src:origin,hidden:!visible,...attrs})
}""")
    (web / "views.config.json").write_text(CONFIG)
    (web / "host.tsx").write_text(HOST)
    (web / "child.tsx").write_text(RECEIVER)
    (web / "vite.config.ts").write_text(VITE)
    (web / "tsconfig.json").write_text('{"compilerOptions":{"paths":{"@ui/*":["./*"]}}}')


def test_guarded_message_and_initial_state_are_separate_paths_to_one_reader(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    frame_app(tmp_path / "web")
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, cfg.repos)
        result = compute_impact(conn, cfg, "load")
        assert [page.route_pattern for page in result.pages] == ["/current"]
        for text in (result.pages[0].reason, explain(conn, cfg, "/current")):
            for evidence in (
                "postMessage",
                "host.tsx:7",
                "host.tsx:8",
                "child.tsx:11",
                "child.tsx:14",
                "initial state data.quota",
                "displays max",
                "child.tsx:20",
            ):
                assert evidence in text, text


def test_browser_init_script_is_not_an_editor_of_the_shell_setting(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    (web / "view.tsx").write_text("""function View(){return localStorage.getItem('quota')}
function Edit(){localStorage.setItem('quota', limit)}
const view = <Route path="/view" element={<View/>}/>
const edit = <Route path="/edit" element={<Edit/>}/>""")
    (web / "export.ts").write_text("""function exportReport(page){
  page.addInitScript(limit => {localStorage.setItem('quota',limit)}, 10)
}""")
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        sync_repos(conn, cfg.repos)
        trace = explain(conn, cfg, TraceQuery("quota", kind="setting"))
        assert "Multiple possible writers" not in trace and "export.ts" not in trace, trace
        assert "Possible editor /edit" in trace
    packet = command(tmp_path, "context", "/view")
    assert "Possible editor /edit" in packet and "export.ts" not in packet, packet


def test_matching_names_cannot_join_independent_applications(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    web = tmp_path / "web"
    (web / "bound.tsx").write_text("""const Order = gql`query Load { basket }`
function Basket(){useQuery(Order); fetch('/basket')}
const page=<Route path="/basket" element={<Basket/>}/>""")
    remote = other / "server.cs"
    remote.write_text("""[Route("basket")] class BasketController {
 [HttpGet] public void Fetch(){ mediator.Send(new BasketRequest()); }
}
class BasketHandler : IRequestHandler<BasketRequest, string> {}
[ExtendObjectType(OperationTypeNames.Query)]
class Queries { public string GetBasket()=>null; }""")
    (other / "docs.graphql").write_text("query Status { basket }\nquery Load { basket }")
    alternate = WorkspaceConfig(cfg.app, repos=(*cfg.repos, Repo("other", str(other), "backend")))
    with closing(db.connect(tmp_path / "state.db")) as conn:
        sync_repos(conn, alternate.repos)
        assert not compute_impact(conn, alternate, "other:server.cs").pages
        assert not compute_impact(conn, alternate, "other:docs.graphql").pages
        text = explain(conn, alternate, "/basket")
        assert "other:" not in text and "application" in text, text
        (web / "local.cs").write_text(remote.read_text())
        sync_repos(conn, alternate.repos)
        assert not compute_impact(conn, alternate, "other:server.cs").pages
        assert [p.route_pattern for p in compute_impact(conn, alternate, "web:local.cs").pages] == ["/basket"]
        text = explain(conn, alternate, "/basket")
        assert "other:" not in text and "GetBasket" in text and "handles Fetch GET" in text, text


@pytest.mark.parametrize(
    ("name", "before", "after"),
    [
        ("views.config.json", '"/current"', '"/other"'),
        ("views.config.json", '"paths":', '"paths":["/other"],"paths":'),
        ("views.config.json", '"origin":', '"origin":"https://other.example.test","origin":'),
        ("host.tsx", "selected.origin", "'*'"),
        ("host.tsx", "{ref: item.ref}", "{ref: item.ref, src: other}"),
        ("host.tsx", "{ref: item.ref}", "{ref: item.ref, ...settings}"),
        ("host.tsx", "{ref: item.ref}", "{ref: item.ref, srcDoc: markup}"),
        ("host.tsx", "{route, quota}", "{route, limit: quota}"),
        ("host.tsx", "function send()", "function send(load)"),
        ("host.tsx", "function send()", "function send(selected)"),
        ("host.tsx", "item.paths", "item.routes"),
        ("child.tsx", "e.source !== window.parent", "e.source !== window.opener"),
        ("child.tsx", "'message'", "'message-body'"),
        ("child.tsx", "function receive(e)", "function receive(other)"),
        ("child.tsx", "function receive(e)", "function receive(e, update)"),
        ("child.tsx", "!valid(quota)", "!valid(route)"),
        ("child.tsx", "|| !valid(quota)", "&& !valid(quota)"),
        ("child.tsx", "update({route, quota})", "update({route, quota: 0})"),
        ("tsconfig.json", "./*", "./unknown/*"),
        ("vite.config.ts", "env.HOST", "env.OTHER"),
        ("store.ts", "paths.includes(route)", "false"),
        ("store.ts", "src:origin", "src:other"),
        ("host.tsx", "  send()", "  unrelated()"),
        ("child.tsx", "function Main()", "function Main(Shell)"),
    ],
)
def test_frame_message_needs_both_ends_after_refresh(
    tmp_path: Path, name: str, before: str, after: str
) -> None:
    cfg = workspace(tmp_path)
    web = tmp_path / "web"
    frame_app(web)
    with closing(db.connect(tmp_path / "warm.db")) as warm, closing(db.connect(tmp_path / "cold.db")) as cold:
        sync_repos(warm, cfg.repos)
        file = web / name
        original = file.read_text()
        assert before in original
        file.write_text(original.replace(before, after))
        for conn in (warm, cold):
            sync_repos(conn, cfg.repos)
            page = compute_impact(conn, cfg, "load").pages[0]
            assert "initial state" in page.reason and "postMessage" not in page.reason, page.reason
            trace = explain(conn, cfg, "/current")
            assert "unresolved frame message" in trace and "postMessage" not in trace, trace


def test_cap_names(tmp_path: Path) -> None:
    workspace(tmp_path)
    web = tmp_path / "web"
    frame_app(web)

    def frame(n: int, path: str) -> None:
        paths = ", ".join(f'"/view{i}"' for i in range(n - 1))
        (web / "views.config.json").write_text(CONFIG.replace('"/current"', paths + ', "' + path + '"'))

    frame(129, "/current")
    labels = "".join(f"<b>Drift {i}</b>" for i in range(70))
    page = web / "Snow.tsx"
    page.write_text(f"function Snow(){{return <><i>{'Flake ' * 22}</i>{labels}</>}}")
    condition = " && ".join(f"flags.enabled{i}" for i in range(25))
    guard = web / "Hill.tsx"
    guard.write_text(f"function Hill({{flags}}){{if({condition}) return <Snow/>;return null}}")
    for flags in (("--full",), ()):
        report = command(tmp_path, "map", "sync", *flags)
        for detail in (
            "UI text truncated at 60",
            "UI text shortened at 80",
            "condition exceeds 240",
            "frame routes exceed 128",
            "expression truncated at 160",
        ):
            assert "Gap: Source 1 " + detail in report, report
    trace = command(tmp_path, "trace", "/current")
    assert "unresolved frame message" in trace and "frame routes exceed 128" in trace, trace
    assert "ambiguous" not in trace
    frame(128, "/" + "x" * 121)
    page.write_text("function Snow(){return null}")
    guard.unlink()
    report = command(tmp_path, "map", "sync")
    assert "frame path exceeds 120" in report
    trace = command(tmp_path, "trace", "/current")
    assert "frame path exceeds 120" in trace and "ambiguous" not in trace, trace
    assert (
        "UI text" not in report and "frame routes exceed" not in report and "condition exceeds" not in report
    )
    frame(128, "/" + "x" * 120)
    assert "frame path exceeds" not in command(tmp_path, "map", "sync")


def test_missing_guard(tmp_path: Path) -> None:
    cfg = workspace(tmp_path)
    file = tmp_path / "web/Guard.tsx"
    file.write_text("function Glass({row}){if(row.glows){} if(row.password){} }")
    summary = command(tmp_path, "map", "sync").splitlines()
    assert [line for line in summary if "no effect found" in line] == [
        "Note: Source 1 guard with no effect found in 1 file."
    ]
    with closing(db.connect(tmp_path / ".dokimos/state.db")) as conn:
        report = explain(conn, cfg, TraceQuery("row.glows", kind="setting"))
        assert "Gap: Possible guard, no effect found at web:Guard.tsx" in report
        assert not db.meta(conn, "knowledge:guard:row.password")
        file.write_text("function Glass({row}){if(row.glows)return <Glow/>}")
        sync_repos(conn, cfg.repos)
        assert "no effect found" not in explain(conn, cfg, TraceQuery("row.glows", kind="setting"))
