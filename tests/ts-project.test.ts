import { expect, test } from "vitest";
import { project } from "../src/codemap/ts/index.ts";

test("the referenced project selects aliases only for its own files", () => {
  const map = project(
    "/virtual",
    new Map([
      ["tsconfig.json", '{"files":[],"references":[{"path":"app/tsconfig.web.json"}]}'],
      ["shared.json", '{"compilerOptions":{"baseUrl":".","paths":{"@ui/*":["ui/*"]}}}'],
      ["app/tsconfig.web.json", '{"extends":"../shared.json","include":["src"],"exclude":["src/spec"]}'],
      ["app/src/view.ts", 'import { Card } from "@ui/Card";'],
      ["app/src/spec/test.ts", 'import { Card } from "@ui/Card";'],
      ["ui/Card.ts", "export function Card() {}"],
    ]),
  );
  expect(map.dependencies("app/src/view.ts")).toContain("ui/Card.ts");
  expect(map.dependencies("app/src/spec/test.ts")).not.toContain("ui/Card.ts");
});

test("ES imports and CommonJS calls select different exported package entries and ignore outside files", () => {
  const map = project(
    "/virtual",
    new Map([
      [
        "shared/package.json",
        '{"name":"@sample/shared","exports":{".":{"import":"./esm.ts","require":"./common.cjs"}}}',
      ],
      ["shared/esm.ts", "export const print = () => 1;"],
      ["shared/common.cjs", "exports.print = () => 2;"],
      ["page.ts", 'import { print } from "@sample/shared"; import "../outside";'],
      ["page.cjs", 'const {print} = require("@sample/shared");'],
    ]),
  );
  expect(map.dependencies("page.ts")).toContain("shared/esm.ts");
  expect(map.dependencies("page.cjs")).toContain("shared/common.cjs");
});

test("CommonJS exports and wrapped lazy defaults link to their implementation without executing modules", () => {
  const map = project(
    "/virtual",
    new Map([
      [
        "page.jsx",
        `const {save:handle}=require("./client.cjs");
     const Orders=React.lazy(()=>import("./orders"));
     function Form(){handle();return <Orders/>}
     const routes=<Route path="/orders" element={<Form/>}/>`,
      ],
      ["client.cjs", `throw Error("Do not run");exports.save=()=>fetch("/api/current", {method:"POST"})`],
      ["orders.jsx", `function Detail(){return <button>Open</button>} export default observer(Detail)`],
    ]),
  );
  const items = map.extract("page.jsx");
  expect(map.extract("client.cjs")).toContainEqual(
    expect.objectContaining({ kind: "function", name: "save" }),
  );
  expect(items.find((i) => i.name === "Form")?.refs).toContainEqual(["call", "client.cjs#save"]);
  expect(items.find((i) => i.name === "Orders")?.refs).toContainEqual(["render", "orders.jsx#Detail"]);
});
test("a default swap behind an alias invalidates the original importer", () => {
  const app = project(
    "/virtual",
    new Map([
      ["main.tsx", 'import Screen from "./index"; const route=<Route path="/orders" component={Screen}/>'],
      ["index.ts", 'export {default} from "./page"'],
      ["page.tsx", "function Current(){} export default observer(Current)"],
    ]),
  );
  expect(app.dependencies("main.tsx")).toEqual(["index.ts", "page.tsx"]);
  expect(app.extract("main.tsx").find((s) => s.kind === "route")?.refs).toContainEqual([
    "render",
    "page.tsx#Current",
  ]);
});

test("overlapping project aliases never choose a Page by reference order", () => {
  for (const order of [
    ["one", "two"],
    ["two", "one"],
  ]) {
    const files = new Map([
      ["tsconfig.json", JSON.stringify({ files: [], references: order.map((n) => ({ path: `${n}.json` })) })],
      ["one.json", '{"include":["src"],"compilerOptions":{"paths":{"@ui/*":["one/*"]}}}'],
      ["two.json", '{"include":["src"],"compilerOptions":{"paths":{"@ui/*":["two/*"]}}}'],
      ["one/Page.tsx", "export function Page(){}"],
      ["two/Page.tsx", "export function Page(){}"],
      ["src/view.tsx", 'import {Page} from "@ui/Page"; const r=<Route path="/orders" element={<Page/>}/>'],
    ]);
    const map = project("/virtual", files);
    expect(map.dependencies("src/view.tsx")).toEqual([]);
    expect(map.extract("src/view.tsx").find((s) => s.kind === "route")?.issues).toContain(
      "ambiguous project",
    );
  }
});

test("a missing alias used by a handler is a Gap while an excluded asset is a Note", () => {
  const map = project(
    "/virtual",
    new Map([
      ["tsconfig.json", '{"compilerOptions":{"paths":{"@ui/*":["./lib/*"]}}}'],
      [
        "src/view.tsx",
        'import {openItem} from "@ui/action"; import "./style.css"; export function List(){openItem()}',
      ],
    ]),
  );
  const items = map.extract("src/view.tsx");
  expect(items.find((item) => item.name === "List")?.issues).toContain("configured alias unresolved");
  expect(items.flatMap((s) => s.issues)).toContain("Note: excluded target");
});
