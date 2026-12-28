import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { expect, onTestFinished, test } from "vitest";
import { syncMap } from "../src/codemap/sync.ts";
import { connectMap } from "../src/store/db.ts";
import { pageObjects } from "../src/store/page-objects.ts";

function workspace() {
  const root = mkdtempSync(join(tmpdir(), "page-objects-"));
  const path = join(root, "map.db");
  const db = connectMap(path);
  const file = (name: string, source: string) => writeFileSync(join(root, name), source);
  const run = () => syncMap(path, [{ root, id: "web", role: "frontend" }]);
  onTestFinished(() => {
    db.close();
    rmSync(root, { recursive: true, force: true });
  });
  return { file, run, db };
}

test("a Page Object hint requires an unambiguous link and a safe class name", () => {
  const { file, run, db } = workspace();
  file(
    "routes.tsx",
    `function Menu(){return <a href="/orders">Orders</a>}
const pages=[{path:'/orders',Component:Orders}]`,
  );
  file(
    "view.spec.ts",
    `class MenuPage { open() {
  return this.page.getByRole("link", {name:"Orders", exact:true}).click()
} }
class TokenSecret { open() { return this.page.goto("/orders") } }
class UnusedPage { open() { return this.page.goto("/orders") } }
test("view", async ({page})=>{
  await new MenuPage(page).open()
  await new TokenSecret(page).open()
  if (condition) await new UnusedPage(page).open()
})`,
  );
  run();
  expect(pageObjects(db, "/orders")).toEqual(["MenuPage"]);
  file("other.tsx", 'function Other(){return <a href="/other">Orders</a>}');
  run();
  expect(pageObjects(db, "/orders")).toEqual([]);
});

test("draft hints use the declared class that opened each Page, even across aliases and cached syncs", () => {
  const { file, run, db } = workspace();
  file("routes.tsx", "const pages=[{path:'/orders/:num',Component:Order},{path:'/list',Component:List}]");
  file(
    "pom.ts",
    `export class OrderView { open() { return this.page.goto('/orders/2') } }
export class ListView { open() { return this.page.goto('/list') } }`,
  );
  file(
    "view.spec.ts",
    `import { OrderView as View, ListView } from "./pom"
test("view", async ({page})=>{
  await new ListView(page).open()
  await new View(page).open()
  await new View(page).open()
})`,
  );
  run();
  expect(pageObjects(db, "/orders/:id")).toEqual(["OrderView"]);
  run();
  expect(pageObjects(db, "/list")).toEqual(["ListView"]);
  file("view.spec.ts", "test('view', async ({page})=>{await page.goto('/list')})");
  run();
  expect(pageObjects(db, "/list")).toEqual([]);
});

test("a Page Object arrow method can navigate through a helper without exposing masked names", () => {
  const { file, run, db } = workspace();
  file("routes.tsx", "const pages=[{path:'/orders/:num',Component:Order}]");
  file(
    "view.spec.ts",
    `function visitOrder(page) { return page.goto('/orders/3') }
class OrderPage { open = () => visitOrder(this.page) }
class MaskedName { open() { return visitOrder(this.page) } }
test("view", async ({page})=>{
  await new OrderPage(page).open()
  await new MaskedName(page).open()
})`,
  );
  run();
  expect(pageObjects(db, "/orders/4")).toEqual(["OrderPage"]);
});

test("a dynamic destination suffix alone cannot identify a Page Object", () => {
  const { file, run, db } = workspace();
  file("routes.tsx", "const pages=[{path:'/orders',Component:Orders}]");
  file(
    "view.spec.ts",
    `class DynamicPage { open(prefix) { return this.page.goto(\`\${prefix}/orders\`) } }
test("view", async ({page})=>{ await new DynamicPage(page).open(tenantPath) })`,
  );
  run();
  expect(pageObjects(db, "/orders")).toEqual([]);
});
