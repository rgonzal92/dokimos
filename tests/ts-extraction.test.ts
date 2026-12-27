import { expect, test } from "vitest";
import { project } from "../src/codemap/ts/index.ts";

function view(source: string, others: Record<string, string> = {}) {
  return project("/virtual", new Map(Object.entries({ ...others, "view.tsx": source }))).extract("view.tsx");
}
test("nested routes resolve aliases through re-exports without picking a same-named component", () => {
  const items = view(
    `
    import {Page as Detail} from "./index.js";
    function Panel(){}
    const r = <Route path="/orders" element={<Panel/>}>
      <Route path=":orderId" element={<Detail/>}/>
    </Route>;
    const entries = [{path:"/all", Component:Detail, children:[{path:"next", element:<Panel/>}]}];
  `,
    {
      "index.ts": 'export {default as Page} from "./detail"',
      "detail.tsx": "export default function Order(){}",
      "other.tsx": "export function Order(){}",
    },
  );
  expect(items.filter((s) => s.kind === "route")).toMatchObject([
    { name: "/orders", refs: [["render", "Panel"]] },
    { name: "/orders/:orderId", refs: [["render", "detail.tsx#Order"]] },
    { name: "/all", refs: [["render", "detail.tsx#Order"]] },
    { name: "/all/next", refs: [["render", "Panel"]] },
  ]);
});
test("declarations link imported components, stores, handlers and API calls to their owner", () => {
  const items = view(
    `
    import {Status as Badge,save as saveOrder} from "./badge";
    const useOrderStore = () => ({});
    export function Orders(){
      const store=useOrderStore();
      if (store.order) fetch(\`/api/orders/\${encodeURIComponent(store.id)}?x=private\`, {method:"PATCH"});
      function submit(){saveOrder(store.order)}
      return <Badge onClick={submit}/>;
    }
  `,
    { "badge.ts": "export function Status(){};export function save(){}" },
  );
  const orders = items.find((item) => item.name === "Orders");
  expect(orders?.refs).toEqual(
    expect.arrayContaining([
      ["store", "useOrderStore"],
      ["event", "submit"],
      ["render", "badge.ts#Status"],
      ["api", "PATCH /api/orders/{id}"],
    ]),
  );
  expect(orders?.effects).toContainEqual(
    expect.objectContaining({
      action: "requests",
      value: "PATCH",
      subject: "/api/orders/{id}",
      when: "store.order",
    }),
  );
  expect(items.find((s) => s.name === "submit")?.refs).toContainEqual(["call", "badge.ts#save"]);
});

test("inline GraphQL records each operation, aliases and document variables at the use site", () => {
  const items = view(
    `
    import {Doc as save} from "./queries";
    function Edit(){
      useTrackers(\`query Orders { list: orders { id } }\`);
      useMutation(save);
      useSubscription(gql\`subscription Track { update }\`);
    }
  `,
    { "queries.ts": "export const Doc=gql`mutation Save($order:OrderInput!) { save(order:$order) }`" },
  );
  const edit = items.find((s) => s.name === "Edit");
  expect(edit?.refs).toEqual(
    expect.arrayContaining([
      ["operation", "Orders"],
      ["operation", "queries.ts#Save"],
      ["operation", "Track"],
    ]),
  );
  expect(items.find((s) => s.name === "Orders")).toMatchObject({
    kind: "operation",
    category: "query",
    line: 4,
    refs: [["resolver", "orders"]],
  });
  expect(items.find((s) => s.name === "Track")?.category).toBe("subscription");
});
test("standalone operations retain fragment links, input non-null bounds and enum values", () => {
  const map = project(
    "/virtual",
    new Map([
      [
        "orders.gql",
        `mutation Save($order:OrderInput!) { save(order:$order){...Fields} }
      fragment Fields on Order{id}
      input OrderInput { state: State!, memo: String }
      enum State { OPEN CLOSED }`,
      ],
      ["broken.graphql", "query Missing {"],
    ]),
  );
  expect(map.extract("orders.gql")).toMatchObject([
    {
      kind: "operation",
      category: "mutation",
      refs: [
        ["resolver", "save"],
        ["input", "OrderInput"],
        ["fragment", "Fields"],
      ],
    },
    { kind: "fragment", name: "Fields" },
    {
      kind: "input",
      name: "OrderInput",
      rules: [
        ["state", "required", "State"],
        ["memo", "optional", "String"],
      ],
    },
    { kind: "enum", rules: [["State", "enum", "OPEN|CLOSED"]] },
  ]);
  expect(map.extract("broken.graphql")).toMatchObject([{ reason: "GraphQL parse failure" }]);
});

test("role-gated routes keep settings, flags and editors distinct from injected writes", () => {
  const items = view(`function Admin(){
      const enabled=useFeatureFlag("threshold");
      const mode=localStorage.getItem("threshold");
      const tab=searchParams.get("tab");
      if(!hasPermission("manage")) return null;
      if(enabled) window.localStorage.setItem("threshold", mode);
      page.addInitScript(()=>sessionStorage.setItem("other", "yes"));
      return <button disabled={!enabled}>Save</button>
    }
    const view=<Route path="/admin" element={user.role === 'Admin' ? <Admin/> : <h1>Unavailable</h1>} />;`);
  const route = items.find((s) => s.kind === "route");
  expect(route?.refs).toContainEqual(["render", "Admin"]);
  expect(route?.effects).toContainEqual(
    expect.objectContaining({ action: "renders", subject: "Admin", when: '(user.role === "Admin")' }),
  );
  const admin = items.find((s) => s.name === "Admin");
  expect(admin?.effects.filter((e) => e.action === "writes")).toMatchObject([
    {
      subject: "threshold",
      storage: "localStorage",
      value: "mode",
      when: "!(!hasPermission(manage)) && enabled",
    },
  ]);
  expect(admin?.refs).toEqual(
    expect.arrayContaining([
      ["storage_key", "threshold"],
      ["flag", "threshold"],
      ["query_param", "tab"],
      ["guard", "button (Save) disabled if !enabled"],
    ]),
  );
});

test("a member guard with no effect is a Note without disclosing private fields", () => {
  const items = view(`function Guard({row}){if(row.glows){}if(row.password){}if(row.live)fetch("/live")}`);
  expect(items.filter((i) => i.kind === "guard_site")).toMatchObject([
    { name: "row.glows", issues: ["Note: guard with no effect found"] },
  ]);
  expect(items.find((i) => i.name === "Guard")?.effects.find((e) => e.action === "requests")?.guards).toEqual(
    ["row.live"],
  );
});

test("long conditions report both truncation limits and retain the hidden change", () => {
  function guarded(count: number) {
    const flags = Array.from({ length: count }, (_, i) => `flags.enabled${i}`).join(" && ");
    const screen = view(`function Hill({flags}) { if (${flags}) return <Snow/>; return null; }`).find(
      (item) => item.name === "Hill",
    );
    expect(screen?.issues).toEqual(
      expect.arrayContaining(["limit: condition exceeds 240", "limit: expression truncated at 160"]),
    );
    const effect = screen?.effects.find((item) => item.subject === "Snow");
    expect(effect?.when.length).toBeLessThanOrEqual(240);
    expect(effect?.hidden).toBeTruthy();
    return effect?.hidden;
  }
  expect(guarded(25)).not.toEqual(guarded(26));
});
