import { expect, test } from "vitest";
import { bindInputs, project } from "../src/codemap/ts/index.ts";

function routes(files: Record<string, string>) {
  const app = project("/virtual", new Map(Object.entries(files)));
  const summaries = new Map(Object.keys(files).map((path) => [path, app.extract(path)]));
  bindInputs(summaries);
  return [...summaries.values()].flat().filter((s) => s.kind === "route");
}
test("only proven readers link to an imported setting producer through alias and prop changes", () => {
  const items = routes({
    "settings.ts": 'export function readLimit(){return localStorage.getItem("limit")}',
    "wrapper.tsx": `
      export function Screen({limit: cutoff}){return <Badge amount={cutoff}/>}
      function Badge(props){const minutes=props.amount;return <span>{minutes}</span>}
      export function Ignore({limit}){return null}
    `,
    "shell.tsx": `
      import {readLimit as load} from "./settings";
      import {Screen,Ignore} from "./wrapper";
      function Shell(){
        const saved=load();
        return <>
          <Route path="/yes" element={<Screen limit={saved}/>}/>
          <Route path="/no" element={<Ignore limit={saved}/>}/>
          <Route path="/overridden" element={<Screen limit={saved} {...more}/>}/>
        </>
      }
    `,
  });
  expect(items.filter((s) => s.refs.some(([kind]) => kind === "reader")).map((s) => s.name)).toEqual([
    "/yes",
  ]);
  expect(items[0]?.refs).toContainEqual(["reader", "settings.ts#readLimit"]);
  expect(items[2]?.issues).toContain("unresolved input");
});
test("initial state requires a returned field and a consuming expression within six components", () => {
  const items = routes({
    "app.tsx": `
    function readLimit(){return 10}
    function other(){return null}
    function Shell(){
      const [state,setState]=useState(()=>{
        const limit=readLimit();
        const ignored=other();
        return {limit};
      });
      return <>
        <Route path="/admin" element={allowed ? <Admin amount={state.limit} other={state.ignored}/> : null}/>
        <Route path="/loop" element={<Loop amount={state.limit}/>}/>
      </>
    }
    function Admin({amount}){const [x]=useState(String(amount));return <b>{x}</b>}
    function Loop({amount}){return <Loop amount={amount}/>}
  `,
  });
  expect(items[0]?.refs.filter(([kind]) => kind === "reader")).toEqual([["reader", "readLimit"]]);
  expect(items[1]?.issues).toContain("limit: parent input past 6 components");
  expect(items[1]?.refs).not.toContainEqual(["reader", "readLimit"]);
});
const sender = `import frames from "./frames.json";
import {matches, frame, load} from "./data";
export function Shell(){
 const [items]=useState(()=>Object.entries(frames).map(([id,row])=>({id,...row,ref:createRef()})));
 const active=items.find(item=>matches(item.paths,route));
 function send(){
   const quota=load();
   active.ref.current?.contentWindow?.postMessage({route,quota},active.origin);
 }
 send();
 return items.map(item=>frame(item.id,item,active===item,{ref:item.ref}));
}`;
const receiver = `import frames from "./frames.json";
import {Shell} from "./host";
import {matches} from "./data";
function View({config}){
 const [data,update]=useState(null);
 useEffect(()=>{
   function receive(e){
     if(e.origin!==import.meta.env.HOST||e.source!==window.parent)return;
     const {route,quota}=e.data??{};
     if(!matches(config.paths,route)||!valid(quota))return;
     update({route,quota});
   }
   window.addEventListener("message",receive);
 },[config]);
 return <Route path="/current" element={<Meter max={data.quota}/>}/>;
}
function Meter({max}){return <span>{max}</span>}
function Main(){
 const current=Object.values(frames).find(item=>item.origin===location.origin);
 return current?<View config={current}/>:ready&&<Shell/>;
}`;
function message(host = sender, child = receiver) {
  return routes({
    "host.tsx": host,
    "child.tsx": child,
    "frames.json": '{"a":{"paths":["/current"],"origin":"https://frame.example.test"}}',
    "data.ts": `import {createElement} from "react";
      export function matches(paths,route){return paths.includes(route)}
      export function load(){return localStorage.getItem("quota")}
      export function frame(id,{origin},visible,attrs){return createElement("iframe",{key:id,src:origin,hidden:!visible,...attrs})}`,
    "vite.config.ts": `import frames from "./frames.json";
      const server={host:"app.example.test",port:5173}
      const origin=\`http://\${server.host}:\${server.port}\`
      for(const {origin} of Object.values(frames))serve(origin);
      export default defineConfig({define:{"import.meta.env.HOST":JSON.stringify(origin)},server:{...server}})`,
  })[0];
}
test("a postMessage reader requires the same frame routes, origin, state update and consuming field", () => {
  expect(message()?.refs).toContainEqual(["reader", "data.ts#load"]);
  expect(message(sender.replace("active.origin", '"*"'))?.refs).not.toContainEqual([
    "reader",
    "data.ts#load",
  ]);
  expect(message(sender, receiver.replace("window.parent", "window.opener"))?.issues).toContain(
    "unresolved frame message",
  );
  expect(message(sender, receiver.replace("valid(quota)", "valid(route)"))?.refs).not.toContainEqual([
    "reader",
    "data.ts#load",
  ]);
});
