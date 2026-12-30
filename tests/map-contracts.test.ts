import { cpSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { expect, onTestFinished, test } from "vitest";
import { syncMap } from "../src/codemap/sync.ts";
import { connectMap } from "../src/store/db.ts";
import { lookupMap } from "../src/surface/map-lookup.ts";

type Files = Record<string, string>;
function workspace(repos: Record<string, Files>, fixture = "") {
  const base = mkdtempSync(join(tmpdir(), "contracts-"));
  const path = join(base, "map.db");
  const put = (repo: string, files: Files) => {
    for (const [name, text] of Object.entries(files)) {
      mkdirSync(dirname(join(base, repo, name)), { recursive: true });
      writeFileSync(join(base, repo, name), text);
    }
  };
  for (const [repo, files] of Object.entries(repos)) put(repo, files);
  if (fixture) cpSync(fixture, join(base, "api"), { recursive: true });
  const ids = [...new Set([...Object.keys(repos), ...(fixture ? ["api"] : [])])];
  const run = () =>
    syncMap(
      path,
      ids.map((id) => ({ id, root: join(base, id), role: id.startsWith("web") ? "frontend" : "backend" })),
    );
  run();
  const db = connectMap(path);
  onTestFinished(() => {
    db.close();
    rmSync(base, { recursive: true, force: true });
  });
  const links = (from: string, kind = "%") =>
    db
      .prepare<[string, string], string>(
        `SELECT b.name FROM code_edges e JOIN code_nodes a ON a.node_id=e.src JOIN code_nodes b ON b.node_id=e.dst
        WHERE a.name=? AND e.kind LIKE ? ORDER BY 1`,
      )
      .pluck()
      .all(from, kind);
  const rules = (name: string) =>
    db
      .prepare<[string], string>("SELECT attrs FROM code_nodes WHERE name=?")
      .pluck()
      .all(name)
      .flatMap((attrs) =>
        ((JSON.parse(attrs || "{}").rules ?? []) as [string, string, string][]).map((r) => r.join(" ")),
      )
      .sort();
  const gaps = (name: string) =>
    db
      .prepare<[string], string>(
        "SELECT reason||' '||target_symbol FROM unresolved_refs JOIN code_nodes ON node_id=src_node_id WHERE name=? ORDER BY 1",
      )
      .pluck()
      .all(name);
  const ask = (mode: "trace" | "find", target: string) =>
    lookupMap(path, join(base, "ledger.db"), { mode, target, timeout: 5 });
  return { db, links, rules, gaps, run, put, ask };
}
const solution = "tests/fixtures/csharp";

test("a component reaches the validator behind a REST call and a GraphQL mutation in another project", () => {
  const { links, rules, gaps, ask } = workspace(
    {
      web: {
        "routes.tsx": `import {Order} from './Order'; export const pages=[{path:'/orders/:id',Component:Order}]`,
        "api.ts": "export const API={orders:'/api/orders'}",
        "Order.tsx": `import {API} from './api'; import {gql,useMutation} from '@apollo/client';
const CANCEL=gql\`mutation Stop($input:CancelOrderInput!){ cancelOrder(input:$input) }\`;
export function useSave(id){return fetch(\`\${API.orders}/\${id}\`,{method:'PUT'})}
export function Order({id}){const [stop]=useMutation(CANCEL);useSave(id);return <button data-testid="save">Save</button>}`,
      },
    },
    solution,
  );
  expect(links("useSave", "request")).toEqual(["rest:PUT /api/orders/{param}"]);
  expect(links("rest:PUT /api/orders/{param}", "handles")).toEqual(["/api/Orders/{id:guid}"]);
  expect(links("/api/Orders/{id:guid}")).toEqual([
    "OrderService.SaveAsync",
    "UpdateOrder",
    "UpdateOrderValidator",
  ]);
  expect(links("OrderService.SaveAsync", "call")).toEqual([
    "OrderService.CheckTotal",
    "Repository.SaveAsync",
  ]);
  expect(rules("OrderService.CheckTotal")).toEqual(["Total max 5000"]);
  expect(links("Stop", "request")).toEqual(["gql:Mutation.cancelOrder"]);
  expect(links("gql:Mutation.cancelOrder", "handles")).toEqual(["CancelOrder"]);
  expect(links("CancelOrder")).toEqual(["CancelOrder", "CancelOrderHandler", "CancelOrderValidator"]);
  expect(rules("CancelOrderValidator")).toEqual(["Reason min 5"]);
  expect(gaps("rest:PUT /api/orders/{param}")).toEqual([]);
  const trace = ask("trace", "/orders/7");
  expect(trace).toContain("Reference max 20");
  expect(trace).toContain("Reason min 5");
});

test("routes and policies come from a shared base controller, and [AllowAnonymous] still wins", () => {
  const { db, links, rules } = workspace({}, solution);
  expect(db.prepare("SELECT name FROM code_nodes WHERE kind='contract' ORDER BY 1").pluck().all()).toEqual([
    "gql:Mutation.cancelOrder",
    "gql:Mutation.pay",
    "gql:Query.order",
    "gql:Query.recentOrders",
    "rest:GET /api/orders",
    "rest:GET /api/orders/active",
    "rest:GET /api/orders/{param}",
    "rest:GET /health",
    "rest:GET /health/{param}",
    "rest:POST /api/billing/invoices/export",
    "rest:POST /api/billing/invoices/send",
    "rest:POST /api/orders/cancel",
    "rest:PUT /api/orders/{param}",
  ]);
  const access = (name: string) => rules(name).filter((rule) => rule.startsWith("access"));
  expect(access("/api/Orders")).toEqual([]);
  expect(access("/api/Orders/active")).toEqual(['access authorize Policy = "StaffOnly"']);
  expect(access("/api/Orders/{id:guid}")).toEqual([
    'access authorize Policy = "StaffOnly"',
    'access authorize Roles = "Manager"',
  ]);
  expect(access("/api/billing/Invoices/Send")).toEqual(["access authorize required"]);
  expect(rules("CancelOrder")).toContain('access authorize Policy = "Refunds"');
  expect(links("rest:GET /health", "handles")).toEqual(["/health/{name?}"]);
});

test("an interface resolves to its one real class, using namespaces, registration and base classes", () => {
  const { db, links, gaps } = workspace({}, solution);
  expect(links("/api/Orders/active", "call")).toEqual(["OrderServiceBase.ListAsync"]);
  expect(links("/api/billing/Invoices/Send", "call")).toEqual(["EmailInvoiceService.SendAsync"]);
  expect(gaps("/api/billing/Invoices/Export")).toEqual([
    "ambiguous service implementation IExporter.RunAsync",
  ]);
  expect(links("GetOrder", "call")).toEqual(["OrderService.FindAsync"]);
  expect(
    db.prepare("SELECT name FROM code_nodes WHERE name GLOB 'Fake*' OR name GLOB 'Ledger*'").pluck().all(),
  ).toEqual([]);
});

const update = `[Route("api/orders")] public class OrdersController { [HttpPut("{id}")] public void Save(int id){} }`;
const caller = (name: string) =>
  `export function ${name}(id){return fetch(\`/api/orders/\${id}\`,{method:'PUT'})}`;
test("any number of callers in several front ends share one API Contract and its handler", () => {
  const hooks = Object.fromEntries(
    Array.from({ length: 12 }, (_, i) => [`use${i}.ts`, caller(`useSave${i}`)]),
  );
  const { db, links, gaps } = workspace({
    web: hooks,
    web2: { "admin.ts": caller("useAdmin") },
    api: { "Orders.cs": update },
    api2: { "Other.cs": "class Other {}" },
  });
  const contract = "rest:PUT /api/orders/{param}";
  expect(
    db
      .prepare(
        "SELECT count(*) FROM code_edges JOIN code_nodes ON node_id=dst WHERE name=? AND code_edges.kind='request'",
      )
      .pluck()
      .get(contract),
  ).toBe(13);
  expect(links(contract, "handles")).toEqual(["/api/orders/{id}"]);
  expect(gaps(contract)).toEqual([]);
});

test("competing handlers and missing ones are recorded on the API Contract, but a repository prefers its own", () => {
  const { db, links, gaps, run, put } = workspace({
    web: { "save.ts": `${caller("useSave")}\nexport const load=()=>fetch('/api/none')` },
    api: { "Orders.cs": update },
    api2: { "Copy.cs": update.replace("OrdersController", "CopyController"), "own.ts": caller("useOwn") },
  });
  expect(links("rest:PUT /api/orders/{param}", "handles")).toHaveLength(2);
  expect(gaps("rest:PUT /api/orders/{param}")).toEqual([
    "ambiguous API handler Copy.cs#/api/orders/{id}",
    "ambiguous API handler Orders.cs#/api/orders/{id}",
  ]);
  expect(gaps("rest:GET /api/none")).toEqual(["API Contract has no mapped handler rest:GET /api/none"]);
  const reached = (name: string) =>
    db
      .prepare(`SELECT f.rel_path FROM code_nodes a JOIN code_edges x ON x.src=a.node_id JOIN code_edges y ON y.src=x.dst
      JOIN code_nodes b ON b.node_id=y.dst JOIN indexed_files f ON f.file_id=b.file_id WHERE a.name=? AND y.kind='handles'`)
      .pluck()
      .all(name);
  expect(reached("useOwn")).toEqual(["Copy.cs"]);
  expect(reached("useSave")).toEqual([]);
  put("api2", { "Copy.cs": "class Copy {}" });
  run();
  expect(reached("useSave")).toEqual(["Orders.cs"]);
});

test("a fixed path wins over a parameter, and an unknown base address is ignored", () => {
  const { links } = workspace({
    web: {
      "a.ts": "export const active=()=>fetch('/api/orders/active')",
      "b.ts": "export const one=()=>fetch('/api/orders/42')",
      "c.ts": `export const any=(id)=>fetch(\`\${import.meta.env.VITE_API}/api/orders/\${id.value()}\`)`,
      "d.ts": `export const full=(id)=>fetch(\`https://api.example.test/api/orders/\${id}?x=1\`)`,
    },
    api: {
      "Orders.cs": `[Route("api/orders")] class OrdersController {
        [HttpGet("{id:int}")] public void One(int id){} [HttpGet("active")] public void Active(){} }`,
    },
  });
  expect(links("active", "request")).toEqual(["rest:GET /api/orders/active"]);
  for (const name of ["one", "any", "full"])
    expect(links(name, "request")).toEqual(["rest:GET /api/orders/{param}"]);
});

test("schema files name GraphQL fields, copies agree, and a conflicting copy withholds its rules", () => {
  const schema = "type Query { order(id: ID!): Order @deprecated  orders: [Order!]! } type Order { id: ID }";
  const { db, links, rules, gaps, run, put } = workspace({
    web: {
      "schema.graphql": schema,
      "send.ts": "export const send=(body)=>fetch('/graphql',{method:'POST',body})",
      "load.graphql":
        "query Load { ...Root ... on Query { orders { id } } } fragment Root on Query { order(id:1){id} }",
    },
    api: {
      "schema.graphql": schema,
      "Schema.cs": `public class ShopQuery : ObjectGraphType { public ShopQuery(IShop shop) {
        Field<ListGraphType<OrderType>>("orders").ResolveAsync(async c => await shop.LoadAsync()); } }
        public interface IShop {} public class Shop : IShop { public Task LoadAsync() => null;
        public Task LoadAsync(int limit) { if (limit > 9) throw new ArgumentException(); } }`,
    },
  });
  const contracts = () =>
    db
      .prepare(`SELECT name,repo_id FROM code_nodes JOIN indexed_files USING(file_id)
      WHERE kind='contract' ORDER BY 1`)
      .all();
  expect(contracts()).toEqual([
    { name: "gql:Query.order", repo_id: "web" },
    { name: "gql:Query.orders", repo_id: "api" },
  ]);
  expect(links("Load", "request")).toEqual(["gql:Query.orders"]);
  expect([links("send"), gaps("send")]).toEqual([[], []]);
  expect(links("Root", "request")).toEqual(["gql:Query.order"]);
  expect(links("gql:Query.orders", "handles")).toEqual(["orders"]);
  expect(links("orders", "call")).toEqual(["Shop.LoadAsync"]);
  expect(rules("Shop.LoadAsync")).toEqual(["limit max 9"]);
  expect(rules("gql:Query.order")).toEqual(["id required ID"]);
  put("api", { "schema.graphql": schema.replace("ID!", "ID") });
  run();
  expect(rules("gql:Query.order")).toEqual([]);
  expect(gaps("gql:Query.order")).toContain("conflicting API schemas api:schema.graphql");
});

test("commands that share a short name link to their own handler", () => {
  const slice = (name: string) => `namespace App.${name}; public class ${name}Order {
    public record Command(string Name) : IRequest;
    public class Handler : IRequestHandler<Command> { public Task Handle(Command c) { if (c.Name == null) throw new E(); } } }
    [Route("${name}")] public class ${name}Controller { [HttpPost] public Task Run() => m.Send(new ${name}Order.Command("x")); }`;
  const { db } = workspace({ api: { "Create.cs": slice("Create"), "Close.cs": slice("Close") } });
  expect(
    db
      .prepare(`SELECT a.name,f.rel_path FROM code_edges e JOIN code_nodes a ON a.node_id=src JOIN code_nodes b ON b.node_id=dst
      JOIN indexed_files f ON f.file_id=b.file_id WHERE e.kind='handler' ORDER BY 1`)
      .all(),
  ).toEqual([
    { name: "/Close", rel_path: "Close.cs" },
    { name: "/Create", rel_path: "Create.cs" },
  ]);
});
