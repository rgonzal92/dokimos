import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { expect, onTestFinished, test } from "vitest";
import type { Plan } from "../src/core/plan/index.ts";
import { connectLedger, connectMap } from "../src/store/db.ts";
import { readPlan } from "../src/store/plans.ts";
import { discoveryCommand } from "./discovery-command.ts";

type ReaderData = { generation: string; [key: string]: unknown };

function scenario() {
  const cwd = mkdtempSync(join(tmpdir(), "plan-variants-"));
  onTestFinished(() => rmSync(cwd, { recursive: true, force: true }));
  mkdirSync(join(cwd, ".dokimos"), { mode: 0o700 });
  const file = (name: string, content: string) => writeFileSync(join(cwd, name), content, { mode: 0o600 });
  file(
    ".dokimos/config.toml",
    '[app]\nbase_url="https://app.test"\n[[repos]]\nid="ui"\nrole="frontend"\nroot="."\n[jira]\nproject_key="QA"\ntrusted_criteria_site="https://jira.example.test"\ntrusted_criteria=["section"]\n',
  );
  file("ticket", "/one /two");
  const issue = {
    key: "QA-1",
    self: "https://jira.example.test/rest/api/3/issue/QA-1",
    fields: { summary: "Check /one /two", description: "Allow at most 5 seats" },
  };
  const args = ["QA-1", "--paste", "@ticket", "--no-sync"];
  function run(replies: ReaderData[] | undefined, ...args: string[]) {
    const result = discoveryCommand(cwd, args, {
      issue,
      replies: replies?.map((data) => ({
        outcome: "ok",
        text: "",
        generation: data.generation,
        data,
      })),
    });
    if (result.status) throw Error(result.stderr);
    return result.stdout;
  }
  const inventory = (...replies: ReaderData[]) =>
    JSON.parse(run(replies, "context", ...args, "--inventory").split("\n")[1] ?? "") as {
      pages: Plan["pages"];
    };
  return { inventory, run, file, args, cwd };
}

const fact = (value: string, id = "base") => ({
  id,
  kind: "rule",
  text: `seats max ${value}`,
  digest: value,
  seeds: [{ case: "max", value, measure: "value", status: "UNCONFIRMED" }],
});
const reply = (...obligations: unknown[]) => ({
  bases: { "04a9531bb0070554": "base" },
  generation: "a".repeat(64),
  pages: [{ route: "/one", obligations }],
});

test("a reused target-local ID cannot erase a different numeric rule", () => {
  const { inventory } = scenario();
  for (const rows of [
    [reply(fact("5")), reply(fact("9"))],
    [reply(fact("9")), reply(fact("5"))],
  ]) {
    const rules = inventory(...rows).pages[0]?.obligations;
    expect(rules?.map((x) => x.digest).sort()).toEqual(["5", "9"]);
    expect(rules?.find((x) => x.digest === "5")?.id).toBe("base");
  }
});

test("overlapping target subsets keep the first page, every direct and additional route and general facts", () => {
  const { inventory } = scenario();
  const second = "04a9531bb0070554";
  const a = reply(fact("5"), { ...fact("7", second), also: ["/extra", "/one"] });
  const b = {
    ...reply(),
    pages: [{ route: "/two", obligations: [{ ...fact("7"), also: ["/one", "/other"] }, fact("9", second)] }],
    general: [fact("5"), { ...fact("8", "general"), also: ["/third"] }],
  };
  for (const order of [
    [a, b],
    [b, a],
  ]) {
    const data = inventory(...order);
    const items = data.pages.flatMap((p) => p.obligations);
    expect(items.map((i) => [i.digest, i.id]).sort()).toEqual([
      ["5", "base"],
      ["7", second],
      ["9", "99be4b78c8407ff7"],
    ]);
    const owner = data.pages[0];
    const shared = owner?.obligations.find((o) => o.digest === "7");
    expect([owner?.route, ...(shared?.also ?? [])].sort()).toEqual(["/extra", "/one", "/other", "/two"]);
    expect(data).toMatchObject({ general: [{ id: "general", also: ["/third"] }] });
    expect(data).not.toHaveProperty("bases");
  }
});

test.each([
  [
    "generated variant collides with a base",
    reply(fact("5")),
    { ...reply(fact("9"), fact("4", "04a9531bb0070554")), bases: {} },
  ],
  ["parent collides with a child", reply(fact("5")), reply(fact("2", "base:max"))],
  ["same meaning has conflicting text", reply(fact("5")), reply({ ...fact("5"), text: "seats max 8" })],
  ["same meaning has conflicting trials", reply(fact("5")), reply({ ...fact("5"), seeds: [] })],
])("%s makes comparison unavailable", (_, a, b) => {
  const { inventory } = scenario();
  expect(() => inventory(a, b)).toThrow(/comparison unavailable/i);
});
test("a generation switch takes precedence over conflicting evidence", () => {
  const { inventory } = scenario();
  expect(() =>
    inventory(reply(fact("5")), { ...reply({ ...fact("5"), text: "other" }), generation: "b".repeat(64) }),
  ).toThrow(/Map changed/);
});

test("repeated pages keep distinct references and flag conflicting page and history metadata", () => {
  const { inventory } = scenario();
  const first = { id: "F1", title: "Issue", severity: "P1", status: "OPEN" };
  const reference = { file: "ui:spec.ts", title: "Total", line: 1, revision: "abc", checks: [] };
  const a = { route: "/one", component: "Order", tests: [reference], findings: [first] };
  const b = {
    route: "/one",
    component: "Other",
    tests: [reference, { ...reference, line: 2 }],
    findings: [
      { ...first, status: "REOPENED" },
      { ...first, id: "F2" },
    ],
  };
  const data = inventory({ ...reply(), pages: [a] }, { ...reply(), pages: [b] });
  expect(data.pages[0]?.tests).toEqual(b.tests);
  expect(data.pages[0]?.findings).toContainEqual(b.findings[1]);
  expect(data).toMatchObject({
    gaps: expect.arrayContaining([
      expect.stringMatching(/Page.*conflict/i),
      expect.stringMatching(/Finding.*conflict/i),
    ]),
  });
});

test("more pages on another path clear known missing routes but never clear traversal gaps or inflate exact totals", () => {
  const { inventory } = scenario();
  const omissions = {
    omitted_routes: ["/one", "/hidden"],
    omitted: { pages: 2, tests: 1, obligations: { rule: 3 }, findings: 0 },
    gaps: ["Gap: traversal stopped"],
  };
  const a = { ...reply(), pages: [], ...omissions };
  const data = inventory(a, { ...reply(), ...omissions });
  expect(data).toMatchObject({
    omitted_routes: ["/hidden"],
    omitted: { pages: 1, tests: 2, obligations: 6 },
    gaps: expect.arrayContaining([
      "Gap: traversal stopped",
      expect.stringMatching(/occurrences.*unique count unknown/i),
    ]),
  });
});

test("withheld routes keep distinct Pages, omissions and shared leads even when labels match", () => {
  const { inventory } = scenario();
  const hidden = (component: string) => ({
    ...reply(),
    pages: [{ route: "[withheld]", component }],
    omitted_routes: ["[withheld]"],
    shared_leads: ["[withheld]"],
    omitted: { pages: 1 },
  });
  expect(inventory(hidden("First"), hidden("Second"))).toMatchObject({
    pages: [{ component: "First" }, { component: "Second" }],
    omitted_routes: ["[withheld]", "[withheld]"],
    shared_leads: ["[withheld]", "[withheld]"],
    omitted: { pages: 2 },
    gaps: [expect.stringMatching(/withheld.*occurrences.*unique count unknown/i)],
  });
});

test("merging references from a second read still enforces the per-page caps", () => {
  const { inventory } = scenario();
  const part = (start: number) => ({
    ...reply(),
    pages: [
      {
        route: "/one",
        tests: Array.from({ length: 100 }, (_, i) => ({
          file: "ui:spec.ts",
          line: start + i,
          title: "Check",
          revision: "abc",
          checks: [],
        })),
        findings: Array.from({ length: 20 }, (_, i) => ({
          id: `F${start + i}`,
          title: "Issue",
          severity: "P1",
          status: "OPEN",
        })),
      },
    ],
  });
  const data = inventory(part(1), part(2));
  expect(data.pages[0]?.tests).toHaveLength(100);
  expect(data.pages[0]?.findings).toHaveLength(20);
  expect(data).toMatchObject({ omitted: { tests: 1, findings: 1 } });
});

test("extracted limits preserve single-target IDs, share routes and keep independent boundary trials when reopened", () => {
  const { run, args, file } = scenario();
  const order = (limits: number[]) =>
    file(
      "Order.tsx",
      `export function Order(){return <>${limits.map((n) => `<input name="seats" type="number" max={${n}}/>`).join("")}</>}
export const routes = [{path:"/one",component: Order},{path:"/two",component:Order}]`,
    );
  const base = "573148745558a811",
    second = "6d8c29b7c94a7332";
  order([9, 5]);
  const single = run(undefined, "context", "/one", "--inventory");
  expect(JSON.parse(single.split("\n")[1] ?? "").pages[0].obligations).toMatchObject([
    { id: base, text: "seats max 9" },
    { id: second, text: "seats max 5" },
  ]);
  const combined = run(undefined, "context", ...args, "--inventory");
  expect(combined).not.toContain('"bases"');
  const data = JSON.parse(combined.split("\n")[1] ?? "");
  expect(data.pages[0].obligations).toMatchObject([
    { id: second, text: "seats max 9", also: ["/two"] },
    { id: base, text: "seats max 5", also: ["/two"] },
  ]);
  expect(data.gaps).toEqual([]);
  run(undefined, "plans", "seed", ...args, "--name", "demo");
  const inventory = () => run(undefined, "plans", "demo", "--inventory");
  const rows = JSON.parse(inventory().split("\n")[1] ?? "");
  expect(rows).toHaveLength(6);
  expect(rows).toContainEqual(
    expect.objectContaining({ id: `${base}:above`, text: expect.stringContaining("above 6") }),
  );
  expect(rows).toContainEqual(
    expect.objectContaining({ id: `${second}:above`, text: expect.stringContaining("above 10") }),
  );
  const cases = [base, second, `${base}:above`, `${second}:above`].map((id, i) => ({
    id: `C${i}`,
    obligation_ids: [id],
    pages: ["/one", "/two"],
    status: "PLANNED",
    priority: "P1",
    intent: "CHECK BEHAVIOR",
    steps: `Enter ${i}`,
    expected: "Check",
    source: "User",
  }));
  run(undefined, "plans", "save", "demo", "--record", JSON.stringify({ cases }));
  const before = inventory();
  const compare = () => run(undefined, "plans", "check", "demo", "--paste", "@ticket");
  file("ticket", "/two /one");
  expect(compare()).toContain("Stale Cases (0)");
  order([9]);
  expect(compare()).toContain("Stale Cases (4): C0, C1, C2, C3");
  expect(inventory()).toEqual(before);
}, 15000);

test("reusing the same ID and limit after losing a page cannot confirm an expectation automatically", () => {
  const { file, run } = scenario();
  const cli = (...args: string[]) => run(undefined, ...args);
  const order = (other: string) =>
    file(
      "Order.tsx",
      `export function Order(){return <input name="seats" type="number" max={5}/>}
export const routes = [{path:"/one",component: Order},{path:"${other}",component:Order}]`,
    );
  order("/two");
  cli("plans", "seed", "QA-1", "--name", "demo");
  const expected = "Allow at most 5 seats";
  const rules = JSON.parse(cli("plans", "demo", "--inventory").split("\n")[1] ?? "");
  const check = {
    id: "C1",
    status: "UNCONFIRMED",
    intent: "CHECK BEHAVIOR",
    priority: "P1",
    steps: "Enter 6",
    source: "candidate",
    expected,
    infer: true,
    pages: ["/one"],
    obligation_ids: ["A", rules[0].id],
  };
  cli(
    "plans",
    "save",
    "demo",
    "--record",
    JSON.stringify({
      cases: [check],
      obligations: [{ id: "A", text: expected, origin: "jira" }],
      rest: [{ disposition: "uncovered", reason: "Later" }],
      final: true,
    }),
  );
  const start = (run: string) => cli("plans", "start", "demo", "--command", "test", "--run", run);
  expect(start("original")).toContain("Confirm the expected result for C1");
  order("/three");
  cli("map", "sync");
  expect(cli("plans", "check", "demo", "--no-sync")).toContain("Stale Cases (1): C1");
  expect(start("changed")).toContain("Confirm the expected result for C1");
}, 15000);

test("a reused parent with a different meaning makes a linked boundary stale even if its number stays the same", () => {
  const { run, args } = scenario();
  const initial = fact("5");
  run([reply(initial), reply()], "plans", "seed", ...args, "--name", "demo");
  const row = {
    id: "boundary",
    obligation_ids: ["base:max"],
    pages: ["/one"],
    status: "PLANNED",
    priority: "P1",
    intent: "CHECK BEHAVIOR",
    steps: "Enter 5",
    expected: "Accepted",
    source: "User",
  };
  run(undefined, "plans", "save", "demo", "--record", JSON.stringify({ cases: [row] }));
  const revised = {
    ...initial,
    digest: "new",
    seeds: [...initial.seeds, { case: "above", value: "7", measure: "value" }],
  };
  const compare = (data: ReaderData[]) =>
    run(data, "plans", "check", "demo", "--no-sync", "--paste", "@ticket");
  expect(compare([reply(revised), reply()])).toContain("Stale Cases (1): boundary");
  expect(() => compare([reply(initial), reply({ ...initial, text: "other" })])).toThrow(
    /comparison unavailable/i,
  );
});

test("two full selections keep all 300 parents and their trials when the saved plan is reopened", () => {
  const { run, args, cwd } = scenario();
  const full = (prefix: string) => ({
    ...reply(...Array.from({ length: 150 }, (_, i) => fact(String(i), `${prefix}${i}`))),
    omitted: { obligations: { rule: 1 } },
  });
  run([full("a"), full("b")], "plans", "seed", ...args, "--name", "demo");
  const db = connectLedger(join(cwd, ".dokimos/ledger.db"));
  try {
    const plan = readPlan(db, "demo");
    expect(plan.obligations).toHaveLength(600);
    expect(plan.obligations.find((o) => o.id === "b149:max")).toMatchObject({
      parent: "b149",
      disposition: "needs_confirmation",
    });
    expect(plan.gaps).toContainEqual(
      expect.objectContaining({ text: expect.stringMatching(/occurrences.*unique count unknown/i) }),
    );
    expect(JSON.stringify(plan)).not.toContain('"bases"');
  } finally {
    db.close();
  }
});

test("a missing Source Map accounts for every unchecked target until the next sync", () => {
  const { run, args, file, cwd } = scenario();
  const context = (...options: string[]) => run(undefined, "context", ...args, ...options);
  const inventory = () => JSON.parse(context("--inventory").split("\n")[1] ?? "");
  expect(inventory().gaps).toEqual([expect.stringContaining("2 targets unchecked")]);
  expect(context()).toContain("2 targets unchecked");
  file("Pages.tsx", 'function One(){return <input required/>} const a=<Route path="/one" element={<One/>}/>');
  run(undefined, "map", "sync");
  expect(inventory().pages.map((p: { route: string }) => p.route)).toEqual(["/one"]);
  renameSync(join(cwd, ".dokimos/ledger.db"), join(cwd, ".dokimos/offline.db"));
  file("ticket", "/two /one");
  const withoutHistory = inventory();
  expect(withoutHistory.pages).toMatchObject([{ route: "/one" }]);
  expect(withoutHistory.gaps).toContainEqual(expect.stringContaining("Ledger unavailable"));
});

test.each([
  ["1", true],
  ["not-a-number", false],
  ["", false],
] as const)("only a verified revision mismatch stops later reads (%s)", (revision, stop) => {
  const { run, args, cwd } = scenario();
  const db = connectMap(join(cwd, ".dokimos/map.db"));
  try {
    db.prepare("INSERT INTO meta VALUES('generation',?),('extraction_revision',?)").run(
      "b".repeat(64),
      revision,
    );
  } finally {
    db.close();
  }
  const result = run(undefined, "context", ...args);
  if (stop) expect(result).toMatch(/extraction changed.*2 targets unchecked/);
  else expect(result.match(/Gap: Could not read/g)).toHaveLength(2);
});

test("an unavailable map cannot hide a later invalid path from a diff", () => {
  const { cwd, file, run } = scenario();
  const root = join(cwd, "source");
  file(
    ".dokimos/config.toml",
    '[app]\nbase_url="https://app.test"\n[[repos]]\nid="ui"\nrole="frontend"\nroot="source"\n',
  );
  execFileSync("git", ["clone", "-q", "--shared", "--no-checkout", process.cwd(), root]);
  const git = (...args: string[]) =>
    execFileSync("git", args, { cwd: root, input: "", encoding: "utf8" }).trim();
  file("source/a.tsx", "");
  file("source/b::invalid.tsx", "");
  git("add", "a.tsx", "b::invalid.tsx");
  const empty = git("mktree");
  for (const extra of [[], ["--inventory"]])
    expect(() => run(undefined, "context", "--diff", empty, "--no-sync", ...extra)).toThrow(
      "Context needs only",
    );
});
