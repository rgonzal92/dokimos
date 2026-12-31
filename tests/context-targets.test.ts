import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { beforeAll, expect, test } from "vitest";
import { changedFiles } from "../src/codemap/changes.ts";
import { savedPlan } from "../src/store/plans.ts";

let cwd: string, base: string;
function cli(...args: string[]) {
  return execFileSync(process.execPath, [resolve("src/surface/cli.ts"), ...args], {
    cwd,
    encoding: "utf8",
    env: { HOME: cwd, PATH: process.env.PATH },
  });
}
function page(file: string, name: string, route: string) {
  const path = join(cwd, file);
  mkdirSync(dirname(path), { recursive: true });
  writeFileSync(
    path,
    `export function ${name}(){return <input maxLength={5}/>}
export const routes = [{path:"${route}",component:${name}}]`,
  );
}
beforeAll(() => {
  cwd = mkdtempSync(join(tmpdir(), "targets-"));
  mkdirSync(join(cwd, ".dokimos"), { mode: 0o700 });
  writeFileSync(
    join(cwd, ".dokimos/config.toml"),
    `[app]
base_url="https://app.example.test"
[[repos]]
id="ui"
role="frontend"
root="ui"
[[repos]]
id="other"
role="frontend"
root="other"
`,
  );

  for (const repo of ["ui", "other"]) {
    const dir = join(cwd, repo);
    mkdirSync(dir);
    const git = (...args: string[]) => execFileSync("git", args, { cwd: dir, encoding: "utf8", input: "" });
    git("clone", "-q", "--no-checkout", "--shared", process.cwd(), ".");

    base = git("mktree").trim();
  }
  page("ui/module/Plans.tsx", "PlanView", "/module/plans/:tabId");
  page("ui/Index.tsx", "RootView", "/root");
  page("ui/src/orders/Index.tsx", "OrderView", "/orders");
  page("ui/src/billing/Index.tsx", "BillingView", "/billing");
  page("other/src/orders/Index.tsx", "HistoryView", "/history");
  for (const repo of ["ui", "other"])
    execFileSync("git", ["add", "src/orders/Index.tsx"], { cwd: join(cwd, repo) });
  writeFileSync(
    join(cwd, "ui/shared.tsx"),
    `function Banner(){return <input name="shared" required/>}
     function Pay(){return <><Banner/><input name="seats" required/></>}
     function Info(){return <><Banner/><input name="visitors" required/></>}
     const pay=<Route path="/pay" element={<Pay/>}/>
     const info=<Route path="/info" element={<Info/>}/>`,
  );
  cli("map", "sync");
  return () => rmSync(cwd, { recursive: true, force: true });
});
function inventory(...args: string[]) {
  const output = cli("context", ...args, "--inventory", "--no-sync");
  const data = JSON.parse(output.split("\n")[1] ?? "") as {
    pages: { route: string; obligations: { text: string; also: string[] }[] }[];
    gaps: string[];
    shared_leads?: string[];
  };
  return { routes: data.pages.map((p) => p.route), ...data };
}
function ticket(fields: object) {
  writeFileSync(join(cwd, "issue.txt"), JSON.stringify(fields));
  return inventory("QA-1", "--paste", "@issue.txt");
}
test("diff discovery includes source in unsupported languages", () => {
  const root = join(cwd, "ui");
  writeFileSync(join(root, "server.py"), "print('Ready')\n");
  execFileSync("git", ["add", "server.py"], { cwd: root });
  expect(changedFiles(root, base)).toContain("server.py");
});

test.each([
  ["direct file", ["ui:src/orders/Index.tsx"], ["/orders"]],
  ["multi-repository diff", ["--diff"], ["/orders", "/history"]],
] as const)("%s keeps each exact path", (_, input, expected) => {
  expect(inventory(...input, ...(input[0] === "--diff" ? [base] : [])).routes).toEqual(expected);
});
test.each([
  ["nested file", { summary: "src/billing/Index.tsx" }, ["/billing"]],
  ["repository prefix", { summary: "ui:src/orders/Index.tsx" }, ["/orders"]],
  [
    "adjacent routes",
    { summary: "Check /orders,/billing and /history" },
    ["/orders", "/billing", "/history"],
  ],
  ["root file line", { summary: "Change Index.tsx:12 and /history" }, ["/root", "/history"]],
  [
    "nested line and column",
    { summary: "src/billing/Index.tsx:8:2,ui:src/orders/Index.tsx:1" },
    ["/billing", "/orders"],
  ],
  ["bare filename", { summary: "Index.tsx" }, ["/root"]],
  [
    "closing tags and linked routes",
    { summary: "</billing> /orders [history](/history)" },
    ["/orders", "/history"],
  ],
  ["prose", { summary: "Check OrderView today" }, []],
  [
    "duplicates",
    { summary: "Open /orders /orders", description: "/billing /orders" },
    ["/orders", "/billing"],
  ],
  ["comment only", { summary: "Open settings", comments: ["Check /orders"] }, ["/orders"]],
  ["route query", { summary: "/orders?redirect=/one,/billing" }, ["/orders"]],
  ["URL", { summary: "https://app.example.test/orders?file=Index.tsx#RootView" }, ["/orders"]],
  ["misleading text", { summary: "Just a plain order view" }, []],
  [
    "unsafe URLs",
    { summary: "https://else.example.test/RootView#Index.tsx https://app.example.test/../RootView" },
    [],
  ],
] as const)("%s selects only the intended Pages", (_, fields, expected) => {
  expect(ticket(fields).routes).toEqual(expected);
});
test("a partial response keeps missing work visible", () => {
  const found = ticket({ summary: "Open /orders", comment: { comments: [], total: 2 } });
  expect(found.routes).toEqual(["/orders"]);
  expect(found.gaps.join()).toContain("incomplete");
});
test("noise cannot crowd out a route from a later comment", () => {
  const noise = Array.from({ length: 24 }, (_, i) => (i === 19 ? "AccessToken" : `OtherName${i}`)).join(" ");
  const found = ticket({ summary: `/billing ${noise}`, comments: ["/orders /billing /orders"] });
  expect(found.routes).toEqual(["/billing", "/orders"]);
  expect(found.gaps.join()).not.toMatch(/additional targets unchecked|OtherName|AccessToken/);
  expect(inventory("OrderView").routes).toContain("/orders");
}, 10000);
test("rejects ambiguous paths without rescuing any basename or query hint", () => {
  const summary = [
    "https://app.example.test/orders/..",
    "https://app.example.test/orders/.",
    "https://app.example.test/orders//",
    "https://app.example.test/%6frders",
    "https://app.example.test/%2e%2e/orders",
    "https://app.example.test/%2Forders",
    "https://app.example.test:9988/orders",
    "https://app.example.test@else.example.test/orders",
    "https://UserView:pass@app.example.test/orders",
    "http://app.example.test/orders",
    "//app.example.test/orders",
    "/orders//",
    "https://else.example.test/other,/orders",

    "../Index.tsx:4",
    "../Index.tsx",
    "src/../Index.tsx",
    "C:\\Index.tsx",
  ].join(" ");
  const found = ticket({ summary });
  expect(found.routes).toEqual([]);
  expect(found.gaps.join()).toContain("no specific source target");
});
test("shared-only consumers stay visible outside the ticket inventory", () => {
  const direct = inventory("/pay");
  expect(direct.routes).toEqual(["/pay", "/info"]);
  expect(direct).not.toHaveProperty("shared_leads");
  const found = ticket({ summary: "Check /pay" });
  expect(found.routes).toEqual(["/pay"]);
  expect(found.shared_leads).toEqual(["/info"]);
  expect(found.pages[0]?.obligations.map((row) => row.text).sort()).toEqual([
    "seats required",
    "shared required",
  ]);
  expect(found.pages[0]?.obligations.flatMap((row) => row.also)).toEqual([]);
});
test("shared consumers and missing mapper targets remain advisory", () => {
  writeFileSync(join(cwd, "issue.txt"), "Check /pay /missing");
  const args = ["--paste", "@issue.txt", "--no-sync"];
  cli("plans", "seed", "QA-1", "--name", "sales", ...args);
  const plan = savedPlan(join(cwd, ".dokimos/ledger.db"), "sales");
  expect(plan?.pages.map((p) => p.route)).toEqual(["/pay"]);
  expect(plan?.gaps).toContainEqual({ text: expect.stringMatching(/shared.*\/info/i), advisory: "lead" });
  expect(plan?.gaps).toContainEqual({
    text: expect.stringContaining("No matching Page"),
    advisory: "mapping",
  });
  expect(cli("plans", "check", "sales", ...args)).toMatch(/shared.*\/info/i);
});
test.each(["/pay /info", "/info /pay"])("direct matches supersede shared leads in %s", (summary) => {
  const found = ticket({ summary });
  expect(found.routes).toEqual(summary.split(" "));
  expect(found).not.toHaveProperty("shared_leads");
  const rows = found.pages.flatMap((page) => page.obligations);
  expect(rows.map((row) => row.text).sort()).toEqual([
    "seats required",
    "shared required",
    "visitors required",
  ]);
  expect(rows.find((row) => row.text === "shared required")?.also).toEqual(found.routes.slice(1));
});

test("a shell address points to a separate module lookup without inventing a match", () => {
  const shell = inventory("/portal/plans/day");
  expect(shell.routes).toEqual([]);
  expect(shell.gaps.join()).toMatch(/No matching Page.*module route separately/);
  expect(inventory("/module/plans/:tabId").routes).toEqual(["/module/plans/:id"]);
});

test("explicit pages and request clues take precedence over ticket noise", () => {
  writeFileSync(
    join(cwd, "issue.txt"),
    JSON.stringify({
      summary: "/history",
      comments: [Array.from({ length: 22 }, (_, i) => `/other${i}`).join(" ")],
    }),
  );
  const result = inventory(
    "QA-1",
    "--paste",
    "@issue.txt",
    "--request",
    "Check /billing",
    "--page",
    "/orders",
  );
  expect(result.routes.slice(0, 3)).toEqual(["/orders", "/billing", "/history"]);
  expect(result.gaps.join()).toContain("additional targets unchecked");
}, 20000);
