import { cpSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { expect, onTestFinished, test } from "vitest";
import { syncMap } from "../src/codemap/sync.ts";
import { connectMap } from "../src/store/db.ts";
import { lookupMap } from "../src/surface/map-lookup.ts";

function workspace(files: Record<string, string>, server = false) {
  const base = mkdtempSync(join(tmpdir(), "impact-"));
  for (const [name, text] of Object.entries(files)) {
    mkdirSync(dirname(join(base, "web", name)), { recursive: true });
    writeFileSync(join(base, "web", name), text);
  }
  if (server) cpSync("tests/fixtures/csharp", join(base, "api"), { recursive: true });
  const path = join(base, "map.db");
  const api = server ? [{ id: "api", root: join(base, "api"), role: "backend" }] : [];
  syncMap(path, [{ id: "web", root: join(base, "web"), role: "frontend" }, ...api]);
  onTestFinished(() => rmSync(base, { recursive: true, force: true }));
  const query = (target: string, extra = {}) =>
    lookupMap(path, join(base, "ledger.db"), { mode: "impact", target, ...extra });
  const json = (target: string, extra = {}) =>
    JSON.parse(query(target, { details: true, ...extra }).split("\n")[1] ?? "");
  return { path, query, json };
}
const routes = (json: { pages: { list: { route: string }[] } }) =>
  json.pages.list.map((page) => page.route).sort();
const names = (list: { name: string }[]) => list.map((item) => item.name).sort();

const shop = {
  "routes.tsx": `import {Orders} from './Orders';import {Admin} from './Admin';import {About} from './About';
    export const pages=[{path:'/orders/:id',Component:Orders},{path:'/admin',Component:Admin},{path:'/about',Component:About}]`,
  "save.ts": "export function useSave(id){return fetch('/api/orders/'+id,{method:'PUT'})}",
  "Orders.tsx": `import {useSave} from './save'; export function Orders(){useSave(1);return <button data-testid="save">Save</button>}`,
  "Admin.tsx": `import {useSave} from './save'; export function Admin(){useSave(2);missing();return <button data-testid="apply">Apply</button>}`,
  "About.tsx": `import {Gone} from './gone'; export function About(){return <Gone/>}`,
  "a.spec.ts": `test('saves an order',async({page})=>{await page.goto('/orders/7');await page.getByTestId('save').click()});
    test('reads about',async({page})=>{await page.goto('/about')});`,
};

test("a C# validator leads back to the Pages, controls, API Contract, rules and tests it can affect", () => {
  const { query, json } = workspace(shop, true);
  const report = json("UpdateOrderValidator");
  expect(routes(report)).toEqual(["/admin", "/orders/:id"]);
  expect(report.pages).toMatchObject({ total: 2, untested: 1, next: null });
  expect(report.pages.list.find((p: { route: string }) => p.route === "/orders/:id")).toMatchObject({
    samples: ["/orders/7"],
    tests: "linked",
  });
  expect(report.components.list).toEqual(
    expect.arrayContaining([
      expect.objectContaining({
        name: "Orders",
        tested: true,
        controls: [{ strategy: "testId", value: "save", name: "Save", role: "button" }],
      }),
      expect.objectContaining({ name: "Admin", tested: false }),
    ]),
  );
  expect(names(report.contracts.list)).toEqual(["rest:PUT /api/orders/{param}"]);
  const rules = report.rules.list.map((rule: { text: string }) => rule.text);
  expect(rules).toEqual(expect.arrayContaining(["Reference max 20", expect.stringContaining("StaffOnly")]));
  expect(report.tests).toMatchObject({
    total: 1,
    list: [{ file: "web:a.spec.ts", tests: [{ line: 1, title: "saves an order" }] }],
  });
  expect(report.unresolved.list).toEqual([]);
  const text = query("UpdateOrderValidator");
  expect(text).toMatch(/^\/orders\/:id .*UpdateOrderValidator → .* → rest:PUT/m);
  expect(text).toContain("Open /orders/7 for /orders/:id");
  expect(text).toContain("Check /admin");
  expect(text).not.toContain("reads about");
});

test("a report lists only the Gaps on its own paths", () => {
  const { json } = workspace(shop);
  const missing = expect.objectContaining({ target: "Gone" });
  expect(json("About").unresolved.list).toContainEqual(missing);
  const saved = json("useSave");
  expect(saved.unresolved.list).not.toContainEqual(missing);
  expect(routes(saved)).toEqual(["/admin", "/orders/:id"]);
});

test("a file, class, API Contract and entry number are all valid targets", () => {
  const { path, json } = workspace(shop, true);
  const pages = ["/admin", "/orders/:id"];
  const db = connectMap(path);
  const id = db.prepare("SELECT node_id FROM code_nodes WHERE name='UpdateOrderValidator'").pluck().get();
  db.close();
  for (const target of [
    "api:Shop.Application/Orders/UpdateOrder.cs",
    "OrderService",
    "rest:PUT /api/orders/{param}",
    String(id),
  ])
    expect(routes(json(target))).toEqual(pages);
  expect(json("99999999").pages.total).toBe(0);
});

test("components and functions that call each other end the walk", () => {
  const { json } = workspace({
    "routes.tsx": `import {Tree} from './Tree'; export const pages=[{path:'/tree',Component:Tree}]`,
    "Tree.tsx": `import {Branch} from './Branch'; export function Tree(){return <Branch/>}`,
    "Branch.tsx": `import {Tree} from './Tree'; import {even} from './math'; export function Branch(){even(2);return <Tree/>}`,
    "math.ts":
      "export function even(n){return n?odd(n-1):true} export function odd(n){return n?even(n-1):false}",
  });
  for (const target of ["odd", "Tree", "Branch"]) expect(routes(json(target))).toEqual(["/tree"]);
});

test("many users of a component, hook or API are all followed, but a general helper still stops", () => {
  const count = 14;
  const ids = Array.from({ length: count }, (_, i) => i);
  const { json, query } = workspace({
    "routes.tsx": `${ids.map((i) => `import {View${i}} from './View${i}';`).join("")}
      export const pages=[${ids.map((i) => `{path:'/view${i}',Component:View${i}}`).join(",")}]`,
    "ui.tsx": `import {tidy} from './tidy'; export function Badge(){tidy();return <b/>}`,
    "tidy.ts": "import {deep} from './deep'; export function tidy(){return deep()}",
    "deep.ts": "export function deep(){return 1}",
    "load.ts": "export function useLoad(){return fetch('/api/items')}",
    ...Object.fromEntries(
      ids.map((i) => [
        `View${i}.tsx`,
        `import {Badge} from './ui';import {useLoad} from './load';import {tidy} from './tidy';
        export function View${i}(){useLoad();tidy();return <Badge/>}`,
      ]),
    ),
  });
  for (const target of ["Badge", "useLoad", "rest:GET /api/items", "tidy"])
    expect(json(target, { top: 50 }).pages.total).toBe(count);
  const stopped = json("deep");
  expect(stopped.pages.total).toBe(0);
  expect(stopped.gaps).toContain(
    "tidy has 15 callers (>10 cutoff). Run impact tidy to retrieve callers in bounded pages.",
  );
  const first = json("Badge", { top: 5 });
  const second = json("Badge", { top: 5, after: first.pages.next });
  expect(new Set([...routes(first), ...routes(second)]).size).toBe(10);
  expect(query("Badge", { top: 5 })).toContain("affected Pages not shown (9)");
});

test("a Page lists controls from deeply nested components", () => {
  const depth = 20;
  const { json } = workspace({
    "routes.tsx": `import {L0} from './L'; export const pages=[{path:'/deep',Component:L0}]`,
    "L.tsx": `${Array.from({ length: depth }, (_, i) => `export function L${i}(){return <L${i + 1}/>}`).join("\n")}
      export function L${depth}(){return <button data-testid="deep">Deep</button>}`,
    "a.spec.ts":
      "test('deep',async({page})=>{await page.goto('/deep');await page.getByTestId('deep').click()});",
  });
  const report = json(`L${depth}`);
  expect(routes(report)).toEqual(["/deep"]);
  expect(report.components.list[0]).toMatchObject({ name: `L${depth}`, tested: true });
});
