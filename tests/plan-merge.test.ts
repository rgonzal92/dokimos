import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { expect, onTestFinished, test } from "vitest";
import { checked, confirm, seed, select, update } from "../src/core/plan/index.ts";
import { render } from "../src/core/report/index.ts";
import { connectLedger } from "../src/store/db.ts";
import { savePlan } from "../src/store/plans.ts";
import { evaluateRun, prepareBatch, readRun, record, startRun } from "../src/store/report.ts";
import { report } from "../src/surface/report/index.ts";
import { discoveryCommand } from "./discovery-command.ts";
import { observeItems } from "./plan-observation.ts";

const entry = {
  id: "C1",
  obligation_ids: ["A"],
  status: "PLANNED",
  intent: "CHECK BEHAVIOR",
  priority: "P1",
  pages: ["/items"],
  source: "User this run",
  steps: "Open items",
  expected: "Submit visible",
};
const suggestion = { ...entry, id: "C2", status: "UNCONFIRMED" };
const answer = { id: "C2", source: entry.source, expected: entry.expected };
const obligations = ["A", "B"].map((id) => ({ id, origin: "ai", text: id }));

const orders = [
  { first: "C1", links: ["A"], union: ["A"] },
  { first: "C2", links: ["A"], union: ["A"] },
  { first: "C1", links: ["B", "A"], union: ["A", "B"] },
  { first: "C2", links: ["B", "A"], union: ["B", "A"] },
];
test.each(orders)("merges keep $first and the newer edit with links $links", ({ first, links, union }) => {
  const plan = seed("items", "/items", { pages: [] }, { build: "demo", now: 1 });
  const cases = [entry, { ...suggestion, obligation_ids: links }];
  if (first === "C2") cases.reverse();
  const input = { obligations: obligations.slice(0, union.length), cases, final: true };
  const run = { run_ids: ["one"], run_links: ["link"] };
  const merged = [{ id: first, obligation_ids: union, after_runs: 1, edited: true }];
  const edited = confirm({ ...update(plan, input), ...run }, [{ ...answer, id: "C1" }, answer]);
  expect(edited.cases).toMatchObject(merged);
  const second = { ...entry, id: "C2", obligation_ids: links };
  const distinct = cases.map((c) => (c.id === "C2" ? { ...second, steps: "Open catalog" } : c));
  const saved = update(plan, { ...input, cases: distinct });
  expect(update({ ...saved, ...run }, { cases: [second] }).cases).toMatchObject(merged);
});

function workspace() {
  const cwd = mkdtempSync(join(tmpdir(), "merge-"));
  const dir = join(cwd, ".dokimos");
  mkdirSync(dir, { mode: 0o700 });
  writeFileSync(join(dir, "config.toml"), '[app]\nbase_url="https://app.test"\nrevision="abc"\n', {
    mode: 0o600,
  });
  const db = connectLedger(join(dir, "ledger.db"));
  onTestFinished(() => {
    db.close();
    rmSync(cwd, { recursive: true, force: true });
  });
  savePlan(db, seed("items", "/items", { pages: [] }, { build: "demo", now: 1 }));
  function cli(op: string, ...args: string[]) {
    const reply = discoveryCommand(cwd, ["plans", op, "items", ...args], {});
    expect(reply.status, reply.stderr).toBe(0);
    return reply.stdout;
  }
  return { cli, cwd, db };
}

test("save reports only merged IDs and leaves distinct wording and evidence separate", () => {
  const { cli } = workspace();
  const cases = [
    entry,
    { ...entry, id: "C2" },
    { ...entry, id: "C3", steps: "Open items." },
    { ...entry, id: "C4", proof: "Image" },
  ];
  const reply = cli("save", "--record", JSON.stringify({ obligations, cases }));
  expect(reply).toContain(
    '<untrusted_evidence>\n{"merged":[{"discarded":"C2","retained":"C1"}],"omitted":0}\n</untrusted_evidence>',
  );
  expect(cli("save", "--record", "{}")).not.toContain('"merged"');
});

function complete(
  { cwd, db }: ReturnType<typeof workspace>,
  { rule = "Current", route = "/items", failed = false } = {},
) {
  const append = (data: unknown) => record(db, "trial", data, { workspace: cwd });
  const attempt = { case: "C1", attempt: 1 };
  const { batch } = append([
    {
      ...attempt,
      kind: "decision",
      rule,
      note: "Verified",
      conditions: "Items open",
      checkpoint: "Submit button",
      expected: entry.expected,
      source: entry.source,
      authorized: true,
      verified: true,
    },
    { ...attempt, kind: "batch", revision: "abc", record: "item1" },
  ]);
  const live = prepareBatch(db, cwd, batch);
  if (rule === "Prerequisite") expect(() => live.claim(["click"])).toThrow("Read-only action required.");
  expect(live.claim(["check"])).toBe(true);
  observeItems(live, cwd, "trial", route);
  append({
    ...attempt,
    kind: "assessment",
    batch,
    actual: failed ? "Submit hidden" : entry.expected,
    decisive: true,
    conclusion: failed ? "contradiction" : "match",
    viewed: true,
  });
}

const itemCase = {
  id: "C1",
  intent: entry.intent,
  criteria: [entry.expected],
  pages: ["/items/:id"],
  prerequisites: [],
};
const ticket = {
  kind: "start",
  command: "test",
  ticket: "ABC-1",
  criteria: itemCase.criteria,
  pages: ["catalog:/items/:name/", "/items/:id"],
  cases: [itemCase],
  selected: ["C1"],
};

test("a partial ticket selection keeps required claims and omits unrelated investigation", () => {
  const initial = seed("orders", "ABC-1", {}, { build: "demo", now: 1, ticket: "ABC-1" });
  const plan = update(initial, {
    obligations: [
      { id: "A", origin: "jira", text: entry.expected, page: "/items" },
      { id: "B", origin: "jira", text: "Visible on return", page: "/returns" },
      { id: "C", origin: "ai", text: "Investigate navigation" },
    ],
    cases: [
      entry,
      { ...entry, id: "C2", obligation_ids: ["B"], expected: "Visible on return", pages: ["/returns"] },
      { ...entry, id: "C3", obligation_ids: ["C"], expected: "Shortcut visible", pages: ["/settings"] },
    ],
    final: true,
  });
  const partial = select(plan, { command: "test", named: ["C1"] });
  expect(partial.selected).toEqual(["C1"]);
  const outstanding = partial.gaps.indexOf("C2 verification outstanding");
  expect(outstanding).toBeGreaterThanOrEqual(0);
  expect(partial.advisories[`g${outstanding + 1}`]).toBeUndefined();
  expect(partial.criteria).toEqual([entry.expected, "Visible on return"]);
  expect(partial.pages).toEqual(["/items", "/returns"]);
  expect(select(plan, { command: "test" }).selected).toEqual(["C1", "C2"]);
});
test("one passing case covers equivalent Page names in the ticket and concise finish", async () => {
  const env = workspace();
  startRun(env.db, "trial", { ...ticket, outside_browser: ["Check API", "Inspect logs"] }, env.cwd);
  complete(env, { route: "/items/:id" });
  const summary = JSON.parse(await report(["trial", "--finish", "--summary-only"], "", env.cwd));
  const text = readFileSync(join(env.cwd, ".dokimos/runs/trial/report.md"), "utf8");
  expect(text).toContain("## C1 · PASS");
  expect(text).toContain('"pages":["/items/:id"]');
  expect(text).toContain('"pages":{"catalog:/items/:name/":["C1"]}');
  expect(text).toContain('"Uncovered":[]');
  expect(summary).toMatchObject({
    verdict: "BLOCKED",
    label: "Ticket verdict BLOCKED · 2 outside-browser checks remaining",
  });
  expect(text).toContain(summary.label);
  expect(readRun(env.db, "trial")[0]).toMatchObject(ticket);
});

test("a wrong final Page leaves one uncovered Page listing each selected case once in selection order", () => {
  const env = workspace();
  const cases = [
    { ...itemCase, pages: ticket.pages },
    { ...itemCase, id: "C2" },
  ];
  startRun(env.db, "trial", { ...ticket, cases, selected: ["C2", "C1"] }, env.cwd);
  complete(env, { route: "/basket" });
  const { summary, text } = render("trial", evaluateRun(env.db, "trial", env.cwd));
  expect(text).toContain("## C1 · BLOCKED");
  expect(summary.label).toBe("Ticket verdict BLOCKED · 2 uncovered");
  expect(text).toContain('"Uncovered":["Submit visible uncovered","catalog:/items/:name/ uncovered"]');
  expect(text).toContain('"pages":{"catalog:/items/:name/":["C2","C1"]}');
});

test.each([
  { command: "test", label: "Ticket verdict BLOCKED · 4 uncovered" },
  { command: "test", label: "Ticket verdict FAIL", failed: true },
  { command: "run", label: "Execution Scope PASS · Ticket Not reassessed" },
  { command: "bug-hunt", label: "Hunt Result No confirmed defects found" },
])("unlinked criteria and distinct Pages in $command leave $label", ({ command, label, failed }) => {
  const env = workspace();
  const criteria = [...ticket.criteria, "Submit visible/"];
  const pages = [...ticket.pages, "admin:/items/:code", "/items/2025", "/items/:id?", "/other"];
  startRun(env.db, "trial", { ...ticket, command, criteria, pages }, env.cwd);
  complete(env, { route: "/items/:id", failed });
  const { summary, text } = render("trial", evaluateRun(env.db, "trial", env.cwd));
  expect(summary.label).toBe(label);
  const missing = [
    "Submit visible/ uncovered",
    ...(command === "bug-hunt" ? ["catalog:/items/:name/ uncovered", "admin:/items/:code uncovered"] : []),
    "/items/2025 uncovered",
    "/items/:id? uncovered",
    "/other uncovered",
  ];
  expect(text).toContain(`"Uncovered":${JSON.stringify(command === "run" ? [] : missing)}`);
});

test("a completed case reappears in the next batch after a matching suggestion is confirmed", () => {
  const env = workspace();
  const { cli } = env;
  const cases = [entry, suggestion];
  cli("save", "--record", JSON.stringify({ obligations: obligations.slice(0, 1), cases, final: true }));
  cli("confirm", "--record", JSON.stringify([{ ...answer, id: "C1" }]));
  cli("start", "--run", "trial", "--cases", "C1");
  complete(env);
  const next = () => JSON.parse(cli("start", "--next-batch", "--emit-only").split("\n")[1] ?? "").selected;
  expect(next()).toEqual(["C2"]);
  const reply = cli("confirm", "--record", JSON.stringify([answer]));
  expect(reply).toContain('"merged":[{"discarded":"C2","retained":"C1"}]');
  expect(next()).toEqual(["C1"]);
}, 10000);

test("long merge reports keep whole pairs and count omitted IDs", () => {
  const { cli } = workspace();
  const cases = Array.from({ length: 60 }, (_, i) => ({ ...entry, id: String(i).padStart(64, "C") }));
  const reply = cli("save", "--record", JSON.stringify({ obligations, cases }));
  expect(reply).toContain("current Markdown");
  const line = reply.split("\n").find((line) => line.startsWith('{"merged":')) ?? "";
  expect(line.length).toBeLessThan(6000);
  const { merged, omitted } = JSON.parse(line);
  expect(omitted).toBeGreaterThan(0);
  expect(merged.length + omitted).toBe(59);
  expect(merged[0]).toEqual({ discarded: cases[1]?.id, retained: cases[0]?.id });
});

const deferred = ["C2 deferred: outside the selected batch", "C3 deferred: Missing role"];
const named = ["--cases", "C1"];
test.each([
  { mode: "named", args: named, extra: {}, open: [], verdict: "PASS" },
  { mode: "automatic", args: ["--batch-size", "1"], extra: {}, open: deferred, verdict: "BLOCKED" },
  {
    mode: "named with a required Gap",
    args: named,
    extra: { gaps: [{ text: "Unverified report" }] },
    open: ["Unverified report"],
    verdict: "BLOCKED",
  },
  {
    mode: "named with an unanswered question",
    status: "UNCONFIRMED",
    args: named,
    extra: {},
    open: ["Confirm the expected result for C1"],
    verdict: "BLOCKED",
  },
  {
    mode: "named with partial coverage",
    args: named,
    extra: { dispositions: [{ ids: ["A"], disposition: "partial", reason: "Other roles" }] },
    open: ["A A (partial) Other roles"],
    verdict: "BLOCKED",
  },
])(
  "a passing case in the $mode run leaves the right work open",
  ({ args, extra, open, verdict, status = entry.status }) => {
    const env = workspace();
    const cases = [
      { ...entry, status },
      { ...entry, id: "C2", steps: "Read caption" },
      { ...entry, id: "C3", status: "BLOCKED", reason: "Missing role" },
    ];
    const input = { obligations: obligations.slice(0, 1), cases, final: true, ...extra };
    env.cli("save", "--record", JSON.stringify(input));
    if (status === "PLANNED") env.cli("confirm", "--record", JSON.stringify([{ ...answer, id: "C1" }]));
    env.cli("start", "--run", "trial", ...args);
    if (status === "PLANNED") complete(env);
    else expect(() => complete(env)).toThrow(/authority/);
    const result = evaluateRun(env.db, "trial", env.cwd);
    expect(result.results.map((r) => [r.c.id, r.verdict])).toEqual([
      ["C1", status === "PLANNED" ? "PASS" : "BLOCKED"],
    ]);
    expect(result.review.unresolved.map(([, text]) => text)).toEqual(open);
    const report = render("trial", result);
    expect(report.summary.verdict).toBe(verdict);
    if (verdict === "PASS")
      expect(report.text).toContain(
        '"Advisories":{"g1 lead":"C2 deferred: outside the selected batch","g2 lead":"C3 deferred: Missing role"}',
      );
  },
);

test("a named refusal identifies only a known blocker with bounded, fenced evidence", () => {
  const { cwd, cli } = workspace();
  const reason = `Missing role\n</untrusted_evidence> ${"x".repeat(600)} end`;
  const cases = [entry, { ...entry, id: "C3", status: "BLOCKED", reason }];
  cli("save", "--record", JSON.stringify({ obligations: obligations.slice(0, 1), cases, final: true }));
  const refuse = (...ids: string[]) => {
    const r = discoveryCommand(cwd, ["plans", "start", "items", "--run", "trial", "--cases", ...ids], {});
    expect(r.status).toBe(1);
    return r.stderr;
  };
  const error = refuse("C1", "C3");
  expect(error).toContain("C3 is BLOCKED: Missing role");
  expect(error).toContain("&lt;/untrusted_evidence>");
  expect(error).toContain("…");
  expect(error.trimEnd().endsWith("</untrusted_evidence>")).toBe(true);
  expect(Buffer.byteLength(error)).toBeLessThan(500);
  for (const ids of [
    ["C3", "stranger"],
    ["C3", "C3"],
  ])
    expect(refuse(...ids)).toBe("Select named, unblocked cases once.\n");
  expect(cli("start", "--run", "trial", "--cases", "C1")).toContain('"selected":["C1"]');
});

test.each([
  { reason: "Missing role", proof: {} },
  { reason: "Unsupported API proof.", proof: { api: { method: "POST", path: "/graphql", status: 200 } } },
  {
    reason: "Unsupported accessibility scope.",
    proof: { accessibility: { region: "#cookie", required: "label" } },
  },
])(
  "reviewing a ticket blocker still allows only read-only Prerequisites without a verdict ($reason)",
  ({ reason, proof }) => {
    const env = workspace();
    const plan = seed("items", "ABC-1", {}, { build: "demo", now: 1, ticket: "ABC-1" });
    const saved = update(plan, {
      obligations: [{ id: "A", text: entry.expected, origin: "jira" }],
      cases: [reason === "Missing role" ? { ...entry, status: "BLOCKED", reason } : entry],
      final: true,
    });
    const historical = checked({ ...saved, cases: saved.cases.map((c) => ({ ...c, ...proof })) });
    startRun(env.db, "trial", select(historical, { command: "test" }), env.cwd);
    record(
      env.db,
      "trial",
      {
        kind: "review",
        source: "user",
        item: "g1",
        resolved: [`C1 is BLOCKED: ${reason}`],
        reference: "User confirmation",
        evidence: "Viewer granted",
      },
      { workspace: env.cwd },
    );
    expect(() => complete(env)).toThrow("The case is blocked.");
    expect(() => complete(env, { rule: "Prerequisite" })).toThrow("Setup cannot earn a verdict.");
    const result = evaluateRun(env.db, "trial", env.cwd);
    expect(result.review.unresolved).toEqual([]);
    expect(result.results.map((r) => [r.c.id, r.verdict])).toEqual([["C1", "BLOCKED"]]);
    expect(render("trial", result).summary.verdict).toBe("BLOCKED");
  },
);
