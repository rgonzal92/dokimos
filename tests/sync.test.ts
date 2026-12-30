import {
  mkdirSync,
  mkdtempSync,
  renameSync,
  rmSync,
  symlinkSync,
  truncateSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, expect, test } from "vitest";
import { syncMap } from "../src/codemap/sync.ts";
import { connectMap } from "../src/store/db.ts";
import * as nav from "../src/store/navigation.ts";
import { lookupMap } from "../src/surface/map-lookup.ts";

const roots: string[] = [];
afterEach(() => {
  for (const root of roots.splice(0)) rmSync(root, { recursive: true, force: true });
});
function sample() {
  const base = mkdtempSync(join(tmpdir(), "sync-"));
  roots.push(base);
  const root = join(base, "app");
  mkdirSync(root);
  const file = (name: string, s: string) => writeFileSync(join(root, name), s);
  file(
    "order.tsx",
    'import {Edit} from "./edit"; export const views = <Route path="/orders/:order" element={<Edit/>} />;',
  );
  file("edit.tsx", 'export function Edit(){return <input required name="name" />}');
  file("util.ts", "export const common=1;");
  const path = join(base, "map.db");
  const repos = [{ id: "web", root, role: "frontend" }] as const;
  return { path, root, file, repos, run: (full = false) => syncMap(path, repos, { full }) };
}
test("refresh reuses unchanged summaries, invalidates direct imports and normalizes routes", () => {
  const { run, file, path } = sample();
  expect(run()).toMatchObject({ parsed: 3, reused: 0 });
  expect(run()).toMatchObject({ parsed: 0, reused: 3 });
  file("edit.tsx", "export function Edit() { return null; }");
  expect(run()).toMatchObject({ parsed: 2, reused: 1 });
  expect(run(true)).toMatchObject({ parsed: 3, reused: 0 });
  const db = connectMap(path);
  try {
    expect(db.prepare("SELECT route_pattern FROM pages").pluck().all()).toContain("/orders/:id");
  } finally {
    db.close();
  }
});

test("a failed Git listing after extraction preserves the last published Generation", () => {
  const { path, repos, run } = sample();
  const original = run();
  let requests = 0;
  expect(() =>
    syncMap(path, repos, {
      git(_cwd, operation) {
        if (operation !== "ls-files") return "";
        return ++requests === 1 ? "order.tsx\0" : null;
      },
    }),
  ).toThrow(/Git could not list/);
  const db = connectMap(path);
  try {
    expect(db.prepare("SELECT value FROM meta WHERE key='generation'").pluck().get()).toEqual(
      original.generation,
    );
  } finally {
    db.close();
  }
});

test("only assertions that always execute are linked and secrets never reach the cache", () => {
  const { file, run, path } = sample();
  file(
    "order.spec.ts",
    `
 test.describe.skip('no',()=>{test('disabled',async({page})=>page.goto('/orders/8'))})
 test('open',async ({page})=>{
 await page.goto('/orders/7?private=data')
 await test.step('yes',async()=>{await expect(page.getByRole('heading')).toBeVisible()})
 if (other) expect(page).toHaveTitle('conditional')
 await expect(page.getByLabel('Password')).toHaveValue('do-not-save')
 })
 `,
  );
  run();
  const db = connectMap(path);
  try {
    const preview = db.prepare("SELECT group_concat(attrs) FROM code_nodes WHERE kind='test'").pluck().get();
    expect(preview).toContain("toBeVisible");
    expect(preview).toContain("[withheld]");
    expect(preview).not.toMatch(/do-not-save|conditional|disabled/);
    expect(JSON.stringify(db.prepare("SELECT module_json FROM indexed_files").all())).not.toContain(
      "do-not-save",
    );
  } finally {
    db.close();
  }
});

test("a file edited during a sync keeps the text that was read, shows a Gap and is read again next time", () => {
  const { path, run, repos, file } = sample();
  const generation = run().generation;
  const reader = connectMap(path);
  const read = (sql: string) => reader.prepare<[], string>(sql).pluck().all();
  const list = (op: string) => (op === "ls-files" ? "order.tsx\0edit.tsx\0util.ts" : "");
  try {
    let calls = 0;
    file("order.tsx", 'export const views = <Route path="/first" element={<Edit/>} />;');
    const result = syncMap(path, repos, {
      git(_cwd, op) {
        if (op === "ls-files" && ++calls === 2) {
          expect(read("SELECT value FROM meta WHERE key='generation'")).toEqual([generation]);
          file("order.tsx", 'export const views = <Route path="/second" element={<Edit/>} />;');
        }
        return list(op);
      },
    });
    expect(result.warnings).toContainEqual(
      expect.objectContaining({ path: "order.tsx", reason: expect.stringContaining("changed during sync") }),
    );
    expect(read("SELECT name FROM code_nodes WHERE kind='route'")).toEqual(["/first"]);
    const trace = () =>
      lookupMap(path, join(path, "../ledger.db"), { mode: "trace", target: read(routes)[0] });
    const routes = "SELECT name FROM code_nodes WHERE kind='route'";
    expect(trace()).toContain("file changed during sync");
    expect(syncMap(path, repos, { git: (_cwd, op) => list(op) }).parsed).toBe(1);
    expect(read(routes)).toEqual(["/second"]);
    expect(trace()).not.toContain("changed during sync");
  } finally {
    reader.close();
  }
});

test.each(["listing", "commit"])("a %s change during a sync keeps the earlier Generation", (part) => {
  const { path, run, repos } = sample();
  const generation = run().generation;
  let calls = 0;
  const git = (_cwd: string, op: string) => {
    if (op === "ls-files") return ++calls === 2 && part === "listing" ? null : "order.tsx";
    return op === "rev-parse" ? `commit${part === "commit" ? calls : ""}` : "";
  };
  expect(() => syncMap(path, repos, { git })).toThrow(/Git|changed during scan/);
  const db = connectMap(path);
  try {
    expect(db.prepare("SELECT value FROM meta WHERE key='generation'").pluck().get()).toBe(generation);
  } finally {
    db.close();
  }
});

test("a component on two Pages owns its controls once, and a repair on one Page leaves the other alone", () => {
  const { file, run, path } = sample();
  file(
    "edit.tsx",
    'export function Edit(){return <button data-testid="save" onClick={()=>store()}>Save</button>}',
  );
  file(
    "order.tsx",
    'import {Edit} from "./edit";const pages=[{path:"/a",Component:Edit},{path:"/b",Component:Edit}]',
  );
  run();
  const db = connectMap(path);
  const owners = () =>
    db
      .prepare(`SELECT route_pattern route,n.name owner,strategy,selector_value,test_id FROM page_locators
      JOIN locator_cache USING(locator_id) JOIN pages USING(page_id) JOIN code_nodes n ON node_id=owner_node_id
      ORDER BY 1`)
      .all();
  const shared = { owner: "Edit", strategy: "testId", selector_value: "save", test_id: "save" };
  try {
    expect(owners()).toEqual([
      { route: "/a", ...shared },
      { route: "/b", ...shared },
    ]);
    expect(db.prepare("SELECT count(*) FROM locator_cache").pluck().get()).toBe(1);
    const seed = nav.getLocator(db, nav.pageId(db, "/a"), "save");
    if (!seed) throw new Error("Expected a source control");
    nav.rememberControl(db, nav.visit(db, "/a"), { anchor: { ...seed, test_id: "store" }, cached: seed })();
    const repaired = [
      { route: "/a", ...shared, selector_value: "store", test_id: "store" },
      { route: "/b", ...shared },
    ];
    expect(owners()).toEqual(repaired);
    run(true);
    expect(owners()).toEqual(repaired);
  } finally {
    db.close();
  }
});

test("a newer completed refresh wins over stale work without replacing saved evidence", () => {
  const { path, repos, run, file } = sample();
  run();
  let latest = "";
  expect(() =>
    syncMap(path, repos, {
      now: () => {
        file("edit.tsx", "export function Edit(){return <button>Save</button>}");
        latest = run().generation;
        return 1;
      },
    }),
  ).toThrow(/newer/);
  expect(run().generation).toEqual(latest);
});

test("Page Object navigation and control ownership follow an edit to an imported method", () => {
  const { file, run, path } = sample();
  file("order.tsx", `const routes=[{path:'/orders',Component:Edit},{path:'/invoices', Component:Edit}]`);
  file(
    "page.spec.ts",
    `
 import { Screen as Page } from "./pom";
 test("apply",async ({page})=>{const view=new Page(page);await view.show();await page.getByTestId('apply').click();await view.next();await page.getByTestId('stale').click()})`,
  );
  const db = connectMap(path);
  try {
    for (const target of ["/orders", "/invoices"]) {
      file(
        "pom.ts",
        `export class Screen { async show(){ await this.page.goto('${target}') } async next(){ await this.page.goto(unknown) }}`,
      );
      run();
      const rows = db
        .prepare(
          "SELECT route_pattern,intent FROM page_locators JOIN pages USING(page_id) WHERE intent IN ('apply','stale')",
        )
        .all();
      expect(rows).toEqual([{ route_pattern: target, intent: "apply" }]);
      expect(run().parsed).toBe(0);
    }
  } finally {
    db.close();
  }
});

test("a Page Object click requires a unique destination and never seeds later controls", () => {
  const { file, path, run } = sample();
  file(
    "order.tsx",
    `
 function Orders(){return <a href="/checkout">Continue</a>}
 function Checkout(){return <h1>Payment</h1>}
 const pages=[{path:'/orders',Component:Orders},{path:'/checkout',Component:Checkout}]`,
  );
  file(
    "pom.ts",
    `export function screens(page){return {async open(name){await page.getByRole("link",{name}).click()}}}`,
  );
  file(
    "page.spec.ts",
    `import {screens} from './pom'
 test("checkout",async({page})=>{const app=screens(page);await app.open("Continue");await page.getByTestId("wrong").click()})`,
  );
  run();
  const db = connectMap(path);
  try {
    const titles = () =>
      db
        .prepare(
          "SELECT route_pattern FROM pages JOIN page_nodes p USING(page_id) JOIN code_edges ON dst=p.node_id JOIN code_nodes t ON t.node_id=src WHERE t.kind='test' AND t.name='checkout'",
        )
        .pluck()
        .all();
    expect(titles()).toEqual(["/checkout"]);
    expect(db.prepare("SELECT 1 FROM page_locators WHERE intent='wrong'").get()).toBeUndefined();
    file("other.tsx", 'function Other(){return <a href="/orders">Continue</a>}');
    run();
    expect(titles()).toEqual([]);
  } finally {
    db.close();
  }
});

test("an unavailable repository is distinct from an empty repository and can return", () => {
  const { root, run, path } = sample();
  const first = run();
  renameSync(root, `${root}-missing`);
  const absent = run();
  expect(absent.generation).not.toEqual(first.generation);
  expect(absent.warnings[0]?.reason).toContain("unavailable");
  const db = connectMap(path);
  try {
    expect(db.prepare("SELECT last_synced_ms FROM repos").pluck().get()).toBeNull();
    renameSync(`${root}-missing`, root);
    expect(run().parsed).toBe(3);
    expect(db.prepare("SELECT last_synced_ms FROM repos").pluck().get()).toBeTypeOf("number");
  } finally {
    db.close();
  }
});

test("after a browser has used a source control and frame, a full refresh preserves them", () => {
  const { run, file, path } = sample();
  file(
    "edit.tsx",
    `export function Edit(){return <><iframe id="payment"/><button data-testid="save">Pay</button></>}`,
  );
  run();
  const db = connectMap(path);
  try {
    const id = nav.pageWriter(db)("/orders/:id");
    const seed = nav.getLocator(db, id, "save");
    expect(seed?.frame_chain).toBe("#payment");
    if (!seed) throw new Error("Expected a source control");
    expect(nav.rememberControl(db, nav.visit(db, "/orders/1"), { anchor: seed, cached: seed })()?.[0]).toBe(
      "stored",
    );
    file("edit.tsx", "export function Edit(){return <div/>;}");
    run(true);
    expect(nav.getLocator(db, id, "save")?.frame_chain).toBe("#payment");
    expect(nav.pageFrame(db, id)).toBe("#payment");
  } finally {
    db.close();
  }
});

test("only safe source files count and a previous Git repository cannot fall back to walking excluded files", () => {
  const { root, file, repos, path } = sample();
  symlinkSync(join(root, "edit.tsx"), join(root, "other.tsx"));
  file("absent.spec.ts", "test('excluded',()=>page.goto('/orders/8'))");
  let logArgs: string[] | undefined;
  const result = syncMap(path, repos, {
    git: (_, cmd, ...args) => {
      if (cmd === "ls-files") return "edit.tsx\0other.tsx\0";
      if (cmd === "log") {
        logArgs = args;
        return "edit.tsx\0";
      }
      return "c".repeat(40);
    },
  });
  expect(logArgs).toContain("--since=30 days ago");
  expect(result.parsed).toBe(1);
  expect(() => syncMap(path, repos, { git: () => null })).toThrow(/Git could not list/);
});

test.each([
  "let found = false; found &&= CHECK",
  "let found = true; found ||= CHECK",
  "let found = 0; found ??= CHECK",
  "const {ok = CHECK} = {ok:true}",
  "const [ok = CHECK] = [true]",
  "maybe?.add(CHECK)",
  "maybe?.make().add(CHECK)",
  "maybe?.[CHECK]",
  "if(ready) CHECK",
  "await test.step('inner', async step=>{ step.skip(true); CHECK })",
])("skip conditional assertions in steps while keeping later checks (%s)", (conditional) => {
  const { file, run, path } = sample();
  file(
    "order.spec.ts",
    `test('proof', async ({page})=>{
   await page.goto("/orders/7");
   await test.step('proof',async()=>{
    await expect(before).toBeVisible();
    ${conditional.replace("CHECK", "await expect(hidden).toBeVisible()")};
    await expect(after).toBeVisible();
   });
  })`,
  );
  run();
  const db = connectMap(path);
  try {
    const saved = db.prepare("SELECT group_concat(attrs) FROM code_nodes WHERE kind='test'").pluck().get();
    expect(saved).toContain("expect(before)");
    expect(saved).toContain("expect(after)");
    expect(saved).not.toContain("hidden");
  } finally {
    db.close();
  }
});

test("a re-exported default changing name and a Page Object edit invalidate callers behind barrels", () => {
  const { file, run, path } = sample();
  file("index.ts", 'export { default as Screen } from "./edit";export { POM } from "./pom";');
  file(
    "order.tsx",
    'import {Screen} from "./index";const pages = [ {path:"/orders",Component:Screen},{path:"/items",Component:Screen} ]',
  );
  file(
    "main.spec.ts",
    'import {POM} from "./index"; test("open", async({page})=>{await new POM(page).open()})',
  );
  const db = connectMap(path);
  try {
    for (const [name, target] of [
      ["Orders", "/orders"],
      ["Items", "/items"],
    ] as const) {
      file("edit.tsx", `export default function ${name}(){return <button>Go</button>}`);
      file("pom.ts", `export class POM {async open(){await this.page.goto('${target}')}}`);
      run();
      expect(
        db
          .prepare(
            "SELECT route_pattern FROM pages JOIN page_nodes USING(page_id) JOIN code_edges ON dst=node_id AND kind='visits'",
          )
          .pluck()
          .all(),
      ).toEqual([target]);
      expect(
        db
          .prepare(
            "SELECT DISTINCT name FROM code_nodes JOIN code_edges ON node_id=dst WHERE code_edges.kind='render'",
          )
          .pluck()
          .all(),
      ).toEqual([name]);
    }
  } finally {
    db.close();
  }
});
test("two copies of a component cannot supply a unique control or frame, but a partial test selector preserves a unique source identity", () => {
  const { file, path, run } = sample();
  file(
    "order.tsx",
    `
 function Badge(){return <><button data-testid="preview">Review</button><iframe id="detail"/></>}
 function One(){return <Badge/>}
 function Two(){return <><Badge/><Badge/></>}
 const urls=[{path:'/single',Component:One},{path:'/double',Component:Two}]`,
  );
  file(
    "main.spec.ts",
    `test('preview',async({page})=>{
  await page.goto('/single');await page.getByTestId('preview').click();
  await page.goto('/double');await page.getByTestId('preview').click()
 })`,
  );
  run();
  const db = connectMap(path);
  try {
    const writePage = nav.pageWriter(db);
    const one = writePage("/single"),
      two = writePage("/double");
    expect(nav.getLocator(db, one, "preview")?.aria_name).toBe("Review");
    expect(nav.pageFrame(db, one)).toBe("#detail");
    expect(nav.getLocator(db, two, "preview")).toBeFalsy();
    expect(nav.pageFrame(db, two)).toBe("");
  } finally {
    db.close();
  }
});
test.each([
  "await test.step('save',async()=>{ test.skip() })",
  "await test.step('save',async()=>{ throw new Error() })",
  "await test.step('save',async()=>{await test.step('inner',async()=>{throw err})})",
])("a step that exits the test cannot establish later coverage (%s)", (body) => {
  const { file, path, run } = sample();
  file(
    "proof.spec.ts",
    `
 test.describe('omitted',()=>{if (pending) test.skip();test('omitted',()=>page.goto('/orders/2'))})
 test('scope',async({page})=>{await page.goto('/orders/1');${body};await expect(total).toBe(5)})
 test('available',async({page})=>{await page.goto('/orders/4');await test.step('return',()=>{return});expect(safe).toBe(1)})`,
  );
  run();
  const db = connectMap(path);
  try {
    const saved = db.prepare("SELECT group_concat(attrs) FROM code_nodes WHERE kind='test'").pluck().get();
    expect(saved).not.toMatch(/omitted|expect\(total\)/);
    expect(saved).toContain("expect(safe)");
  } finally {
    db.close();
  }
});
test.each([
  "await page.getByRole('link',{name,exact:false}).click()",
  "await page.getByRole('link',{name}).click();await page.getByRole('link',{name:'Other'}).click()",
  "name = name + '!';await page.getByRole('link',{name}).click()",
])("ambiguous Page Object links do not establish a visit (%s)", (body) => {
  const { file, path, run } = sample();
  file("edit.tsx", `export function Edit(){return <a href="/orders/8">Details</a>}`);
  file("app.ts", `export function app(page){return {async open(name){${body}}}}`);
  file(
    "main.spec.ts",
    `import {app} from './app';test('go',async({page})=>{await app(page).open('Details')})`,
  );
  run();
  const db = connectMap(path);
  try {
    expect(db.prepare("SELECT count(*) FROM code_edges WHERE kind='visits'").pluck().get()).toBe(0);
  } finally {
    db.close();
  }
});
test("a dynamic HTTP verb and a mutation sharing a query name never imply a verified server binding", () => {
  const { root, repos, path, file } = sample();
  const service = join(root, "../service");
  mkdirSync(service);
  file("edit.tsx", `export function Edit(){fetch('/orders',{method:chooseVerb()});return null}`);
  file("query.graphql", "query MyOrders { orders }");
  writeFileSync(
    join(service, "Orders.cs"),
    `
 [Route("orders")] public class OrdersController { [HttpDelete] public object Remove(){return null;} }
 [ExtendObjectType("Mutation")] public class Mutations {public object Orders(){return null;}}`,
  );
  syncMap(path, [...repos, { id: "service", role: "backend", root: service }]);
  const db = connectMap(path);
  try {
    expect(
      db
        .prepare("SELECT count(*) FROM code_edges x JOIN code_edges y ON x.dst=y.src AND y.kind='handles'")
        .pluck()
        .get(),
    ).toBe(0);
    expect(db.prepare("SELECT count(*) FROM code_nodes WHERE kind IN ('api','resolver')").pluck().get()).toBe(
      2,
    );
  } finally {
    db.close();
  }
});

test("the size limit is inclusive and a skipped route is removed until the source shrinks", () => {
  const { run, root, file } = sample();
  const limit = 32 * 1024 * 1024;
  file("data.json", "");
  truncateSync(join(root, "data.json"), limit);
  const before = run();
  expect(before.pages).toBe(1);
  expect(before.warnings.map((w) => w.reason).join()).not.toContain("32 MiB");
  truncateSync(join(root, "order.tsx"), limit + 1);
  const skipped = run();
  expect(skipped.pages).toBe(0);
  expect(skipped.warnings).toContainEqual(
    expect.objectContaining({ path: "order.tsx", reason: expect.stringContaining("32 MiB") }),
  );
  file("order.tsx", 'export const views = <Route path="/again" element={<Edit/>} />;');
  expect(run().pages).toBe(1);
});
test("a file growing past the limit during validation still reports a change", () => {
  const { path, root, repos } = sample();
  let listings = 0;
  const result = syncMap(path, repos, {
    git(_cwd, op) {
      if (op !== "ls-files") return "";
      if (++listings === 2) truncateSync(join(root, "order.tsx"), 32 * 1024 * 1024 + 1);
      return "order.tsx\0";
    },
  });
  expect(result.warnings).toContainEqual(
    expect.objectContaining({ path: "order.tsx", reason: expect.stringContaining("changed during sync") }),
  );
});

test("oversized files do not consume the list of excluded build files", () => {
  const { root, file, run } = sample();
  for (let i = 0; i < 101; i++) {
    const name = `data${i}.json`;
    file(name, "");
    truncateSync(join(root, name), 32 * 1024 * 1024 + 1);
  }
  mkdirSync(join(root, "dist"));
  file("dist/a.ts", "export const value=1;");
  const { warnings } = run();
  expect(warnings).toContainEqual(
    expect.objectContaining({ path: "dist/a.ts", reason: expect.stringContaining("excluded") }),
  );
});
