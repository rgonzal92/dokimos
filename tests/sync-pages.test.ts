import { mkdtempSync, rmSync, statSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, expect, test } from "vitest";
import { syncMap } from "../src/codemap/sync.ts";
import { connectMap } from "../src/store/db.ts";

function fixture() {
  const root = mkdtempSync(join(tmpdir(), "page-source-"));
  const path = join(root, "map.db");
  const db = connectMap(path);
  const files = new Set<string>();
  const file = (name: string, text: string) => {
    files.add(name);
    writeFileSync(join(root, name), text);
  };
  const run = (full = false) =>
    syncMap(path, [{ id: "web", root, role: "frontend" }], {
      full,
      git: (_root, cmd) =>
        cmd === "ls-files"
          ? [...files].join("\0")
          : cmd === "log"
            ? ["a.tsx", "b.tsx", "b.tsx", "get.ts"].join("\0")
            : "head",
    });
  const controls = () =>
    db
      .prepare(
        "SELECT route_pattern,intent,page_locators.frame_chain AS frame FROM page_locators JOIN pages USING(page_id)",
      )
      .all();
  afterEachCleanup.push(() => {
    db.close();
    rmSync(root, { recursive: true, force: true });
  });
  return { path, db, run, file, controls };
}
const afterEachCleanup: (() => void)[] = [];
afterEach(() => {
  for (const dispose of afterEachCleanup.splice(0)) dispose();
});
test("competing definitions of one Page withhold source controls and frames and use peak churn", () => {
  const { file, run, db, controls } = fixture();
  for (const name of ["a", "b"]) {
    file(
      `${name}.tsx`,
      `function View(){return <><iframe id="frame${name}"/><button data-testid="button${name}">Submit</button></>}
const page=<Route path="/orders/:${name}" element={<View/>}/>`,
    );
  }
  expect(run().warnings.some((w) => w.reason.includes("ambiguous Page"))).toBe(true);
  expect(controls()).toEqual([]);
  expect(db.prepare("SELECT frame_chain,churn_30d FROM pages").all()).toEqual([
    { frame_chain: "", churn_30d: 2 },
  ]);
});
test("ranking counts changes in called helpers just once per file", () => {
  const { file, run, db } = fixture();
  file("get.ts", "export function read(){return 'hello'}");
  file(
    "a.tsx",
    `import {read} from "./get"; function Home(){return <div>{read()}{read()}</div>}
const page=<Route path="/home" element={<Home/>}/>`,
  );
  run();
  expect(db.prepare("SELECT churn_30d FROM pages").pluck().get()).toBe(2);
});
test("changing a nested Page Object dependency updates the linked test and its controls", () => {
  const { file, run, controls } = fixture();
  file(
    "routes.tsx",
    "const pages=[{path:'/orders',Component:Orders},{path:'/shipments',Component:Shipments}]",
  );
  file("app.ts", "import {visitList} from './nav'; export class App { open(page){visitList(page)} }");
  file(
    "view.spec.ts",
    "import {App} from './app';test('view',async({page})=>{await new App().open(page);await page.getByTestId('submit').click()})",
  );
  for (const route of ["/orders", "/shipments"]) {
    file("nav.ts", `export function visitList(page){return page.goto('${route}')}`);
    run();
    const incremental = controls();
    run(true);
    expect(incremental).toEqual(controls());
    expect(incremental).toEqual([{ route_pattern: route, intent: "submit", frame: "" }]);
  }
});
test("a selector requires a known tab and the full static frame chain", () => {
  const { file, run, controls } = fixture();
  file("routes.tsx", "const pages=[{path:'/orders',Component:Orders}]");
  file(
    "tabs.spec.ts",
    `test('open',async({page})=>{
  await page.goto('/orders')
  await second.getByTestId('remove').click()
  await page.frameLocator(dynamic).getByTestId('unsafe').click()
  await page.frameLocator('#outer').frameLocator('#inner').getByTestId('submit').click()
  })`,
  );
  run();
  expect(controls()).toEqual([{ route_pattern: "/orders", intent: "submit", frame: "#outer >> #inner" }]);
});
test("partial lists of excluded code files state their limit", () => {
  const { file, run } = fixture();
  for (let index = 0; index < 101; index++) file(`${index}.generated.cs`, "");
  expect(run().warnings.at(-1)?.reason).toMatch(/100.*omitted/);
});
test("tabs keep independent destinations and only previously declared immutable selectors resolve", () => {
  const { file, run, controls } = fixture();
  file("routes.tsx", "const pages=[{path:'/first',Component:First},{path:'/second',Component:Second}]");
  file(
    "tab.spec.ts",
    `const first='/first';const frame='#panel'
    test('open',async({page})=>{
      const item='item'
      await page.goto(first)
      await second.goto('/second')
      await page.frameLocator(frame).getByTestId(item).click()
      await second.getByTestId('active').click()
      await page.getByTestId(later).click()
      const later='stale'
    })`,
  );
  run();
  expect(controls()).toEqual(
    expect.arrayContaining([
      { route_pattern: "/first", intent: "item", frame: "#panel" },
      { route_pattern: "/second", intent: "active", frame: "" },
    ]),
  );
  expect(controls()).toHaveLength(2);
});
test("a verified repeat writes less than a full rebuild and still renews the refresh stamp", () => {
  const { path, file, run, db } = fixture();
  for (let i = 0; i < 50; i++) file(`p${i}.tsx`, `export function Panel${i}(){return <div/>}`);
  const first = run();
  const measure = (full: boolean) => {
    db.pragma("wal_checkpoint(TRUNCATE)");
    expect(run(full).generation).toBe(first.generation);
    return {
      bytes: statSync(`${path}-wal`).size,
      stamp: db.prepare("SELECT value FROM meta WHERE key='refresh'").pluck().get(),
    };
  };
  const full = measure(true);
  const repeat = measure(false);
  expect(repeat.bytes).toBeLessThan(full.bytes);
  expect(repeat.stamp).not.toBe(full.stamp);
});
