import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { expect, onTestFinished, test } from "vitest";
import { syncMap } from "../src/codemap/sync.ts";
import { connectMap } from "../src/store/db.ts";
import { lookupMap } from "../src/surface/map-lookup.ts";

const app = {
  "routes.tsx": `import {Orders} from './Orders';import {Users} from './Users';
    export const pages=[{path:'/orders/:id',Component:Orders},{path:'/users',Component:Users}]`,
  "Orders.tsx": `import {Dialog} from './Dialog';
    export function useSave(id){return fetch(\`/api/orders/\${id}\`,{method:'PUT'})}
    export function Orders(){return <><Dialog/><button data-testid="save">Save</button><button data-testid="remove">Remove</button></>}`,
  "Users.tsx": `import {gql,useQuery} from '@apollo/client';const LOAD=gql\`query LoadUsers { users { id } }\`;
    export function Users(){useQuery(LOAD);return <button data-testid="remove">Remove</button>}`,
  "Dialog.tsx": `export function Dialog(){return <button id="confirm">Confirm</button>}`,
};
function workspace(files: Record<string, string>) {
  const base = mkdtempSync(join(tmpdir(), "specs-"));
  const root = join(base, "app");
  for (const [name, text] of Object.entries({ ...app, ...files })) {
    mkdirSync(dirname(join(root, name)), { recursive: true });
    writeFileSync(join(root, name), text);
  }
  const path = join(base, "map.db");
  syncMap(path, [{ id: "web", root, role: "frontend" }]);
  const db = connectMap(path);
  onTestFinished(() => {
    db.close();
    rmSync(base, { recursive: true, force: true });
  });
  const links = (title: string) =>
    db
      .prepare<[string], string>(
        `SELECT e.kind||' '||b.name FROM code_edges e JOIN code_nodes a ON a.node_id=e.src JOIN code_nodes b ON b.node_id=e.dst
        WHERE a.kind='test' AND a.name=? ORDER BY 1`,
      )
      .pluck()
      .all(title);
  const gaps = () =>
    db
      .prepare<[], string>(
        `SELECT name||': '||reason||' '||target_symbol FROM unresolved_refs JOIN code_nodes ON node_id=src_node_id
        WHERE kind='test' ORDER BY 1`,
      )
      .pluck()
      .all();
  const ask = (mode: "find" | "context", target: string, details = false) =>
    lookupMap(path, join(base, "ledger.db"), { mode, target, details });
  return { db, links, gaps, ask };
}

test("a visit is found through nested beforeEach blocks, helpers, Page Objects, constants and fixtures", () => {
  const { links } = workspace({
    "e2e/urls.ts":
      "export const URLS={orders:'/orders',users:'/users'} as const; export const HOME='/users';",
    "e2e/pom.ts": `import {URLS} from './urls';
      export class OrderPage { readonly save; confirm=this.page.locator('#confirm');
        constructor(private page){ this.save=page.getByTestId('save'); }
        async open(id){ await this.page.goto(\`\${URLS.orders}/\${id}\`) }
        async submit(){ await this.save.click(); await this.confirm.click() } }`,
    "e2e/base.ts": `import {test as base} from '@playwright/test';import {OrderPage} from './pom';
      export const test=base.extend<{orders:OrderPage}>({
        orders: async({page},use)=>{const orders=new OrderPage(page);await orders.open(7);await use(orders)} })`,
    "e2e/a.spec.ts": `import {test} from '@playwright/test';import {HOME} from './urls';import {OrderPage} from './pom';
      const go=(page,path)=>page.goto(path);
      test.describe('outer',()=>{
        test.beforeEach(async({page})=>{await page.goto(HOME)});
        test.describe('inner',()=>{ test('nested',async({page})=>{await page.getByTestId('remove').click()}) })
      });
      test('helper',async({page})=>{await go(page,\`/orders/\${makeId()}\`)});
      test('object',async({page})=>{const view=new OrderPage(page);await view.open(makeId());await view.submit()});`,
    "e2e/b.spec.ts": `import {test} from './base';
      test('fixture',async({orders})=>{await orders.submit()});`,
  });
  expect(links("nested")).toEqual(["interacts_with Users", "visits /users"]);
  expect(links("helper")).toEqual(["visits /orders/:id"]);
  const object = ["interacts_with Dialog", "interacts_with Orders", "visits /orders/:id"];
  expect(links("object")).toEqual(object);
  expect(links("fixture")).toEqual(object);
});

test("with no known page, only a selector that is unique in the whole codebase links to a component", () => {
  const { links, gaps, ask } = workspace({
    "a.spec.ts": `test('unique',async({page})=>{await open(page);await page.getByTestId('save').click();await page.getByRole('button').click()});
      test('named',async({page})=>{await open(page);await page.getByRole('button',{name:'Confirm'}).click()});
      test('repeated',async({page})=>{await open(page);await page.getByTestId('remove').click()});
      test('missing',async({page})=>{await open(page);await page.getByTestId('gone').click()});
      test('elsewhere',async({page})=>{await page.goto('/users');await page.getByTestId('save').click()});`,
  });
  expect(links("unique")).toEqual(["interacts_with Orders"]);
  expect(links("named")).toEqual(["interacts_with Dialog"]);
  expect(links("repeated")).toEqual([]);
  expect(links("elsewhere")).toEqual(["visits /users"]);
  expect(gaps()).toEqual([
    "elsewhere: test selector matches no component save",
    "missing: test selector matches no component gone",
    "repeated: ambiguous test selector remove",
  ]);
  const page = JSON.parse(ask("context", "/orders/:id", true).split("\n")[1] ?? "").pages[0];
  const link = "component only, page unknown";
  expect(page.tests).toMatchObject([
    { title: "unique", link },
    { title: "named", link },
  ]);
  expect(ask("find", "unique")).toContain("a.spec.ts");
  expect(ask("find", "save remove")).not.toContain("a.spec.ts");
});

test("waits and mocks link to a known API Contract, whatever form the address takes", () => {
  const { links } = workspace({
    "a.spec.ts": `test('glob',async({page})=>{await page.route('**/api/orders/*',r=>r.abort())});
      test('regex',async({page})=>{await page.waitForResponse(/\\/api\\/orders\\/\\d+$/)});
      test('predicate',async({page})=>{await page.waitForRequest(r=>r.url().includes('/api/orders/7')&&r.method()==='PUT')});
      test('direct',async({request})=>{await request.put(\`/api/orders/\${id()}\`)});
      test('other verb',async({request})=>{await request.delete('/api/orders/7')});
      test('operation',async({page})=>{await page.route('**/graphql',async route=>{
        const {operationName}=route.request().postDataJSON(); if(operationName==='LoadUsers') await route.abort()})});
      test('unknown',async({page})=>{await page.route('**/api/none',r=>r.abort())});`,
  });
  for (const title of ["glob", "regex", "predicate", "direct"])
    expect(links(title)).toEqual(["asserts_api rest:PUT /api/orders/{param}"]);
  expect(links("operation")).toEqual(["asserts_api gql:Query.users"]);
  for (const title of ["other verb", "unknown"]) expect(links(title)).toEqual([]);
});

test("titles are masked before they are saved, and repeated titles stay separate", () => {
  const secret = `Bearer ${"example".repeat(4)}`;
  const { db } = workspace({
    "a.spec.ts": `test('Authorization: ${secret}',async({page})=>{await page.goto('/users')});
      test('same',async({page})=>{await page.goto('/users')});
      test('same',async({page})=>{await page.goto('/orders/1')});`,
  });
  const names = db
    .prepare<[], string>("SELECT name FROM code_nodes WHERE kind='test' ORDER BY line")
    .pluck()
    .all();
  expect(names[0]).not.toContain("example");
  expect(names.slice(1)).toEqual(["same", "same (line 3)"]);
  expect(JSON.stringify(db.prepare("SELECT * FROM code_nodes").all())).not.toContain(secret);
});
