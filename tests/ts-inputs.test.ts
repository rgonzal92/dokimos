import { expect, test } from "vitest";
import { bindInputs, project } from "../src/codemap/ts/index.ts";
import type { FrameRoute } from "../src/core/config.ts";

function routes(files: Record<string, string>, frameRoutes: FrameRoute[] = []) {
  const app = project("/virtual", new Map(Object.entries(files)));
  const summaries = new Map(Object.keys(files).map((path) => [path, app.extract(path)]));
  bindInputs(summaries, frameRoutes);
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
test("declarative frame_routes binds consumed postMessage fields across frameworks without Vite AST rules", () => {
  const child = `
function View(){
  const [data,update]=useState(null);
  return <>
    <Route path="/current" element={<Meter max={data.quota}/>}/>
    <Route path="/unused" element={<Idle max={data.quota}/>}/>
  </>;
}
function Meter({max}){return <span>{max}</span>}
function Idle({max}){return null}`;
  const frameRoutes: FrameRoute[] = [
    {
      origin: "https://frame.example.test",
      paths: ["/current", "/unused"],
      producers: { quota: "data.ts#load" },
    },
  ];
  const mapped = routes({ "child.tsx": child }, frameRoutes);
  expect(mapped.find((r) => r.name === "/current")?.refs).toContainEqual(["reader", "data.ts#load"]);
  expect(mapped.find((r) => r.name === "/unused")?.refs).not.toContainEqual(["reader", "data.ts#load"]);
  const unconfigured = routes({ "child.tsx": child }, []);
  expect(unconfigured.find((r) => r.name === "/current")?.refs).not.toContainEqual([
    "reader",
    "data.ts#load",
  ]);
});
