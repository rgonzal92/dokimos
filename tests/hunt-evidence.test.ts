import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { PNG } from "pngjs";
import { parse } from "valibot";
import { expect, onTestFinished, test } from "vitest";
import { buildHash } from "../src/core/build.ts";
import { act } from "../src/core/models.ts";
import { admissionRefusal, decode, render } from "../src/core/report/index.ts";
import { connectLedger } from "../src/store/db.ts";
import {
  evaluateRun,
  importRun,
  nextCheck,
  planBatch,
  prepareBatch,
  readRun,
  record,
  startRun,
} from "../src/store/report.ts";
import { finding } from "../src/surface/report/index.ts";
import { itemsResult, observeItems } from "./plan-observation.ts";

const run = "hunt";
const rule = {
  expected: "The status reads Unknown",
  conditions: "Viewer",
  checkpoint: "Items",
  revision: "abc",
};
const key = { case: "C1", attempt: 1 };
const proposal = {
  kind: "decision",
  ...key,
  ...rule,
  note: "Verified Viewer access",
  rule: "Suggestion",
  source: "Similar form",
  authorized: true,
  verified: true,
};
const batch = { kind: "batch", ...key, record: "item", revision: rule.revision };
const item = {
  id: key.case,
  intent: "CHECK BEHAVIOR",
  criteria: [rule.expected],
  prerequisites: ["Viewer"],
  pages: ["/items"],
};
function trial(cases = [item], changes = {}) {
  const workspace = mkdtempSync(join(tmpdir(), "hunt-"));
  const dir = join(workspace, ".dokimos");
  mkdirSync(join(dir, "runs", run), { recursive: true, mode: 0o700 });
  writeFileSync(join(dir, "config.toml"), '[app]\nbase_url="https://app.example.test"\n', { mode: 0o600 });
  const db = connectLedger(join(dir, "ledger.db"));
  onTestFinished(() => {
    db.close();
    rmSync(workspace, { recursive: true, force: true });
  });
  const selected = cases.map((c) => c.id);
  const criteria = [...new Set(cases.flatMap((c) => c.criteria))];
  const start = {
    kind: "start",
    command: "bug-hunt",
    ticket: "",
    pages: item.pages,
    selected,
    cases,
    criteria,
  };
  startRun(db, run, { ...start, ...changes }, workspace);
  const append = (data: unknown) => record(db, run, data, { workspace });
  const prepare = (data: unknown) => prepareBatch(db, workspace, append(data).batch);
  const plan = (data: unknown) => planBatch(db, workspace, run, { data, turn: "s1" });
  const journal = () => readRun(db, run);
  return { db, workspace, append, prepare, plan, journal };
}

test("a pending hunt goal holds a saved decision before a batch can be issued", () => {
  const t = trial([{ ...item, intent: "UNCONFIRMED" }]);
  t.append(proposal);
  const pending = t.journal();
  expect(() => t.append(batch)).toThrow(/Case Intent/);
  expect(t.journal()).toEqual(pending);
});

const current = { ...proposal, rule: "Current", source: "User this run" };
test.each([
  ["Suggestion", "conditions", " \t "],
  ["Suggestion", "checkpoint", "  uNkNOwN "],
  ["Suggestion", "expected", " pEnDiNg "],
  ["Suggestion", "source", "unverified"],
  ["Suggestion", "checkpoint", "\u2800"],
  ["Current", "conditions", "\u115f"],
  ["Suggestion", "source", "\ufe0f"],
  ["Current", "expected", "Pen\u2800ding"],
  ["Current", "conditions", "\u0007"],
  ["Suggestion", "source", "p\u0000ending"],
  ["Current", "conditions", " "],
  ["Current", "checkpoint", ""],
  ["Current", "expected", "aMbIgUous"],
  ["Current", "source", " pending "],
] as const)("an unsupported %s %s refuses both kinds of first batch atomically", (rule, field, value) => {
  const t = trial();
  const data = [{ ...(rule === "Current" ? current : proposal), [field]: value }, batch];
  const before = t.journal();
  expect(() => t.plan(data)).toThrow(/conditions.*checkpoint/);
  expect(() => t.append(data)).toThrow(/conditions.*checkpoint/);
  expect(t.journal()).toEqual(before);
});

test.each([
  { revision: "" },
  { revision: "UnKnown" },
  { revision: "pending" },
  { revision: "unverified" },
  { revision: buildHash() },
  { revision: "abc", change: { revision_source: "unknown" } },
  { revision: "abc", change: { revision: "def" } },
])(
  "a Suggestion requires a known matching application revision ($revision, $change)",
  ({ revision, change }) => {
    const t = trial();
    const data = [
      { ...proposal, revision },
      { ...batch, revision, ...change },
    ];
    expect(reason(() => t.append(data))).toMatch(/application revision/);
    expect(t.journal().map((e) => e.kind)).toEqual(["start"]);
  },
);

const unanswered = { ...item, intent: "UNCONFIRMED" };
test.each([
  { problem: "goal", decision: { confirmed_intent: undefined }, hint: /Case Intent/ },
  { problem: "approval", decision: { authorized: false }, hint: /authority/ },
  { problem: "prerequisites", decision: { verified: false }, hint: /prerequisites/ },
  { problem: "proposal", decision: { expected: "pending" }, hint: /expected/ },
  { problem: "revision", decision: { revision: "xyz" }, hint: /revision/ },
  { problem: "provenance", binding: { revision_source: "unknown" }, hint: /revision/ },
  {
    problem: "build",
    binding: { revision: buildHash() },
    decision: { revision: buildHash() },
    hint: /revision/,
  },
  { problem: "Current rule", decision: { rule: "Current", conditions: " " }, hint: /conditions/ },
])("the final claim rechecks a saved $problem before Began", ({ decision, binding, hint }) => {
  const t = trial([unanswered]);
  const p = t.prepare([{ ...proposal, confirmed_intent: "CHECK BEHAVIOR" }, batch]);
  p.check(["check"]);
  const prior = t.journal();
  Object.assign(p.decision, decision);
  Object.assign(p.batch, binding);
  expect(() => p.claim(["check"])).toThrow(hint);
  expect(t.journal()).toEqual(prior);
});

const markers = {
  account: ["#who", "Viewer"],
  context: { scope: ["#agency", "Sample"] },
  role: ["#role", "Viewer"],
  route: "/items",
  ready: ["h1", "Items"],
  state: ["#state", "Ready"],
  identity: ["#identity", "Sample"],
  release: ["#build", rule.revision],
};
function protectedGroup(criteria: string[], checkpoint = rule.expected, last = {}) {
  const cases = criteria.map((expected, index) => ({
    ...item,
    id: `C${index + 1}`,
    criteria: [expected],
    protected: true,
    ...(index === criteria.length - 1 ? last : {}),
  }));
  const t = trial(cases);
  t.append({ ...current, live: markers, checkpoint });
  const items = cases.map((c) => ({
    case: c.id,
    attempt: 1,
    expected: c.criteria[0],
    target: `css:#${c.id}`,
    value: "visible",
    authorized: true,
    independent: true,
  }));
  const data = {
    kind: "checks",
    batch: { ...key, revision: rule.revision, record: "sample", snapshot_id: "s1", row: "s1:e1" },
    items,
  };
  return { ...t, data };
}
const api = { method: "POST", path: "/api/items", status: 200 };
test.each([
  { last: { blocked: true }, hint: /blocked/ },
  { last: { api: { ...api, requires: "json" } }, hint: /API Gap/ },
  { last: { api: { ...api, status: 404, requires: "readback" } }, hint: /API Gap/ },
])("a hunt refuses the entire group before an ineligible $last", ({ last, hint }) => {
  for (const criteria of [
    [rule.expected, "Details"],
    [rule.expected, "Details", "Save"],
  ]) {
    const t = protectedGroup(criteria, rule.expected, last);
    const prior = t.journal();
    expect(reason(() => t.plan(t.data))).toMatch(hint);
    expect(reason(() => t.append(t.data))).toMatch(hint);
    expect(t.journal()).toEqual(prior);
  }
});
test.each([
  { criteria: [rule.expected, "Pending"] },
  { criteria: [rule.expected, "Details visible", "  unVERIFIED "] },
  { criteria: [rule.expected, "Details visible"], checkpoint: ` ${rule.expected}` },
])(
  "reject a protected hunt group before item one for $criteria or a different checkpoint",
  ({ criteria, checkpoint }) => {
    const t = protectedGroup(criteria, checkpoint);
    const prior = t.journal();
    expect(() => t.plan(t.data)).toThrow(/checkpoint.*separate/);
    expect(() => t.append(t.data)).toThrow(/checkpoint.*separate/);
    expect(t.journal()).toEqual(prior);
  },
);

test.each(["pending", "The button is hidden"])(
  "a saved group rechecks later items (%s) at claim",
  (expected) => {
    const t = protectedGroup([rule.expected, "Details visible"]);
    const p = t.prepare(t.data);
    const last = p.batch.checks.at(-1);
    if (!last) throw new Error("Missing check");
    last.expected = expected;
    const before = t.journal();
    expect(() => p.claim(["check"])).toThrow(/check/);
    expect(t.journal()).toEqual(before);
  },
);

test.each(["prepare", "plan"] as const)("%s binds every hunt claim to one authorized row check", (open) => {
  const t = protectedGroup([rule.expected, "Details"], rule.expected, { api });
  const { row: scope, snapshot_id } = t.data.batch;
  let p: Prepared | undefined = t[open](t.data);
  for (const { target, value } of t.data.items) {
    if (!p) throw new Error("Missing continuation");
    const pending = p;
    const prior = t.journal();
    for (const ops of [["click"], ["check", "click"], ["check", "check"]])
      expect(reason(() => pending.claim(ops))).toMatch(/one UI Check/);
    const step = { op: "check", target, value, scope };
    const cmd = parse(act, { steps: [step], snapshot_id, screenshot: true });
    for (const changed of [
      { target: "css:#other" },
      { value: "hidden" },
      { scope: "s1:e2" },
      { op: "click" },
    ]) {
      const bad = parse(act, { ...cmd, steps: [{ ...step, ...changed }] });
      expect(reason(() => pending.claim(["check"], bad))).toMatch(/authorized check/);
    }
    for (const changed of [
      { snapshot_id: "s2" },
      { screenshot: false },
      { steps: [...cmd.steps, ...cmd.steps] },
    ])
      expect(reason(() => pending.claim(["check"], { ...cmd, ...changed }))).toMatch(/selected row/);
    expect(t.journal()).toEqual(prior);
    expect(p.claim(["check"], cmd)).toBe(true);
    p.observe(itemsResult("proof.png", "/items"), { live_checked: true });
    p = nextCheck(t.db, t.workspace, p.batch.batch);
  }
  expect(p).toBeUndefined();
});

function reason(send: () => unknown) {
  try {
    send();
  } catch (error) {
    return admissionRefusal(error);
  }
}
test("only recognized dispatch refusals expose guidance, even with the same message", () => {
  const t = trial([unanswered]);
  const hint = reason(() => t.plan([{ ...current, note: "private input" }, batch]));
  expect(hint).toMatch(/Case Intent.*confirmed_intent/);
  expect(hint).not.toContain("private");
  expect(admissionRefusal(new Error(hint))).toBeUndefined();
});

test("a group refusal identifies out-of-order checks and unselected cases", () => {
  const t = protectedGroup([rule.expected, "Details visible"]);
  const changed = { ...t.data, items: t.data.items.toReversed() };
  expect(reason(() => t.prepare(changed))).toMatch(/independent checks/);
  const unselected = t.data.items.map((i) => (i.case === "C2" ? { ...i, case: "C3" } : i));
  expect(reason(() => t.plan({ ...t.data, items: unselected }))).toMatch(/selected/);
});

const second = { ...item, id: "C2" };
const opening = {
  ...key,
  kind: "decision",
  rule: "Prerequisite",
  expected: "Viewer in Sample",
  source: "Run prerequisites",
  authorized: true,
  verified: false,
  note: "Open Items",
};

test("a mixed hunt allows an opening read on the held first case and ordinary work on the next", () => {
  const t = trial([unanswered, second]);
  const p = t.prepare([opening, { ...batch, revision: "pending" }]);
  const command = parse(act, { steps: [{ op: "goto", target: "/items", dialog: "accept" }] });
  expect(reason(() => p.claim(["goto"], command))).toMatch(/no accepted dialog/);
  expect(reason(() => p.claim(["click"]))).toMatch(/Read-only/);
  expect(p.claim(["goto"])).toBe(true);
  p.observe(itemsResult("", "/items"));
  const next = t.prepare([
    { ...current, case: "C2", revision: "unknown" },
    { ...batch, case: "C2", revision: "unknown" },
  ]);
  expect(next.claim(["check"])).toBe(true);
  observeItems(next, t.workspace, run);
  t.append({
    kind: "assessment",
    case: "C2",
    attempt: 1,
    batch: next.batch.batch,
    actual: rule.expected,
    decisive: true,
    conclusion: "match",
  });
  const results = evaluateRun(t.db, run, t.workspace).results;
  expect(results.map((r) => r.verdict)).toEqual(["BLOCKED", "PASS"]);
});

type Trial = ReturnType<typeof trial>;
type Prepared = ReturnType<Trial["prepare"]>;
function observe(t: Trial, p: Prepared, fail = false) {
  expect(p.claim(["check"])).toBe(true);
  const screenshot = join(".dokimos/runs", run, `${p.batch.batch}.png`);
  writeFileSync(join(t.workspace, screenshot), PNG.sync.write(new PNG({ width: 1, height: 1 })), {
    mode: 0o600,
  });
  p.observe(itemsResult(screenshot, "/items", { fail }), { live_checked: !!p.decision.live });
  return {
    kind: "assessment",
    case: p.batch.case,
    attempt: p.batch.attempt,
    batch: p.batch.batch,
    actual: fail ? "Status missing" : p.decision.expected,
    decisive: true,
    conclusion: fail ? "contradiction" : "match",
  };
}
test.each([
  { field: "conditions", value: " ", verdict: "BLOCKED", fail: false },
  { field: "expected", value: "\u200b", verdict: "BLOCKED" },
  { field: "checkpoint", value: "\u200d", verdict: "BLOCKED", fail: false },
  { field: "expected", value: "\u0000", verdict: "BLOCKED" },
  { field: "conditions", value: "pen\u0007ding", verdict: "BLOCKED", fail: false },
  { field: "expected", value: " Pending ", verdict: "BLOCKED" },
  { field: "source", value: "unverified", verdict: "BLOCKED" },
  { field: "checkpoint", value: "aMbIgUous", verdict: "BLOCKED" },
  { field: "revision", value: "other", verdict: "BLOCKED" },
  { field: "build", value: "abc", verdict: "BLOCKED" },
  { field: "revision_source", value: "unknown", verdict: "BLOCKED" },
  { field: "expected", value: rule.expected, verdict: "FAIL" },
  { field: "conditions", value: " ", verdict: "PASS", fail: false, legacyCurrent: true },
])(
  "legacy $field '$value' remains readable and grades $verdict",
  ({ field, value, verdict, fail = true, legacyCurrent }) => {
    const t = trial();
    const assessment = observe(t, t.prepare([legacyCurrent ? current : proposal, batch]), fail);
    t.append(legacyCurrent ? assessment : { ...assessment, confirmation: rule });
    const original = t.journal().map(decode);
    for (const e of original) {
      if (e.kind === "decision" && field in e) Object.assign(e, { [field]: value });
      if (e.kind === "assessment" && e.confirmation && field in e.confirmation && field !== "revision")
        Object.assign(e.confirmation, { [field]: value });
      const b =
        e.kind === "batch"
          ? e
          : e.kind === "began"
            ? e.binding
            : e.kind === "observation"
              ? e.began.binding
              : undefined;
      if (b) {
        delete b.revision_source;
        if (field === "revision_source") b.revision_source = "unknown";
        if (field === "build") b.build = value;
      }
    }
    const archive = connectLedger(join(t.workspace, ".dokimos/archive.db"));
    onTestFinished(() => {
      archive.close();
    });
    importRun(archive, run, original);
    expect(evaluateRun(archive, run, t.workspace).results[0]?.verdict).toBe(verdict);
    expect(readRun(archive, run).slice(0, -1)).toEqual(original);
  },
);

test("three protected hunt checks keep their own checkpoints after a clean first mismatch", () => {
  const expected = [rule.expected, "Details visible", "Save available"];
  const t = protectedGroup(expected);
  const assessments = [];
  let p: Prepared | undefined = t.plan(t.data);
  for (const [index, checkpoint] of expected.entries()) {
    if (!p) throw new Error("Missing continuation");
    expect(p.decision).toMatchObject({ case: `C${index + 1}`, conditions: "Viewer", checkpoint });
    assessments.push(observe(t, p, index === 0));
    p = nextCheck(t.db, t.workspace, p.batch.batch);
  }
  expect(p).toBeUndefined();
  for (const result of assessments) t.append(result);
  expect(evaluateRun(t.db, run, t.workspace).results.map((r) => r.verdict)).toEqual(["FAIL", "PASS", "PASS"]);
});

const inferred = "Ticket + Code item";
const prepare = {
  record: "Sample",
  designation: "user",
  button: "Edit",
  effects: ["edit"],
  after: rule.expected,
  cleanup: "manual",
};
test.each([
  { rule: "Current" },
  { rule: "Ticket + Code", source: inferred },
  { rule: "Preparation", live: { ...markers, prepare } },
])("unresolved intent also holds a $rule hunt plan", (change) => {
  const jira = { inferred: { C1: [rule.expected, inferred] } };
  const t = trial([unanswered], { jira });
  const data = [{ ...current, ...change }, batch];
  expect(reason(() => t.plan(data))).toMatch(/Case Intent/);
  expect(t.journal().map((e) => e.kind)).toEqual(["start"]);
});

test("independent delayed answers keep exact words and link one confirmed contradiction without replay", async () => {
  const t = trial([item, second]);
  const grades = () => evaluateRun(t.db, run, t.workspace).results.map((r) => r.verdict);
  const first = observe(t, t.prepare([proposal, batch]));
  const answer = {
    ...rule,
    expected: "  Details are visible\nThe label reads Unknown  ",
    checkpoint: "Item card",
  };
  const last = t.plan([
    { ...proposal, ...answer, case: "C2" },
    { ...batch, case: "C2" },
  ]);
  const failure = observe(t, last, true);
  expect(grades()).toEqual(["BLOCKED", "BLOCKED"]);
  expect(last.batch.revision_source).toBe("declared");
  t.append({ ...first, confirmation: rule });
  expect(grades()).toEqual(["PASS", "BLOCKED"]);
  t.append({ ...failure, confirmation: answer });
  expect(grades()).toEqual(["PASS", "FAIL"]);
  expect(t.journal().filter((e) => e.kind === "began")).toHaveLength(2);
  expect(t.journal().at(-1)).toMatchObject({ confirmation: { ...answer, build: buildHash() } });
  const add = (symptom: string, ...extra: string[]) =>
    finding(
      [
        "add",
        "--route",
        "/items",
        "--title",
        "Details missing",
        "--symptom",
        symptom,
        "--batch",
        failure.batch,
        "--trigger",
        "Open Items",
        ...extra,
      ],
      "",
      t.workspace,
    );
  await expect(add("Different")).rejects.toThrow(/original Case Evidence/);
  const id = await add(failure.actual);
  expect(id).toMatch(/^[a-f0-9]{16}$/);
  await expect(add(failure.actual)).resolves.toBe(id);
  await expect(add(failure.actual, "--dependency", "Renderer")).rejects.toThrow(/differs/);
});

test.each(["conditions", "expected", "checkpoint", "revision", "build", "deployment", "image", "answer"])(
  "a changed or missing %s withholds credit even after intent is confirmed",
  (part) => {
    const t = trial([unanswered]);
    t.append({ ...proposal, authorized: false });
    const decision = { ...proposal, attempt: 2, confirmed_intent: "CHECK BEHAVIOR" };
    const p = t.prepare([decision, { ...batch, attempt: 2 }]);
    expect(reason(() => p.claim(["click"]))).toMatch(/Read-only/);
    const assessment = observe(t, p);
    const field = part in rule ? { [part]: `${rule[part as keyof typeof rule]} ` } : {};
    const confirmation = part === "answer" ? undefined : { ...rule, ...field };
    if (part === "image")
      writeFileSync(join(t.workspace, ".dokimos/runs", run, `${assessment.batch}.png`), "");
    if (part === "deployment") t.append({ kind: "deployment", reason: "change", components: [] });
    const build = part === "build" ? () => "changed" : undefined;
    record(t.db, run, { ...assessment, confirmation }, { workspace: t.workspace, build });
    expect(evaluateRun(t.db, run, t.workspace).results[0]?.verdict).toBe("BLOCKED");
    expect(t.journal().filter((e) => e.kind === "began")).toHaveLength(1);
  },
);

test("an exact answer resolves no opening question and the caller cannot supply the build", () => {
  const questions = ["Should the viewer see the status?"];
  const t = trial([unanswered], { questions });
  const p = t.plan([{ ...proposal, confirmed_intent: "CHECK BEHAVIOR" }, batch]);
  const assessment = observe(t, p);
  expect(() => t.append({ ...assessment, confirmation: { ...rule, build: buildHash() } })).toThrow(
    /Omit confirmation.build/,
  );
  t.append({ ...assessment, confirmation: rule });
  const summary = () => render(run, evaluateRun(t.db, run, t.workspace)).summary;
  expect(summary().label).toEqual("Hunt Result Exploration blocked · 1 open gap(s)");
  t.append({
    kind: "review",
    source: "user",
    item: "q1",
    reference: "Viewer rule",
    evidence: "Yes",
    resolved: questions,
  });
  expect(summary().label).toEqual("Hunt Result No confirmed defects found");
});
