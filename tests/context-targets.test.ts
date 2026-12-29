import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { beforeAll, expect, test } from "vitest";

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
  page("ui/Index.tsx", "RootView", "/root");
  page("ui/src/orders/Index.tsx", "OrderView", "/orders");
  page("ui/src/billing/Index.tsx", "BillingView", "/billing");
  page("other/src/orders/Index.tsx", "HistoryView", "/history");
  for (const repo of ["ui", "other"])
    execFileSync("git", ["add", "src/orders/Index.tsx"], { cwd: join(cwd, repo) });
  cli("map", "sync");
  return () => rmSync(cwd, { recursive: true, force: true });
});
function inventory(...args: string[]) {
  const output = cli("context", ...args, "--inventory", "--no-sync");
  const data = JSON.parse(output.split("\n")[1] ?? "") as { pages: { route: string }[]; gaps: string[] };
  return { routes: data.pages.map((p) => p.route), gaps: data.gaps };
}
function ticket(fields: object) {
  writeFileSync(join(cwd, "issue.txt"), JSON.stringify(fields));
  return inventory("QA-1", "--paste", "@issue.txt");
}
test.each([
  ["direct file", ["ui:src/orders/Index.tsx"], ["/orders"]],
  ["multi-repository diff", ["--diff"], ["/orders", "/history"]],
] as const)("%s keeps each exact path", (_, input, expected) => {
  expect(inventory(...input, ...(input[0] === "--diff" ? [base] : [])).routes).toEqual(expected);
});
test.each([
  ["nested file", { summary: "src/billing/Index.tsx" }, ["/billing"]],
  ["repository prefix", { summary: "ui:src/orders/Index.tsx" }, ["/orders"]],
  ["bare filename", { summary: "Index.tsx" }, ["/root"]],
  [
    "closing tags and linked routes",
    { summary: "</billing> /orders [history](/history)" },
    ["/orders", "/history"],
  ],
  ["prose", { summary: "Check OrderView today" }, ["/orders"]],
  [
    "duplicates",
    { summary: "Open /orders /orders", description: "/billing /orders" },
    ["/orders", "/billing"],
  ],
  ["comment only", { summary: "Open settings", comments: ["Check /orders"] }, ["/orders"]],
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
  expect(found.gaps.join()).toContain("6 additional targets unchecked");
  expect(found.gaps.join()).toContain("summary OtherName18, summary [withheld], summary OtherName20");
  expect(found.gaps.join()).toContain("3 more");
  expect(found.gaps.join()).not.toMatch(/AccessToken|OtherName21/);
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
    "../Index.tsx",
    "src/../Index.tsx",
    "C:\\Index.tsx",
  ].join(" ");
  const found = ticket({ summary });
  expect(found.routes).toEqual([]);
  expect(found.gaps.join()).toContain("no specific source target");
});
