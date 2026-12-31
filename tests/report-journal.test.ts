import { hash } from "node:crypto";
import {
  chmodSync,
  closeSync,
  mkdirSync,
  mkdtempSync,
  openSync,
  readdirSync,
  readFileSync,
  rmSync,
  truncateSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { PNG } from "pngjs";
import { expect, onTestFinished, test, vi } from "vitest";
import { loadConfig } from "../src/core/config.ts";
import { flock } from "../src/core/linux.ts";
import { readPng } from "../src/core/png.ts";
import { active, decode, review } from "../src/core/report/index.ts";
import { connectLedger, runLedger, write } from "../src/store/db.ts";
import { allowUnrecorded, finishRun, readRun, startCheck, startRun } from "../src/store/report.ts";

const order = {
  id: "C1",
  intent: "CHECK BEHAVIOR",
  criteria: ["Submit visible"],
  pages: ["/items"],
  prerequisites: ["Viewer"],
};
const start = {
  kind: "start",
  command: "test",
  ticket: "ABC-1",
  criteria: order.criteria,
  pages: order.pages,
  cases: [order],
  selected: ["C1"],
};
function workspace(ownHome = true) {
  const root = mkdtempSync(join(tmpdir(), "grading-"));
  if (ownHome) vi.stubEnv("HOME", root);
  const data = join(root, ".dokimos");
  mkdirSync(data, { mode: 0o700 });
  writeFileSync(join(data, "config.toml"), '[app]\nbase_url="https://app.test"\nrevision="abc"\n', {
    mode: 0o600,
  });
  const db = connectLedger(join(data, "ledger.db"));
  onTestFinished(() => {
    db.close();
    vi.unstubAllEnvs();
    rmSync(root, { recursive: true, force: true });
  });
  return { db, root };
}
test.each(["/graphql", "/items/:ID", "/items/:ID/:id"])(
  "older starts retain their original API path %s without authorizing a new request",
  (path) => {
    const { db, root } = workspace();
    const api = { method: "POST", path, status: 200 };
    const historical = { ...start, cases: [{ ...order, api }] };
    importRun(db, "trial", [historical]);
    expect(readRun(db, "trial")[0]).toEqual(historical);
    expect(evaluateRun(db, "trial", root).results[0]).toMatchObject({ c: { api }, verdict: "BLOCKED" });
    expect(() => record(db, "trial", decision, { workspace: root })).toThrow(/closed|finished/i);
  },
);

test("one immutable start preserves full ticket scope and blocks unrecorded actions", () => {
  const { db, root } = workspace();
  expect(() => startRun(db, "trial", { ...start, selected: [] }, root)).toThrow(/selected/);
  allowUnrecorded(db);
  startRun(db, "trial", start, root);
  expect(readRun(db, "trial")).toMatchObject([{ ...start, configured_revision: "abc", scoped: true }]);
  expect(() => startRun(db, "trial", start, root)).toThrow(/start/i);
  expect(() => allowUnrecorded(db)).toThrow(/active/i);
});

import { importRun, planBatch, prepareBatch, record } from "../src/store/report.ts";

const decision = {
  kind: "decision",
  case: "C1",
  attempt: 1,
  rule: "Current",
  note: "Viewer verified",
  expected: "Submit visible",
  source: "User this run",
  authorized: true,
  verified: true,
};
const batch = { kind: "batch", case: "C1", attempt: 1, revision: "abc", record: "item1" };
test("a rejected pair issues no ID, a committed batch is claimed once, and a crash keeps the record locked", () => {
  const { db, root } = workspace();
  startRun(db, "trial", start, root);
  const append = (data: unknown) => record(db, "trial", data, { workspace: root });
  expect(() => append([decision, { ...batch, attempt: 2 }])).toThrow(/attempt/i);
  expect(readRun(db, "trial")).toHaveLength(1);
  const id = append([decision, batch]).batch;
  expect(id).toMatch(/^b\.[0-9a-f]{12}\.trial$/);
  const a = prepareBatch(db, root, id),
    b = prepareBatch(db, root, id);
  expect(a.claim(["click"])).toBe(true);
  expect(b.claim(["click"])).toBe(false);
  expect(() => append({ ...decision, attempt: 2 })).not.toThrow();
  expect(() => append({ ...batch, attempt: 2 })).toThrow(/locked/i);
  const history = readRun(db, "trial");
  const copy = workspace();
  importRun(copy.db, "trial", history);
  expect(() => prepareBatch(copy.db, copy.root, id)).toThrow(/replay|closed|active/i);
  expect(() => append({ kind: "observation", batch: id, counts: {} })).toThrow(/browser|kind/i);
});

import * as v from "valibot";
import { outcome } from "../src/core/models.ts";
import { completedCases as completed, report } from "../src/surface/report/index.ts";

function completedCases(...args: Parameters<typeof evaluateRun>) {
  return completed(evaluateRun(...args)).map((c) => c.id);
}

const counts = { console: 0, page: 0, http: 0, graphql_checked: 0, graphql_errors: 0, graphql_incomplete: 0 };
function result(screenshot: string, overrides: Record<string, unknown> = {}) {
  const r = v.parse(outcome, {
    result: {
      ok: true,
      steps_completed: 1,
      current_url: "",
      matched_route: "/items",
      evidence: counts,
      screenshot_path: screenshot,
      ...overrides,
    },
  }).result;
  if (!r) throw new Error("Missing result.");
  return r;
}
const png = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGJiYGAAAAAA///5C/FYAAAABklEQVQDAAAMAAMmccOwAAAAAElFTkSuQmCC",
  "base64",
);
function shot(root: string, run = "trial", name = "proof") {
  const path = `.dokimos/runs/${run}/${name}.png`;
  mkdirSync(join(root, ".dokimos/runs", run), { recursive: true, mode: 0o700 });
  writeFileSync(join(root, path), png, { mode: 0o600 });
  return path;
}
function assess(id: string) {
  return {
    kind: "assessment",
    case: "C1",
    attempt: 1,
    batch: id,
    actual: "Submit visible",
    decisive: true,
    conclusion: "match",
    viewed: true,
  };
}
function secondWriter(root: string) {
  const writer = connectLedger(join(root, ".dokimos/ledger.db"));
  onTestFinished(() => {
    writer.close();
  });
  return writer;
}
function pendingPlan(transition = false) {
  const { root, db } = workspace();
  startRun(db, "trial", { ...start, cases: [{ ...order, transition }] }, root);
  const pending = planBatch(db, root, "trial", { data: [decision, batch], turn: "s1" });
  const writer = secondWriter(root);
  const refused = result("", { ok: false, steps_completed: 0 });
  const refuse = () => pending.refusal(refused, "preflight", ["click"]);
  return { root, db, writer, pending, refuse };
}

test.each(["missing", "wrong path", "other result"])(
  "a live image cannot use a caller digest or adopt the file (binding %s)",
  (change) => {
    const { root, db, pending } = pendingPlan();
    pending.claim(["check"]);
    const path = shot(root);
    const live = result(path);
    const digest = hash("sha256", png);
    const capture =
      change === "missing"
        ? null
        : {
            result: change === "other result" ? { ...live } : live,
            path: change === "wrong path" ? shot(root, "trial", "other") : path,
            digest,
          };
    pending.observe(live, { screenshot_sha256: digest, before_sha256: digest }, capture);
    const row = readRun(db, "trial").at(-1);
    expect(row).toMatchObject({ kind: "observation", screenshot: path, image_gap: true });
    expect(row).not.toHaveProperty("screenshot_sha256");
    expect(row).not.toHaveProperty("before_sha256");
    record(db, "trial", assess(pending.batch.batch), { workspace: root });
    expect(completedCases(db, "trial", root)).toEqual([]);
  },
);

test("a refusal carrying an ordinary picture keeps the safety Fault without supplying Case Evidence", () => {
  const { root, db, pending } = pendingPlan();
  pending.refusal(result(shot(root), { ok: false, steps_completed: 0 }), "safety", ["check"]);
  expect(readRun(db, "trial").slice(-2)).toMatchObject([
    { kind: "observation", screenshot: null, error: "safety" },
    { kind: "fault", category: "safety" },
  ]);
});

test.each(["details", "errors"])(
  "a near-limit observation with large %s keeps a fingerprint or permanent Gap and the safety Fault",
  (large) => {
    const { root, db, pending } = pendingPlan();
    pending.claim(["check"]);
    const path = shot(root);
    const text = "é".repeat(32330);
    const details = large === "details";
    pending.observe(result(path, { errors_observed: details ? [] : [text] }), {
      safety: true,
      dropped: 2,
      diagnostics: details ? [{ text }] : [],
    });
    const history = readRun(db, "trial");
    const receipt = history.at(-2);
    expect(receipt).toMatchObject({ kind: "observation", screenshot: path, error: "safety" });
    expect(Buffer.byteLength(JSON.stringify(receipt))).toBeLessThanOrEqual(65536);
    if (details)
      expect(receipt).toMatchObject({ dropped: 3, diagnostics: [], screenshot_sha256: hash("sha256", png) });
    else expect(receipt).toMatchObject({ image_gap: true });
    expect(history.at(-1)).toMatchObject({ kind: "fault", category: "safety" });
    expect(pending.claim(["check"])).toBe(false);
  },
);

test.each([
  ["ordinary", false, false],
  ["transition", true, false],
  ["transition with no spare defaults", true, true],
] as const)("a full safety receipt keeps its path, Gap, counts and tab (%s)", (_, transition, full) => {
  const dropped = transition ? 2 : 0;
  const errors_observed = full ? ["observed"] : [];
  const extras = full ? { live_checked: true, generation: 3, setting_result: [["field", "value"]] } : {};
  function save(tab: string) {
    const { root, db, pending } = pendingPlan(transition);
    const live = result(shot(root), { tabs: [tab], errors_observed });
    vi.useFakeTimers({ toFake: ["Date"] });
    try {
      pending.claim(["check"]);
      pending.observe(live, { safety: true, raw_console: transition, dropped, ...extras });
    } finally {
      vi.useRealTimers();
    }
    const history = readRun(db, "trial");
    expect(history.at(-1)).toMatchObject({ kind: "fault", category: "safety" });
    return history.at(-2) ?? {};
  }
  const { screenshot_sha256, before_sha256, ...base } = save("");
  const tab = "x".repeat(65536 - Buffer.byteLength(JSON.stringify(base)));
  const row = save(tab);
  expect(Buffer.byteLength(JSON.stringify(row))).toBeLessThanOrEqual(65536);
  expect(decode(row)).toMatchObject({
    kind: "observation",
    screenshot: base.screenshot,
    [transition && !full ? "visual_gap" : "image_gap"]: true,
    error: "safety",
    ...extras,
    errors_observed,
    diagnostics: [],
    dropped,
    raw_console: transition,
    tabs: [tab],
  });
});

test.each(["a missing run", "a gap"])("a pending claim and refusal stop on %s in the journal", (damage) => {
  const { db, writer, pending, refuse } = pendingPlan();
  if (damage === "a missing run")
    writer.exec("PRAGMA foreign_keys=OFF; UPDATE runs SET run_id='other' WHERE run_id='trial'");
  else writer.exec(`INSERT INTO run_events VALUES('trial',3,'{"kind":"finish"}')`);
  expect(() => pending.claim(["click"])).toThrow(/Interrupted report.*Never replay/);
  expect(refuse).toThrow(/Interrupted report.*Never replay/);
  if (damage === "a gap") expect(() => readRun(db, "trial")).toThrow(/Interrupted report/);
  else expect(readRun(db, "trial").map((e) => e.kind)).toEqual(["start"]);
});

test("a competing claim invalidates both a pending plan and its refusal", () => {
  const { root, db, writer, pending, refuse } = pendingPlan();
  const other = planBatch(writer, root, "trial", { data: [decision, batch], turn: "s2" });
  expect(other.claim(["click"])).toBe(true);
  expect(pending.claim(["click"])).toBe(false);
  expect(refuse).toThrow(/Batch no longer active.*Never replay/);
  expect(readRun(db, "trial").map((e) => e.kind)).toEqual(["start", "decision", "batch", "began"]);
});

test("interrupting the claim before dispatch rolls back the decision and batch", () => {
  const { db, pending, refuse } = pendingPlan();
  db.exec(`CREATE TEMP TRIGGER interrupt BEFORE INSERT ON main.run_events
    WHEN json_extract(new.event,'$.kind')='began' BEGIN
      SELECT RAISE(ABORT, 'Interrupted claim');
    END`);
  expect(() => pending.claim(["click"])).toThrow(/Interrupted claim/);
  expect(refuse).toThrow(/Interrupted claim/);
  expect(readRun(db, "trial").map((e) => e.kind)).toEqual(["start"]);
});

test("a free-form source cannot turn a different implementation result into the requirement", async () => {
  const { root, db } = workspace();
  const append = (value: unknown) => report(["trial", "--record", JSON.stringify(value)], "", root);
  const criteria = ["Limit 5"];
  await append({ ...start, criteria, cases: [{ ...order, criteria }] });
  await append({ ...decision, expected: "Limit 10" });
  expect(readRun(db, "trial").at(-1)).toMatchObject({ rule: "Gap" });
});
test("ticket PASS needs a decisive screenshot on the target Page, still available at review", async () => {
  const { root, db } = workspace();
  const append = (value: unknown) => report(["trial", "--record", JSON.stringify(value)], "", root);
  await append({
    ...start,
    cases: [
      {
        ...order,
        expectation: {
          origin: "user",
          expected: decision.expected,
          source: decision.source,
          obligations: [],
        },
      },
    ],
  });
  const id = await append([decision, batch]);
  const live = prepareBatch(db, root, id);
  expect(live.claim(["check"])).toBe(true);
  const path = shot(root);
  live.observe(result(path));
  await append(assess(id));
  const document = await report(["trial"], "", root);
  expect(document).toContain("Ticket verdict PASS");
  expect(await report(["trial"], "", root)).toEqual(document);
  expect(completedCases(db, "trial", root)).toEqual(["C1"]);
  control(root);
  expect(() => exportSpec(["spec", "trial"], root)).toThrow(/steps/);
  writeFileSync(join(root, path), "not PNG");
  const damaged = await report(["trial", "--finish"], "", root);
  expect(damaged).toContain("Ticket verdict BLOCKED");
  expect(damaged).toContain("A recorded screenshot is unavailable or changed.");
  expect(completedCases(db, "trial", root)).toEqual([]);
  allowUnrecorded(db);
  await expect(append({ ...decision, attempt: 2 })).rejects.toThrow(/closed/);
});

test.each(["missing", "damaged", "unsafe", "oversized", "stop-", "tab-"])(
  "a screenshot Gap at observation (%s) keeps the failed Attempt unresolved after repair",
  async (problem) => {
    const t = retries();
    const id = t.append([decision, batch]).batch;
    const pending = prepareBatch(t.db, t.root, id);
    expect(pending.claim(["check"])).toBe(true);
    const name = problem.endsWith("-") ? `${problem}picture` : "proof";
    const path = problem === "missing" ? ".dokimos/runs/trial/proof.png" : shot(t.root, "trial", name);
    const file = join(t.root, path);
    if (problem === "damaged") writeFileSync(file, "not an image");
    if (problem === "unsafe") chmodSync(file, 0o644);
    if (problem === "oversized") truncateSync(file, 64 * 1024 * 1024 + 1);
    pending.observe(result(path, { ok: false, check_failed: true, steps_completed: 0 }));
    shot(t.root, "trial", name);
    chmodSync(file, 0o600);
    t.append({ ...assess(id), conclusion: "contradiction" });
    expect(t.grade().results[0]?.verdict).toBe("BLOCKED");
    t.check(2);
    const document = await report(["trial"], "", t.root);
    expect(document).toContain("Ticket verdict BLOCKED");
    expect(document).toContain(path);
    expect(document).toContain("Gap. The screenshot");
    expect(document).not.toContain("transition screenshots");
  },
);

test("summary-only finish publishes the complete report and preserves the full grade", async () => {
  const { root, db } = workspace();
  startRun(db, "trial", start, root);
  await expect(report(["trial", "--summary-only"], "", root)).rejects.toThrow(/Use report/);
  await expect(report(["trial", "--finish", "--summary-only", "extra"], "", root)).rejects.toThrow(
    /Use report/,
  );
  const summary = JSON.parse(await report(["trial", "--finish", "--summary-only"], "", root));
  const path = ".dokimos/runs/trial/report.md";
  expect(summary).toMatchObject({ command: "test", verdict: "BLOCKED", path, published: true });
  expect(summary.label).toContain("Ticket verdict BLOCKED");
  const saved = readFileSync(join(root, path), "utf8");
  const ordinary = await report(["trial", "--finish"], "", root);
  expect(ordinary).toContain(summary.label);
  expect(saved).toContain(ordinary);
  expect(readFileSync(join(root, path), "utf8")).toEqual(saved);
  expect(readRun(db, "trial").map((e) => e.kind)).toEqual(["start", "finish"]);
});

test("failed publication keeps the run closed and allows regeneration without replay", async () => {
  const { root, db } = workspace();
  startRun(db, "trial", start, root);
  const folder = join(root, ".dokimos/runs/trial");
  mkdirSync(folder, { recursive: true, mode: 0o700 });
  const fd = openSync(folder, "r");
  try {
    flock(fd, { nonblocking: true });
    await expect(report(["trial", "--finish"], "", root)).rejects.toThrow(
      /trial is already closed.*[.]dokimos\/runs\/trial\/report.md.*report trial.*Do not repeat browser steps/,
    );
  } finally {
    closeSync(fd);
  }
  allowUnrecorded(db);
  const events = readRun(db, "trial");
  expect(events.map((e) => e.kind)).toEqual(["start", "finish"]);
  const text = await report(["trial"], "", root);
  expect(text).toContain("Run finished");
  const current = runLedger(root);
  try {
    await expect(report(["trial"], "", root)).rejects.toThrow(/in progress/);
  } finally {
    current.close();
  }
  expect(await report(["trial"], "", root)).toBe(text);
  expect(readFileSync(join(folder, "report.md"), "utf8")).toContain(text);
  expect(readRun(db, "trial")).toEqual(events);
});

test("a deferred commit failure leaves the preview intact and the run open", async () => {
  const { root, db } = workspace();
  startRun(db, "trial", start, root);
  await report(["trial"], "", root);
  const path = join(root, ".dokimos/runs/trial/report.md");
  const before = readFileSync(path, "utf8");
  const fault = (workspace: string) => {
    const ledger = runLedger(workspace);
    ledger.db.exec(`
      CREATE TEMP TABLE parent (id INTEGER PRIMARY KEY);
      CREATE TEMP TABLE child (id INTEGER REFERENCES parent(id) DEFERRABLE INITIALLY DEFERRED);
      CREATE TEMP TRIGGER fail_commit AFTER INSERT ON main.run_events BEGIN
        INSERT INTO child VALUES (1);
      END;`);
    return ledger;
  };
  await expect(report(["trial", "--record", '{"kind":"refresh-jira"}'], "", root, fault)).rejects.toThrow(
    /FOREIGN KEY/,
  );
  await expect(report(["trial", "--finish"], "", root, fault)).rejects.toThrow(/FOREIGN KEY/);
  expect(readFileSync(path, "utf8")).toBe(before);
  expect(readRun(db, "trial").map((e) => e.kind)).toEqual(["start"]);
  expect(() => allowUnrecorded(db)).toThrow(/active/);
});

import { evaluateRun, nextCheck, recordSession } from "../src/store/report.ts";

const markers = {
  account: ["#who", "Account"],
  role: ["#role", "Viewer"],
  context: { scope: ["#where", "Agency"] },
  ready: ["h1", "Items"],
  route: "/items",
};
const sample = {
  ...decision,
  conditions: "Same feed",
  checkpoint: "Expected status",
  live: markers,
  revision: "abc",
  intermittent: {
    frequency: "1/2",
    trigger: "Refresh",
    impact: "Wrong status",
    independence: "Distinct item",
    threshold: 2,
    rationale: "Two items",
    generation: ["#cycle", "3"],
    samples: ["3", "run-B"],
    revision: "#revision",
    target: "css:#status",
    value: "text=Ready",
  },
};

import { act } from "../src/core/models.ts";

test.each([
  [undefined, true, "PASS", "test"],
  [undefined, false, "BLOCKED", "test"],
  [false, false, "PASS", "test"],
  [false, false, "PASS", "bug-hunt"],
])(
  "independent samples reach the declared threshold before grading, visual %s and opened %s, %s on %s",
  (visual, viewed, verdict, command) => {
    const { db, root } = workspace();
    startRun(db, "trial", { ...start, command, cases: [{ ...order, intent: "REPRODUCE" }] }, root);
    const append = (data: unknown) => record(db, "trial", data, { workspace: root });
    const plan = { ...sample, intermittent: { ...sample.intermittent, visual } };
    expect(() => append({ ...plan, intermittent: { ...plan.intermittent, samples: ["3", "3"] } })).toThrow(
      /independent generation/,
    );
    const id = append([plan, { ...batch, snapshot_id: "s3" }]).batch;
    const cmd = v.parse(act, { steps: [{ op: "check", target: "css:#status", value: "text=Ready" }] });
    const trial = prepareBatch(db, root, id);
    trial.claim(["check"], cmd);
    const first = shot(root);
    trial.observe(result(first), { generation: 3, live_checked: true });
    const second = nextCheck(db, root, id);
    expect(second?.decision).toMatchObject({
      attempt: 2,
      conditions: "Same feed",
      checkpoint: "Expected status",
    });
    if (!second) return;
    second.claim(["check"], cmd);
    second.observe(result(shot(root, "trial", "step2")), { sample_id: "run-B", live_checked: true });
    expect(nextCheck(db, root, second.batch.batch)).toBeUndefined();
    append({ ...assess(second.batch.batch), attempt: 2, viewed });
    expect(evaluateRun(db, "trial", root).results[0]?.verdict).toBe(verdict);
    if (viewed) {
      writeFileSync(join(root, first), readFileSync(join(root, white(root, "trial"))));
      expect(evaluateRun(db, "trial", root).results[0]?.verdict).toBe("BLOCKED");
      expect(evidenceSource(db, root).read(second.batch.batch)).toMatchObject({
        verdict: "BLOCKED",
        digest: "",
      });
    }
  },
);

test("a Start Check between two related entries strands neither a series nor a fault", () => {
  const { db, root } = workspace();
  startRun(db, "trial", { ...start, cases: [{ ...order, intent: "REPRODUCE" }] }, root);
  const append = (data: unknown) => record(db, "trial", data, { workspace: root });
  append(sample);
  const seen = { details: [], dropped: 0, raw: false, dialogs: [], tabs: [] };
  const check = {
    path: "/",
    fields: [{ name: "role" as const, marker: ["#role", "Viewer"] as [string, string] }],
  };
  recordSession(db, "trial", check, [], result(""), seen);
  expect(append({ ...batch, snapshot_id: "s3" }).batch).toBeTruthy();
  const fault = { kind: "fault", case: "C1", attempt: 1, basis: "browser interrupted", cause: "renderer" };
  append({ ...fault, category: "unknown" });
  recordSession(db, "trial", check, [], result(""), seen);
  append({ ...fault, category: "automation", independent_evidence: "Browser log" });
});
test("only an Attempt that ran entirely after a matching Start Check earns a verdict", () => {
  const { db, root } = workspace();
  startRun(db, "trial", start, root);
  const append = (data: unknown) => record(db, "trial", data, { workspace: root });
  const seen = { details: [], dropped: 0, raw: false, dialogs: [], tabs: [] };
  const check = {
    path: "/",
    fields: [{ name: "role" as const, marker: ["#role", "Viewer"] as [string, string] }],
  };
  const compared = (missing: string[], more = {}) =>
    recordSession(db, "trial", check, missing, result("", more), seen);
  const step = (attempt: number, fresh = true) => {
    const next = { ...batch, attempt };
    const id = append(fresh ? [{ ...decision, attempt }, next] : next).batch;
    const current = prepareBatch(db, root, id);
    current.claim(["check"]);
    current.observe(result(shot(root)));
    return id;
  };
  const verdict = (attempt: number, id: string) => {
    append({ ...assess(id), attempt });
    return evaluateRun(db, "trial", root).results[0]?.verdict;
  };
  compared(["role"]);
  expect(verdict(1, step(1))).toBe("BLOCKED");
  compared([], { ok: false, error: "Start page unavailable" });
  expect(verdict(2, step(2))).toBe("BLOCKED");
  step(3);
  compared([]);
  expect(verdict(3, step(3, false))).toBe("BLOCKED");
  expect(verdict(4, step(4))).toBe("PASS");
});

function reopen(item: string, entry: number) {
  return {
    kind: "review",
    item,
    source: "correction",
    reference: `trial:${entry}`,
    evidence: "Recheck the answer",
  };
}
test("a correction reopens exactly one requirement and requires a fresh dependent decision", () => {
  const { db, root } = workspace();
  startRun(db, "trial", { ...start, gaps: ["Viewer policy"], requirements: { g1: "C1" } }, root);
  const append = (data: unknown) => record(db, "trial", data, { workspace: root });
  const answer = {
    kind: "review",
    item: "g1",
    source: "user",
    evidence: "Allowed",
    reference: "Use this role",
  };
  append(answer);
  append(decision);
  const amend = reopen(answer.item, 2);
  expect(() => append({ ...amend, reference: "trial:3" })).toThrow(/reference/);
  const correction = append(amend);
  expect(() => append(batch)).toThrow(/reopened/);
  append({ ...answer, after: correction.entry });
  expect(() => append(batch)).toThrow(/decision/);
  expect(
    append([
      { ...decision, attempt: 2 },
      { ...batch, attempt: 2 },
    ]).batch,
  ).toBeTruthy();
});
test("correcting a requirement invalidates only its case until a fresh Attempt passes", async () => {
  const { db, root } = workspace();
  const cases = [order, { ...order, id: "C2" }];
  const questions = ["Viewer policy?"];
  startRun(
    db,
    "trial",
    { ...start, cases, selected: ["C1", "C2"], questions, requirements: { q1: "C1" } },
    root,
  );
  const append = (data: unknown) => record(db, "trial", data, { workspace: root });
  const check = (id: string, attempt: number) => {
    const key = { case: id, attempt };
    const receipt = append([
      { ...decision, ...key },
      { ...batch, ...key, record: id },
    ]);
    const view = prepareBatch(db, root, receipt.batch);
    view.claim(["check"]);
    view.observe(result(shot(root, "trial", `${id}-${attempt}`)));
    append({ ...assess(receipt.batch), ...key });
  };
  const answer = {
    kind: "review",
    item: "q1",
    source: "user",
    reference: "Use Viewer",
    evidence: "Allowed",
    resolved: questions,
  };
  const first = append(answer);
  check("C1", 1);
  check("C2", 1);
  expect(completedCases(db, "trial", root)).toEqual(["C1", "C2"]);
  const changed = append(reopen(answer.item, first.entry));
  expect(completedCases(db, "trial", root)).toEqual(["C2"]);
  const reopened = await report(["trial"], "", root);
  expect(reopened).toContain('"q1":"Viewer policy?"');
  expect(reopened).toContain("Ticket verdict BLOCKED");
  append({ ...answer, after: changed.entry });
  const answered = evaluateRun(db, "trial", root);
  expect(answered.review.unresolved).toEqual([]);
  expect(answered.results.map((r) => r.verdict)).toEqual(["BLOCKED", "PASS"]);
  check("C1", 2);
  const latest = evaluateRun(db, "trial", root);
  expect(latest.results.map((r) => [...r.assessed.values()])).toEqual([["BLOCKED", "PASS"], ["PASS"]]);
  expect(await report(["trial"], "", root)).toContain("Ticket verdict PASS");
});
test("an opening review needs a passing observation, exact batch and actual result", () => {
  const { db, root } = workspace();
  startRun(db, "trial", { ...start, gaps: ["Visible?"], observations: { g1: "C1" } }, root);
  const append = (data: unknown) => record(db, "trial", data, { workspace: root });
  const id = append([decision, batch]).batch,
    view = prepareBatch(db, root, id);
  view.claim(["check"]);
  const path = shot(root);
  view.observe(result(path));
  append(assess(id));
  const answer = {
    kind: "review",
    source: "observation",
    item: "g1",
    resolved: ["Visible?"],
    reference: id,
    evidence: "Submit visible",
  };
  expect(() => append({ ...answer, evidence: "Other" })).toThrow(/exact/);
  const first = append(answer);
  const change = decode(reopen(answer.item, first.entry));
  if (change.kind !== "review") throw new Error();
  const state = active(readRun(db, "trial").map(decode), "trial");
  review("trial", state, change, {
    rule: () => false,
    read: () => {
      throw new Error("Correcting a previous answer must not read its proof.");
    },
  });
  const correction = append(change);
  expect(completedCases(db, "trial", root)).toEqual(["C1"]);
  const revised = { ...answer, after: correction.entry };
  writeFileSync(join(root, path), "damaged");
  expect(() => append(revised)).toThrow(/passing observation/);
  shot(root);
  append(revised);
  expect(evaluateRun(db, "trial", root).review.unresolved).toEqual([]);
});

import { evidenceSource } from "../src/store/report-evidence.ts";
import { finding } from "../src/surface/report/index.ts";

test("Finding records require the matching failed batch and recheck every original image", async () => {
  const { db, root } = workspace();
  const append = (data: unknown) => record(db, "trial", data, { workspace: root });
  startRun(db, "trial", start, root);
  const id = append([{ ...decision, conditions: "Viewer", checkpoint: "Form" }, batch]).batch;
  const item = prepareBatch(db, root, id);
  item.claim(["check"]);
  const path = shot(root);
  const anchor = control(root);
  item.observe(result(path, { ok: false, check_failed: true, steps_completed: 0 }), {
    journey: [captureStep({ op: "check", value: "visible" }, "/items", anchor)],
  });
  append({ ...assess(id), conclusion: "contradiction", actual: "Submit hidden" });
  const add = [
    "add",
    "--route",
    "/items",
    "--title",
    "Button",
    "--symptom",
    "Submit hidden",
    "--batch",
    id,
    "--trigger",
    "Load",
  ];
  const other = readFileSync(join(root, white(root, "trial")));
  writeFileSync(join(root, path), other);
  await expect(finding(add, "", root)).rejects.toThrow(/failure/);
  writeFileSync(join(root, path), png);
  const key = await finding(add, "", root);
  writeFileSync(join(root, path), other);
  expect(await finding(["show", key], "", root)).toContain("Evidence unavailable");
  await expect(finding(add, "", root)).rejects.toThrow(/failure/);
  writeFileSync(join(root, path), png);
  expect(await finding(add, "", root)).toEqual(key);
  expect(await finding(["list", "--route", "/items"], "", root)).toContain(`${key} OPEN`);
  expect(await finding(["show", key], "", root)).toContain("Submit hidden");
  const preview = exportSpec(["spec", key], root);
  expect(preview).toContain(`Finding ${key}`);
  expect(preview).toContain("toBeVisible()");
  writeFileSync(join(root, path), "gone");
  expect(() => exportSpec(["spec", key, "--overwrite"], root)).toThrow(/changed/);
  expect(await finding(["show", key], "", root)).toContain("Evidence unavailable");
  await expect(finding(add, "", root)).rejects.toThrow(/failure/);
});

test("prerequisite visits require a verified current example before issuing an ID", () => {
  const { root, db } = workspace();
  startRun(db, "trial", start, root);
  const visit = {
    number: 42,
    selector: "#number",
    example: 17,
    live: { ...markers, release: ["#rev", "abc"] },
  };
  expect(() =>
    record(
      db,
      "trial",
      [
        { ...decision, rule: "Prerequisite", expected: "Open /items/42" },
        { ...batch, visit },
      ],
      { workspace: root },
    ),
  ).toThrow(/visit|route/i);
});

import * as fc from "fast-check";

type Model = {
  attempt: number;
  locked: boolean;
  readOnly: boolean;
  revision: string;
  epoch: number;
  pass: boolean;
  seen: boolean;
  prior: boolean;
};
type Journal = ReturnType<typeof workspace> & { run: string; path: string };
const commands = ["deploy", "refuse", "read", "interrupt", "crash", "write", "unsafe"] as const;
type Action = (typeof commands)[number];
function modelStep(action: Action, m: Model, { db, root, run, path }: Journal) {
  const append = (input: unknown) => record(db, run, input, { workspace: root });
  if (action === "deploy") {
    m.prior = m.seen;
    m.revision = `v${++m.epoch}`;
    append({
      kind: "deployment",
      reason: "change",
      components: [
        {
          source: "user",
          component: "UI",
          revision: m.revision,
          observed_ms: Date.now(),
          environment: "https://app.test",
          correction: "",
        },
      ],
    });
    m.pass = false;
    return;
  }
  const attempt = ++m.attempt;
  const data = [
    { ...decision, attempt },
    { ...batch, attempt, revision: m.revision },
  ];
  if (m.locked) {
    expect(() => append(data)).toThrow(/locked/);
    return;
  }
  m.pass = false;
  const id = append(data).batch;
  const active = prepareBatch(db, root, id);
  const fail = result(path, { ok: false, steps_completed: 0 });
  if (action === "refuse") {
    active.refusal(fail, "preflight", ["click"]);
    return;
  }
  const write = action === "write" || action === "unsafe";
  if (write && (m.readOnly || m.prior)) {
    expect(() => active.claim(["click"])).toThrow(/read-only|deployment/);
    return;
  }
  expect(active.claim([write ? "click" : "check"])).toBe(true);
  if (write || action === "read") m.seen = true;
  if (action === "crash") {
    m.locked = true;
    return;
  }
  if (action === "interrupt" || action === "unsafe") {
    active.observe(fail);
    m.locked = write;
    m.readOnly = true;
    return;
  }
  active.observe(result(path));
  append({ ...assess(id), attempt });
  m.pass = true;
  m.readOnly = false;
}
test("random claim, rejection, crash, retry and deployment histories preserve locks and grades", async () => {
  const data = workspace();
  let index = 0;
  const step = fc.constantFrom(...commands).map(
    (action): fc.Command<Model, Journal> => ({
      check: () => true,
      run(m, j) {
        modelStep(action, m, j);
        expect(evaluateRun(j.db, j.run, j.root).results[0]?.verdict).toBe(m.pass ? "PASS" : "BLOCKED");
      },
      toString: () => action,
    }),
  );
  await fc.assert(
    fc.property(fc.commands([step], { maxCommands: 12, size: "large" }), (sequence) => {
      const run = `trial${++index}`,
        path = shot(data.root, run);
      startRun(
        data.db,
        run,
        { ...start, cases: [{ ...order, dependencies: ["UI"] }], unrecorded: { UI: "history unavailable" } },
        data.root,
      );
      const model = {
        attempt: 0,
        locked: false,
        readOnly: false,
        revision: "abc",
        epoch: 0,
        pass: false,
        seen: false,
        prior: false,
      };
      fc.modelRun(() => ({ model, real: { ...data, run, path } }), sequence);
    }),
    { numRuns: 25, seed: 547 },
  );
}, 15000);

test("a linked Finding stays OPEN until every affected Page passes one verification run, then reopens on regression", async () => {
  const { root, db } = workspace();
  const pages = ["/items", "/drafts"];
  const call = (...args: string[]) => finding(args, "", root);
  const common = ["--trigger", "Load", "--dependency", "Form"];
  let key = "";
  async function check(run: string, revision: string, failed: boolean) {
    writeFileSync(
      join(root, ".dokimos/config.toml"),
      `[app]\nbase_url="https://app.test"\nrevision="${revision}"\n`,
    );
    const cases = pages.map((page, index) => ({
      ...order,
      pages: [page],
      id: `C${index}`,
      intent: failed ? "CHECK BEHAVIOR" : "VERIFY FIX",
    }));
    startRun(db, run, { ...start, cases, pages, selected: cases.map((c) => c.id) }, root);
    const append = (data: unknown) => record(db, run, data, { workspace: root });
    for (const [i, route] of pages.entries()) {
      const c = `C${i}`;
      const id = append([
        {
          ...decision,
          case: c,
          checkpoint: "Form",
          source: !failed && !i ? "User confirmed this run" : decision.source,
          conditions: "Viewer",
          ...(!failed && {
            deployment_fix: "form-change",
            deployment: {
              component: "web",
              revision,
              environment: "https://app.test",
              observed_ms: Date.now(),
              source: "user",
              correction: "form-change",
            },
          }),
        },
        { ...batch, case: c, revision },
      ]).batch;
      const current = prepareBatch(db, root, id);
      current.claim(["check"]);
      current.observe(result(shot(root, run, c), { matched_route: route }));
      append({
        ...assess(id),
        case: c,
        actual: failed ? "Hidden" : "Submit visible",
        conclusion: failed ? "contradiction" : "match",
        finding: key,
        match_basis: "Shared form",
      });
      if (failed) {
        const saved = await call(
          "add",
          "--title",
          "Form",
          "--route",
          route,
          "--symptom",
          "Hidden",
          "--batch",
          id,
          ...common,
        );
        if (key) expect(saved).toBe(key);
        else expect(saved).toMatch(/^[0-9a-f]{16}$/);
        key = saved;
      } else {
        let proof = await call("verify", key, "--run", run, ...common);
        if (!i) {
          expect(proof).toContain("Covered 0/2");
          const consent = proof.match(/requirements.allow ([0-9a-f]{64})/)?.[1];
          expect(consent, proof).toBeTruthy();
          const dir = join(root, ".local/share/dokimos");
          mkdirSync(dir, { recursive: true, mode: 0o700 });
          writeFileSync(join(dir, "requirements.allow"), String(consent), { mode: 0o600 });
          proof = await call("verify", key, "--run", run, ...common);
        }
        expect(proof).toContain(i === 0 ? "OPEN" : "VERIFIED FIXED");
        expect(proof).toContain(`Covered ${i + 1}/2`);
      }
    }
  }
  await check("old", "a", true);
  await check("new", "b", false);
  await check("regression", "c", true);
  expect(await call("show", key)).toContain("OPEN → VERIFIED FIXED → REOPENED");
});

test("a shared setting is required and may not be replaced with an ordinary user assertion", () => {
  const { db, root } = workspace();
  startRun(db, "trial", { ...start, cases: [{ ...order, shared: ["taxRule"] }] }, root);
  const append = (data: unknown) => record(db, "trial", data, { workspace: root });
  expect(() => append([decision, batch])).toThrow(/shared/i);
  expect(readRun(db, "trial")).toHaveLength(1);
});
test("reject unsafe passive API and accessibility scopes before admission", () => {
  const { db, root } = workspace();
  const begin = (overrides: object) =>
    startRun(db, "trial", { ...start, cases: [{ ...order, ...overrides }] }, root);
  expect(() => begin({ api: { method: "POST", path: "/login", status: 200 } })).toThrow(/public API path/);
  expect(() => begin({ accessibility: { region: "iframe[id]" } })).toThrow(/accessibility region/);
});
function white(root: string, run: string, width = 1) {
  const image = new PNG({ width, height: 1 });
  image.data.fill(255);
  const path = shot(root, run, "next");
  writeFileSync(join(root, path), PNG.sync.write(image));
  return path;
}
test("an assessment from the wrong Page stays BLOCKED, and transitions require two separate images", () => {
  const { db, root } = workspace();
  for (const [run, route, separate] of [
    ["wrong", "/other", true],
    ["same", "/items", false],
    ["proper", "/items", true],
  ] as const) {
    startRun(db, run, { ...start, cases: [{ ...order, transition: true }] }, root);
    const append = (data: unknown) => record(db, run, data, { workspace: root });
    const id = append([decision, batch]).batch,
      first = prepareBatch(db, root, id);
    first.claim(["check"]);
    first.observe(result(shot(root, run)));
    const second = append(batch).batch,
      after = prepareBatch(db, root, second);
    after.claim(["click"]);
    after.observe(result(separate ? white(root, run) : shot(root, run), { matched_route: route }));
    append(assess(second));
    expect(evaluateRun(db, run, root).results[0]?.verdict).toBe(run === "proper" ? "PASS" : "BLOCKED");
  }
});
test("one uncertain classification can be corrected, automation faults leave other cases available", () => {
  const { db, root } = workspace();
  const cases = ["a", "b", "c", "d", "e"].map((id) => ({
    ...order,
    id,
    pages: id === "e" ? ["/other"] : ["/items"],
  }));
  startRun(
    db,
    "errors",
    { ...start, cases, pages: ["/items", "/other"], selected: cases.map((c) => c.id) },
    root,
  );
  const append = (data: unknown) => record(db, "errors", data, { workspace: root });
  const fault = { kind: "fault", attempt: 1, basis: "browser interrupted", cause: "renderer" };
  for (const item of cases.slice(0, 3)) {
    append({ ...decision, case: item.id });
    append({ ...fault, case: item.id, category: "unknown" });
    expect(() => append({ ...decision, case: item.id, attempt: 2 })).toThrow(/unknown/i);
    append({ ...fault, case: item.id, category: "automation", independent_evidence: "Browser log" });
  }
  append({ ...decision, case: "d" });
  append({ ...fault, case: "d", category: "unknown" });
  expect(() => append({ ...decision, case: "e" })).not.toThrow();
  append({ ...fault, case: "e", category: "safety" });
  expect(() => append({ ...decision, case: "e", attempt: 2 })).toThrow(/safety/i);
});

test("a safety stop after dispatch closes admission before any further decision", () => {
  const { db, root } = workspace();
  startRun(db, "trial", start, root);
  const append = (data: unknown) => record(db, "trial", data, { workspace: root });
  const live = prepareBatch(db, root, append([decision, batch]).batch);
  live.claim(["click"]);
  live.observe(result(shot(root), { ok: false, error: "raw private error" }), { safety: true });
  expect(JSON.stringify(readRun(db, "trial"))).not.toContain("raw private error");
  expect(() => append({ ...decision, attempt: 2 })).toThrow(/safety/i);
});
test("old inference is readable but cannot authorize a new run or submission", () => {
  const { db, root } = workspace();
  const inferred = { ...decision, rule: "Ticket + Code", source: "Ticket + Code ABC-1" };
  const old = { ...start, jira: { inferred: { C1: [inferred.expected, inferred.source] } } };
  expect(() => startRun(db, "trial", old, root)).toThrow(/historical/i);
  startRun(db, "trial", start, root);
  const append = (data: unknown) => record(db, "trial", data, { workspace: root });
  expect(() => append([inferred, batch])).toThrow(/historical/i);
  expect(() =>
    append({
      ...batch,
      navigation: {
        path: "/items",
        target: "Tab",
        op: "click",
        code: { file: "page.ts", line: 1, text: "show()" },
      },
    }),
  ).toThrow(/historical/i);
  expect(readRun(db, "trial")).toHaveLength(1);
  const history = workspace();
  importRun(history.db, "past", [old, inferred]);
  expect(readRun(history.db, "past")[1]).toMatchObject({ rule: "Ticket + Code" });
});
test("every batch in a recovery attempt stays read-only even after its first clean check", () => {
  const { root, db } = workspace();
  startRun(db, "trial", start, root);
  const append = (data: unknown) => record(db, "trial", data, { workspace: root });
  const id = append([decision, batch]).batch,
    failed = prepareBatch(db, root, id);
  failed.claim(["check"]);
  failed.observe(result(shot(root), { ok: false, steps_completed: 0 }));
  const next = { ...batch, attempt: 2 };
  const retry = prepareBatch(db, root, append([{ ...decision, attempt: 2 }, next]).batch);
  retry.claim(["check"]);
  retry.observe(result(shot(root, "trial", "read")));
  const risky = prepareBatch(db, root, append(next).batch);
  expect(() => risky.claim(["click"])).toThrow(/read-only/);
  const fresh = prepareBatch(
    db,
    root,
    append([
      { ...decision, attempt: 3 },
      { ...batch, attempt: 3 },
    ]).batch,
  );
  expect(fresh.claim(["click"])).toBe(true);
});
test.each([
  ["unsent", "halted"],
  ["cropped", "cropped"],
] as const)("a final batch stopped as %s earns no verdict and leaves its record usable", (halted, error) => {
  const { db, root } = workspace();
  startRun(db, "trial", start, root);
  const append = (data: unknown) => record(db, "trial", data, { workspace: root });
  const id = append([decision, batch]).batch,
    stopped = prepareBatch(db, root, id);
  stopped.claim(["click", "check"]);
  stopped.observe(result(shot(root), { ok: false, halted }));
  expect(readRun(db, "trial").at(-1)).toMatchObject({ error });
  append(assess(id));
  expect(completedCases(db, "trial", root)).toEqual([]);
  expect(() =>
    append([
      { ...decision, attempt: 2 },
      { ...batch, attempt: 2 },
    ]),
  ).not.toThrow();
});
test.each([
  [1, true],
  [2, false],
])("a click stopped with %i steps completed counts as a write only if it ran", (steps_completed, allowed) => {
  const { db, root } = workspace();
  startRun(db, "trial", start, root);
  const append = (data: unknown) => record(db, "trial", data, { workspace: root });
  const stopped = prepareBatch(db, root, append([decision, batch]).batch);
  stopped.claim(["check", "click", "check"]);
  stopped.observe(result(shot(root), { ok: false, halted: "unsent", steps_completed }));
  const id = append([
    { ...decision, attempt: 2 },
    { ...batch, attempt: 2, revision: "def", revision_source: "user" },
  ]).batch;
  const claim = () => prepareBatch(db, root, id).claim(["click"]);
  if (allowed) expect(claim()).toBe(true);
  else expect(claim).toThrow(/deployment changed/);
});
test.each([
  [{ background_incomplete: 2, background_failed: 1 }, false, []],
  [{ background_incomplete: 1 }, true, []],
  [{ graphql_incomplete: 1, incomplete_pending: 1 }, false, []],
  [{ incomplete_requests: 1 }, false, []],
  [{ dialog_expected: 1, tab_closed: 1, popup_blob_seen: 1, unassigned_tab_closed: 1 }, false, ["C1"]],
  [{ dialog_missing: 1 }, false, []],
  [{ popup: 1 }, false, []],
])("activity %o with GraphQL required %s decides the case", (extra, graphql_required, passed) => {
  const { db, root } = workspace();
  startRun(db, "trial", start, root);
  const append = (data: unknown) => record(db, "trial", data, { workspace: root });
  const id = append([decision, { ...batch, graphql_required }]).batch,
    current = prepareBatch(db, root, id);
  current.claim(["check"]);
  current.observe(result(shot(root), { evidence: { ...counts, ...extra } }));
  append(assess(id));
  expect(completedCases(db, "trial", root)).toEqual(passed);
});
test.each([
  ["check", {}, false, {}, ["C1"]],
  ["check", {}, undefined, {}, ["C1"]],
  ["wait", {}, false, {}, []],
  ["wait", {}, true, {}, ["C1"]],
  ["check", { visual: true }, false, {}, []],
  ["check", { visual: true }, true, {}, ["C1"]],
  ["check", { visual: true }, true, { covered: "proof" }, []],
  ["check", { visual: true }, true, { covered: "frame" }, ["C1"]],
  ["check", {}, false, { covered: "proof" }, ["C1"]],
  ["wait", {}, true, { covered: "proof" }, []],
  ["check click", {}, false, {}, []],
  ["check wait", {}, false, {}, ["C1"]],
  ["click check", {}, false, {}, ["C1"]],
] as const)(
  "a final %s with case %o and picture opened %s, covered %o",
  (op, extra, viewed, seen, passed) => {
    const { db, root } = workspace();
    startRun(db, "trial", { ...start, cases: [{ ...order, ...extra }] }, root);
    const append = (data: unknown) => record(db, "trial", data, { workspace: root });
    const id = append([decision, batch]).batch,
      current = prepareBatch(db, root, id);
    const ops = op.split(" ");
    current.claim(ops);
    current.observe(result(shot(root), { ...seen, steps_completed: ops.length }));
    append({ ...assess(id), viewed });
    expect(completedCases(db, "trial", root)).toEqual(passed);
  },
);
test.each([
  ["check", false, {}, {}, ["C1"]],
  ["wait", false, {}, {}, []],
  ["wait", true, {}, {}, ["C1"]],
  ["check", true, { visual: true }, {}, ["C1"]],
  ["check", true, { visual: true }, { covered: "proof" }, []],
] as const)(
  "a before-and-after case starting with a %s and pictures opened %s, %o, first picture %o",
  (op, viewed, extra, seen, passed) => {
    const { db, root } = workspace();
    startRun(db, "trial", { ...start, cases: [{ ...order, transition: true, ...extra }] }, root);
    const append = (data: unknown) => record(db, "trial", data, { workspace: root });
    const first = prepareBatch(db, root, append([decision, batch]).batch);
    first.claim([op]);
    first.observe(result(shot(root), seen));
    const id = append(batch).batch,
      last = prepareBatch(db, root, id);
    last.claim(["check"]);
    last.observe(result(white(root, "trial")));
    append({ ...assess(id), viewed });
    expect(completedCases(db, "trial", root)).toEqual(passed);
  },
);
test("historical pictures without a digest cannot earn a verdict", () => {
  const { db, root } = workspace();
  startRun(db, "trial", start, root);
  const append = (data: unknown) => record(db, "trial", data, { workspace: root });
  const id = append([decision, batch]).batch,
    current = prepareBatch(db, root, id);
  current.claim(["wait"]);
  current.observe(result(shot(root)));
  append({ ...assess(id), viewed: false });
  expect(completedCases(db, "trial", root)).toEqual([]);
  const copy = workspace();
  shot(copy.root);
  const previous = shot(copy.root, "trial", "previous");
  const older = readRun(db, "trial").map(({ viewed, screenshot_sha256, ...entry }) =>
    entry.kind === "observation" ? { ...entry, last_clean: [id, previous] } : entry,
  );
  importRun(copy.db, "trial", older);
  const history = evidenceSource(copy.db, copy.root);
  const original = history.read(id);
  expect(original?.verdict).toBe("BLOCKED");
  expect(completedCases(copy.db, "trial", copy.root)).toEqual([]);
  writeFileSync(join(copy.root, previous), "missing previous sample");
  expect(history.read(id)).toMatchObject({ verdict: "BLOCKED", digest: "" });
  writeFileSync(join(copy.root, previous), png);
  expect(history.read(id)).toEqual(original);
  expect(readRun(copy.db, "trial").slice(0, -1)).toEqual(older);
});
test("never credit an attempt with missing observations, even after a successful second batch", () => {
  const { db, root } = workspace();
  startRun(db, "trial", start, root);
  const append = (data: unknown) => record(db, "trial", data, { workspace: root });
  append([decision, batch]);
  const id = append(batch).batch,
    current = prepareBatch(db, root, id);
  current.claim(["check"]);
  current.observe(result(shot(root)));
  append(assess(id));
  expect(completedCases(db, "trial", root)).toEqual([]);
});
test("mid-run component versions retain only rechecked conditions and reject replayed writes", () => {
  const { db, root } = workspace();
  startRun(db, "trial", { ...start, cases: [{ ...order, dependencies: ["UI", "API"] }] }, root);
  const append = (data: unknown) => record(db, "trial", data, { workspace: root });
  const deploy = (api: string) => {
    const now = Date.now();
    const component = (name: string, revision: string) => ({
      component: name,
      revision,
      observed_ms: now,
      environment: "https://app.test",
      source: "user",
      correction: "",
    });
    append({
      kind: "deployment",
      reason: "change",
      components: [component("UI", "abc"), component("API", api)],
      checked: { C1: { observed_ms: now, source: "user", conditions: "Viewer" } },
    });
  };
  deploy("one");
  const id = append([{ ...decision, conditions: "Viewer" }, batch]).batch,
    live = prepareBatch(db, root, id);
  live.claim(["click"]);
  live.observe(result(shot(root)));
  append(assess(id));
  deploy("one");
  expect(completedCases(db, "trial", root)).toEqual(["C1"]);
  deploy("two");
  expect(completedCases(db, "trial", root)).toEqual([]);
  const repeated = append([
    { ...decision, attempt: 2 },
    { ...batch, attempt: 2 },
  ]).batch;
  expect(() => prepareBatch(db, root, repeated).claim(["click"])).toThrow(/replay/);
});

test("reset counts are recorded once and an explanation resolves only the reported background activity", () => {
  const { root, db } = workspace();
  startRun(db, "trial", start, root);
  const append = (data: unknown) => record(db, "trial", data, { workspace: root });
  const seen = {
    kind: "review",
    reset_id: "a".repeat(16),
    counts: { unassigned_http: 1 },
    evidence: "Confirmed unrelated page refresh",
  };
  append(seen);
  expect(evaluateRun(db, "trial", root).review.pending.size).toBe(0);
  expect(() => append(seen)).toThrow(/already/);
  append({ ...seen, reset_id: "b".repeat(16), evidence: "" });
  expect(evaluateRun(db, "trial", root).review.pending.size).toBe(1);
});
test("a user can accept a prerequisite startup notice but cannot erase case activity", () => {
  const { root, db } = workspace();
  startRun(db, "trial", start, root);
  const append = (data: unknown) => record(db, "trial", data, { workspace: root });
  for (const attempt of [1, 2]) {
    const setup = attempt === 1;
    const id = append([
      { ...decision, attempt, rule: setup ? "Prerequisite" : "Current" },
      { ...batch, attempt },
    ]).batch;
    const current = prepareBatch(db, root, id);
    current.claim([setup ? "goto" : "check"]);
    current.observe(result(shot(root), { evidence: { ...counts, console: 1 } }));
    const resolved = [`console in ${id}`];
    const item = {
      kind: "review",
      resolved,
      source: "user",
      reference: "Recognized",
      evidence: "Opening message",
    };
    if (setup) {
      append(item);
      continue;
    }
    expect(() => append(item)).toThrow(/opening/);
    expect(() => append({ kind: "review", acknowledged: resolved })).toThrow(/evidence/);
    append({ kind: "review", acknowledged: resolved, evidence: "Investigating" });
    append({ ...assess(id), attempt });
    expect(completedCases(db, "trial", root)).toEqual([]);
  }
});

test("reports link each criterion and Page to selected cases and name uncovered work", async () => {
  const { db, root } = workspace();
  startRun(
    db,
    "trial",
    {
      ...start,
      pages: ["/items", "/missing"],
      criteria: ["Submit visible", "Save"],
      gaps: ["No route hint"],
      advisories: { g1: "mapping" },
    },
    root,
  );
  const doc = await report(["trial"], "", root);
  expect(doc).toContain("Ticket verdict BLOCKED");
  expect(doc).toContain('"Submit visible":["C1"]');
  expect(doc).toContain("/missing uncovered");
  expect(doc).toContain("No route hint");
});

import { verifyChecks } from "../src/store/report.ts";

test("grouped row checks bind exact selectors to independent cases and issue a separate receipt for each", () => {
  const { root, db } = workspace();
  const row = "s7:e4";
  const cases = ["Paid", "Save available"].map((expected, i) => ({
    ...order,
    protected: true,
    id: `C${i + 1}`,
    criteria: [expected],
  }));
  startRun(
    db,
    "trial",
    {
      ...start,
      cases,
      gaps: ["Map incomplete"],
      advisories: { g1: "mapping" },
      criteria: cases.flatMap((c) => c.criteria),
      selected: ["C1", "C2"],
    },
    root,
  );
  const append = (data: unknown) => record(db, "trial", data, { workspace: root });
  const live = {
    ...markers,
    release: ["#build", "abc"],
    state: ["#state", "Ready"],
    identity: ["#identity", "Sample"],
  };
  append({ ...decision, expected: "Paid", live });
  const items = cases.map((c, i) => ({
    case: c.id,
    attempt: 1,
    expected: c.criteria[0],
    target: i ? "css:#save" : "css:#status",
    value: i ? "enabled" : "text=Paid",
    authorized: true,
    independent: true,
  }));
  const id = append({
    kind: "checks",
    batch: { case: "C1", attempt: 1, revision: "abc", record: "sample", snapshot_id: "s7", row },
    items,
  }).batch;
  const p = prepareBatch(db, root, id),
    steps = items.map((i) => ({ op: "check", target: i.target, value: i.value, scope: row }));
  const cmd = v.parse(act, { steps, snapshot_id: "s7", screenshot: true });
  expect(() => verifyChecks(p.batch, { ...cmd, steps: cmd.steps.toReversed() })).toThrow();
  verifyChecks(p.batch, cmd);
  p.claim(["check"]);
  p.observe(result(shot(root)), { live_checked: true });
  const next = nextCheck(db, root, id);
  expect(next?.decision.case).toBe("C2");
  if (!next) return;
  next.claim(["check"]);
  next.observe(result(shot(root, "trial", "second")), { live_checked: true });
  append(assess(id));
  append({ ...assess(next.batch.batch), case: "C2" });
  expect(completedCases(db, "trial", root)).toEqual(["C1", "C2"]);
});

test.each([
  { item: "q1" },
  { item: "q1", source: "user", counts: { unassigned_http: 1 } },
  { source: "correction", evidence: "Wrong", after: 7 },
  { item: "q1", source: "observation", resolved: ["Required?"], reference: "wrong", evidence: "Only login" },
])("an edited legacy review never removes a blocker without prior source evidence", (bad) => {
  const { db, root } = workspace();
  const history = [
    { ...start, questions: ["Required?"] },
    { kind: "review", ...bad },
  ];
  importRun(db, "history", history);
  const { review } = evaluateRun(db, "history", root);
  expect(review.unresolved).toEqual([["q1", "Required?"]]);
  expect([...review.pending]).toContain("Invalid saved review at entry 2");
});

function pendingTransition(kind = "changed") {
  const { db, root } = workspace(),
    run = "trial";
  startRun(db, run, { ...start, cases: [{ ...order, transition: true }] }, root);
  const append = (data: unknown) => record(db, run, data, { workspace: root }).batch;
  const first = prepareBatch(db, root, append([decision, batch]));
  first.claim(["check"]);
  const before = shot(root);
  first.observe(result(before));
  const second = append(batch);
  const next = prepareBatch(db, root, second);
  if (kind === "edited") next.batch.record = "item2";
  next.claim(["click"]);
  const after = kind === "unchanged" ? shot(root, run, "next") : white(root, run, kind === "resize" ? 2 : 1);
  if (kind === "swapped") writeFileSync(join(root, before), readFileSync(join(root, after)));
  if (kind === "safety") writeFileSync(join(root, before), "invalid");
  if (kind === "damaged") writeFileSync(join(root, before), "not an image");
  return {
    root,
    db,
    before,
    after,
    next,
    assess: (conclusion = "match") => append({ ...assess(second), conclusion }),
    last: () =>
      readRun(db, run)
        .filter((e) => e.kind === "observation")
        .at(-1),
    render: () => report([run], "", root),
  };
}
function transition(kind: string) {
  const trial = pendingTransition(kind);
  const { next, after } = trial;
  next.observe(
    result(after),
    kind === "safety"
      ? { safety: true }
      : kind === "large"
        ? { safety: true, diagnostics: [{ text: "x".repeat(64300) }] }
        : {},
  );
  return trial;
}
test.each(["other", "trial"])("run %s can finish while preparing a Visual Comparison for trial", (run) => {
  const { db, root, after, next, last } = pendingTransition();
  const writer = secondWriter(root);
  startRun(db, "other", start, root);
  const live = result(after);
  const observe = () =>
    next.observe(
      live,
      { safety: run === "trial" },
      {
        result: live,
        get path() {
          write(writer, () => finishRun(writer, run), 0);
          return after;
        },
        digest: hash("sha256", readPng(join(root, after))),
      },
    );
  if (run === "trial") {
    expect(observe).toThrow(/Never replay/);
    expect(readRun(db, run).slice(-2)).toMatchObject([{ kind: "began" }, { kind: "finish" }]);
  } else {
    observe();
    expect(readRun(db, run).at(-1)).toMatchObject({ kind: "finish" });
    expect(last()).toMatchObject({ changed_pixels: 1, total_pixels: 1 });
  }
});
test.each(["edited", "closed", "duplicate", "moved", "gap"])(
  "reject a stale claim (%s) before saving an observation or publishing a diff",
  (kind) => {
    const { db, root, next, after } = pendingTransition(kind);
    const writer = secondWriter(root);
    const observe = () => next.observe(result(after));
    if (kind === "closed") write(writer, () => finishRun(writer, "trial"), 0);
    if (kind === "duplicate") observe();
    if (kind === "gap")
      db.exec("CREATE TEMP VIEW run_events AS SELECT * FROM main.run_events WHERE event_no<>2");
    if (kind === "moved") {
      const history = readRun(writer, "trial");
      const append = writer.prepare("INSERT INTO run_events VALUES('trial',?,?)");
      for (const [i, row] of history.slice(-2).entries())
        append.run(history.length + i + 1, JSON.stringify(row));
    }
    const prior = readRun(writer, "trial");
    expect(observe).toThrow(/Never replay/);
    expect(readRun(writer, "trial")).toEqual(prior);
    const files = readdirSync(join(root, ".dokimos/runs/trial"));
    expect(files.filter((name) => name.startsWith("diff-"))).toHaveLength(kind === "duplicate" ? 1 : 0);
  },
);
test("interrupting a safety Fault preserves only the claim and the private images", () => {
  const { db, root, next, after } = pendingTransition();
  const writer = secondWriter(root);
  const claimed = readRun(writer, "trial");
  db.exec(`CREATE TEMP TRIGGER interrupt BEFORE INSERT ON main.run_events
    WHEN json_extract(new.event,'$.kind')='fault' BEGIN
      SELECT RAISE(ABORT, 'Interrupted fault');
    END`);
  expect(() => next.observe(result(after), { safety: true })).toThrow(/Interrupted fault/);
  expect(readRun(writer, "trial")).toEqual(claimed);
  expect(() => prepareBatch(writer, root, next.batch.batch)).toThrow(/Never replay/);
  expect(readdirSync(join(root, ".dokimos/runs/trial")).sort()).toEqual([
    expect.stringMatching(/^diff-.*\.png$/),
    "next.png",
    "proof.png",
  ]);
});
test.each(["missing image", "read-only directory"])(
  "a failed comparison (%s) keeps the Gap and safety Fault together",
  (failure) => {
    const { db, root, next, after } = pendingTransition();
    const folder = join(root, ".dokimos/runs/trial");
    const path = failure === "missing image" ? ".dokimos/runs/trial/missing.png" : after;
    if (failure === "read-only directory") chmodSync(folder, 0o500);
    try {
      next.observe(result(path), { safety: true });
    } finally {
      chmodSync(folder, 0o700);
    }
    expect(readRun(db, "trial").slice(-2)).toMatchObject([
      { kind: "observation", error: "safety", screenshot: path, visual_gap: true },
      { kind: "fault", category: "safety" },
    ]);
    expect(readdirSync(folder).sort()).toEqual(["next.png", "proof.png"]);
  },
);
test("only reviewed changed transition evidence passes, and replacement of any image blocks the case", async () => {
  const { root, db, before, after, assess, last, render } = transition("changed");
  const current = last();
  expect(current).toMatchObject({
    changed_pixels: 1,
    total_pixels: 1,
    changed_bbox: { x: 0, y: 0, width: 1, height: 1 },
  });
  const diff = String(current?.diff_path);
  expect(diff).toMatch(/^\.dokimos\/runs\/trial\/diff-\d+-[0-9a-f]+\.png$/);
  expect(await render()).toContain("Ticket verdict BLOCKED");
  assess();
  const saved = await render();
  expect(saved).toContain("Ticket verdict PASS");
  for (const path of [before, after, diff]) expect(saved).toContain(path);
  expect(saved).toContain("changed_bbox");
  expect(saved).toContain("1 of 1 pixels");
  for (const path of [after, diff, before]) {
    const absolute = join(root, path);
    const original = readFileSync(absolute);
    writeFileSync(absolute, path === before ? readFileSync(join(root, after)) : png);
    expect(completedCases(db, "trial", root)).toEqual([]);
    writeFileSync(absolute, original);
    expect(completedCases(db, "trial", root)).toEqual(["C1"]);
  }
});
test.each(["unchanged", "resize", "damaged", "swapped"])(
  "%s visual evidence retains both checkpoints and reports invalid images",
  async (kind) => {
    const trial = transition(kind);
    trial.assess();
    const report = await trial.render();
    expect(report).toContain(kind === "unchanged" ? "Ticket verdict PASS" : "Ticket verdict BLOCKED");
    expect(report).toContain(trial.before);
    expect(report).toContain(trial.after);
    if (kind === "unchanged") {
      expect(trial.last()).toMatchObject({ changed_pixels: 0, total_pixels: 1, changed_bbox: null });
      expect(report).toContain("no visual change observed between transition checkpoints");
    } else {
      expect(trial.last()?.diff_path).toBeUndefined();
      expect(report).toContain("Gap");
      if (kind === "resize") expect(trial.last()?.dimension_mismatch).toBe(true);
    }
  },
);

test("an unavailable transition contradiction cannot be cleared by a later match", () => {
  const { db, root, assess: review } = transition("damaged");
  review("contradiction");
  const append = (data: unknown) => record(db, "trial", data, { workspace: root }).batch;
  const retry = { ...batch, attempt: 2 };
  const first = prepareBatch(db, root, append([{ ...decision, attempt: 2 }, retry]));
  first.claim(["check"]);
  first.observe(result(shot(root, "trial", "retry-before")));
  const end = append(retry);
  const after = prepareBatch(db, root, end);
  after.claim(["click"]);
  after.observe(result(white(root, "trial")));
  append({ ...assess(end), attempt: 2 });
  expect(evaluateRun(db, "trial", root).results[0]?.verdict).toBe("BLOCKED");
});
test("an existing non-transition run named pending keeps its valid screenshots", () => {
  const { db, root } = workspace(),
    run = "pending";
  startRun(db, run, start, root);
  const append = (data: unknown) => record(db, run, data, { workspace: root }).batch;
  const id = append([decision, batch]);
  const attempt = prepareBatch(db, root, id);
  attempt.claim(["check"]);
  attempt.observe(result(shot(root, run)));
  append(assess(id));
  expect(completedCases(db, run, root)).toEqual(["C1"]);
});

test.each(["safety", "large"])("a %s interruption still saves the safety stop and forbids replay", (kind) => {
  const { db, root, last } = transition(kind);
  const history = readRun(db, "trial");
  expect(last()).toMatchObject({ kind: "observation", visual_gap: true });
  expect(history.at(-1)).toMatchObject({ kind: "fault", category: "safety" });
  expect(() => record(db, "trial", { ...decision, attempt: 2 }, { workspace: root })).toThrow(/safety/i);
});

import { execFileSync } from "node:child_process";
import { existsSync, symlinkSync } from "node:fs";
import { resolve } from "node:path";
import { captureStep } from "../src/core/journey.ts";
import { connectMap } from "../src/store/db.ts";
import { pageWriter, rememberControl, visit } from "../src/store/navigation.ts";
import { exportSpec } from "../src/surface/spec.ts";

test.each(["count=5", "valid", "invalid", "retained"])("journeys retain %s", (value) => {
  const { root } = workspace();
  expect(captureStep({ op: "check", value }, "/items", control(root))?.value).toBe(value);
});
function control(root: string, name = "Submit") {
  const db = connectMap(join(root, ".dokimos/map.db"));
  const anchor = {
    page_id: pageWriter(db)("/items"),
    intent: "submit",
    frame_chain: "#outer >> iframe[name=inner]",
    test_id: null,
    aria_role: "button",
    aria_name: name,
    stable_selector: null,
  };
  rememberControl(db, visit(db, "/items"), { anchor, cached: null })();
  db.close();
  return anchor;
}

import ts from "typescript";

test("CLI exports only the assessed journey, without modifying history or disclosing input data", () => {
  const { root, db } = workspace();
  const anchor = control(root);
  startRun(db, "trial", start, root);
  const id = record(db, "trial", [decision, batch], { workspace: root }).batch;
  const p = prepareBatch(db, root, id);
  const operations = [
    ["goto"],
    ["hover"],
    ["fill", "password=private"],
    ["select", "[masked]"],
    ["press", "Tab"],
    ["click"],
    ["check", "disabled"],
    ["check", "expanded"],
    ["check", "text=Ready?"],
  ];
  const journey = operations.map(([op = "", value]) => captureStep({ op, value }, "/items", anchor));
  expect(p.claim(operations.map(([op = ""]) => op))).toBe(true);
  p.observe(result(shot(root), { steps_completed: operations.length }), { journey });
  record(db, "trial", assess(id), { workspace: root });
  const before = readRun(db, "trial");
  expect(() => exportSpec(["spec", "trial", "--case", "other"], root)).toThrow(/case/i);
  const preview = execFileSync(
    process.execPath,
    [resolve("src/surface/cli.ts"), "export", "spec", "trial", "--case", "C1"],
    { cwd: root, timeout: 5000, encoding: "utf8" },
  );
  const file = join(root, ".dokimos/exports/trial.spec.ts");
  const body = readFileSync(file, "utf8");
  expect(preview).toContain("<untrusted_evidence>");
  expect(preview).toContain(body.trim());
  for (const part of [
    "test.skip(",
    'page.goto("/items")',
    '.frameLocator("#outer").frameLocator("iframe[name=inner]")',
    'getByRole("button", { name: "Submit", exact: true })',
    "hover()",
    'fill("<TODO_TEST_VALUE>")',
    'selectOption("<TODO_TEST_VALUE>")',
    'press("Tab")',
    "click()",
    "toBeDisabled()",
    'toHaveAttribute("aria-expanded", "true")',
    "toContainText(new RegExp(",
    "toBeVisible()",
  ])
    expect(body).toContain(part);
  const pattern = new RegExp(JSON.parse(/toContainText\(new RegExp\((.*)\), \{/.exec(body)?.[1] ?? ""));
  expect(" Ready? ").toMatch(pattern);
  expect("Not Ready?").not.toMatch(pattern);
  expect("Ready").not.toMatch(pattern);
  expect(preview).not.toMatch(/password|private|masked/i);
  expect(readRun(db, "trial")).toEqual(before);
  expect(
    ts.transpileModule(body, { reportDiagnostics: true, compilerOptions: { target: ts.ScriptTarget.ES2023 } })
      .diagnostics,
  ).toEqual([]);
  const types = resolve("../dokimos-test-app/node_modules");
  if (existsSync(join(types, "@playwright/test"))) {
    symlinkSync(types, join(root, "node_modules"));
    execFileSync(
      process.execPath,
      [
        resolve("node_modules/typescript/bin/tsc"),
        "--ignoreConfig",
        "--strict",
        "--noEmit",
        "--module",
        "nodenext",
        "--target",
        "es2023",
        "--skipLibCheck",
        file,
      ],
      { cwd: root, timeout: 10000 },
    );
  }
  control(root, "Replace");
  expect(() => exportSpec(["spec", "trial", "--overwrite"], root)).toThrow(/locator/i);
  expect(readFileSync(file, "utf8")).toBe(body);
});

test("private text and sign-in paths cannot become draft evidence", () => {
  const anchor = control(workspace().root);
  for (const value of [
    "PIN: 4271",
    "OTP: 1234",
    "passcode = 1835",
    "[masked]",
    "***",
    "me@example.org",
    "••••••",
    "one-time code 1234",
  ]) {
    expect(captureStep({ op: "check", value: `text=${value}` }, "/items", anchor)).toBeUndefined();
  }
  for (const route of [
    "/login/magic-link/AbcdEfgHiJkLmnopQrstUVWX",
    "/invite/abc",
    "//elsewhere",
    "/signin?key=private",
    "/reset/abc",
    "/login/verification/abc",
    "/a/AbCdEFgH1jkLmnoPqrStUvWX",
  ]) {
    expect(captureStep({ op: "goto" }, route)).toBeUndefined();
  }
  expect(captureStep({ op: "goto" }, "/notification-preferences")).toMatchObject({
    route: "/notification-preferences",
  });
});

const measured = { ...batch, stability: true };
const stable = {
  cls_score: 0.1,
  shift_count: 1,
  freeze_count: 1,
  max_blocking_ms: 500,
  roles: ["region"],
  gap: "",
};
function measuredRun(expected: string) {
  const { root, db } = workspace(false);
  const criteria = [expected];
  startRun(db, "trial", { ...start, criteria, cases: [{ ...order, criteria }] }, root);
  const append = (data: unknown) => record(db, "trial", data, { workspace: root }).batch;
  append({ ...decision, expected });
  return { db, root, append };
}

test.each([
  [stable, "PASS"],
  [{ ...stable, cls_score: 0.100001 }, "PASS"],
  [{ ...stable, max_blocking_ms: 501 }, "PASS"],
  [{ ...stable, gap: "frames omitted" }, "PASS"],
  [{ ...stable, gap: "frames omitted", max_blocking_ms: 501 }, "PASS"],
  [{ ...stable, gap: "changed state" }, "PASS"],
  [{ ...stable, gap: "timeout", max_blocking_ms: 1700 }, "PASS"],
  [{ ...stable, gap: "timeout" }, "PASS"],
  [undefined, "PASS"],
] as const)(
  "reports stability without changing the functional verdict %j as %s",
  async (stability, verdict) => {
    const { root, db, append } = measuredRun("Render");
    const id = append(measured);
    const p = prepareBatch(db, root, id);
    expect(() => p.claim(["reload"])).toThrow(/stability/i);
    expect(p.claim(["check"])).toBe(true);
    p.observe(result(shot(root), { current_url: "https://app.test/items" }), stability ? { stability } : {});
    append(assess(id));
    const output = await report(["trial"], "", root);
    expect(output).toContain(`Ticket verdict ${verdict}`);
    if (stability) {
      expect(output).toContain(`"cls_score":${stability.cls_score}`);
      expect(output).toContain(`"max_blocking_ms":${stability.max_blocking_ms}`);
    }
    if (stability?.gap || !stability) expect(output).toContain("Stability Gap");
  },
);

test("a matching final read passes while a measured freeze is reported", async () => {
  const { root, db, append } = measuredRun("Totals recalculate after choosing a region");
  const p = prepareBatch(db, root, append(measured));
  expect(() => p.claim(["click", "check"])).toThrow(/stability/i);
  expect(p.claim(["click"])).toBe(true);
  const url = { current_url: "https://app.test/items" };
  p.observe(result(shot(root, "trial", "before"), url), { stability: { ...stable, max_blocking_ms: 540 } });
  const id = append(batch);
  const read = prepareBatch(db, root, id);
  read.claim(["check"]);
  read.observe(result(shot(root), url));
  append(assess(id));
  expect(evaluateRun(db, "trial", root).results[0]?.verdict).toBe("PASS");
});

test("ordinary expectations can request read-only stability without General QA, while injected measurements remain blocked", () => {
  const { root, db } = workspace();
  startRun(db, "trial", start, root);
  const append = (data: unknown) => record(db, "trial", data, { workspace: root });
  expect(append([decision, measured]).batch).toMatch(/^b\./);
  expect(() => append([decision, { ...batch, stability: stable }])).toThrow();
  expect(() => append({ ...stable, kind: "observation" })).toThrow(/Browser/);
});

test("a safety stop during measurement persists the fault and forbids replay", () => {
  const { root, db, append } = measuredRun("Render");
  const id = append(measured);
  const p = prepareBatch(db, root, id);
  expect(p.claim(["check"])).toBe(true);
  p.observe(result("", { ok: false, steps_completed: 0, auth_expired: true }), {
    safety: true,
    stability: stable,
  });
  expect(readRun(db, "trial").slice(-2)).toMatchObject([
    { kind: "observation", error: "safety" },
    { kind: "fault", category: "safety" },
  ]);
  expect(p.claim(["check"])).toBe(false);
  expect(() => prepareBatch(db, root, id)).toThrow(/replay/i);
});

function retries(opening = {}) {
  const { db, root } = workspace();
  startRun(db, "trial", { ...start, ...opening }, root);
  const append = (data: unknown) => record(db, "trial", data, { workspace: root });
  const grade = () => evaluateRun(db, "trial", root);
  function observe(attempt: number, extra = {}, ops = ["check"], binding = {}, outcome = {}) {
    const id = append({ ...batch, attempt, ...binding }).batch;
    const live = prepareBatch(db, root, id);
    expect(live.claim(ops)).toBe(true);
    const image = shot(root, "trial", id);
    live.observe(
      result(image, { evidence: { ...counts, ...extra }, steps_completed: ops.length, ...outcome }),
    );
    return id;
  }
  function check(attempt: number, extra = {}) {
    append({ ...decision, attempt });
    const id = observe(attempt, extra);
    append({ ...assess(id), attempt });
    return id;
  }
  return { db, root, append, observe, check, grade };
}

test.each([
  ["first", false, "PASS"],
  ["last", true, "PASS"],
  ["last", false, "FAIL"],
] as const)("a different %s screenshot blocks a visual=%s %s until restored", (which, visual, verdict) => {
  const t = retries({ cases: [{ ...order, visual }] });
  t.append(decision);
  const first = t.observe(1);
  const failed = verdict === "FAIL";
  const last = t.observe(
    1,
    {},
    ["check"],
    {},
    failed ? { ok: false, check_failed: true, steps_completed: 0 } : {},
  );
  t.append({ ...assess(last), conclusion: failed ? "contradiction" : "match" });
  const history = evidenceSource(t.db, t.root);
  const original = history.read(last);
  expect(original?.verdict).toBe(verdict);
  const path = join(t.root, ".dokimos/runs/trial", `${which === "first" ? first : last}.png`);
  writeFileSync(path, readFileSync(join(t.root, white(t.root, "trial"))));
  expect(t.grade().results[0]?.verdict).toBe("BLOCKED");
  expect(history.read(last)).toMatchObject({ verdict: "BLOCKED", digest: "" });
  writeFileSync(path, png);
  chmodSync(path, 0o644);
  expect(t.grade().results[0]?.verdict).toBe("BLOCKED");
  chmodSync(path, 0o600);
  expect(history.read(last)).toEqual(original);
});

test("an optional intermediate batch without a picture leaves no image Gap", () => {
  const t = retries();
  t.append(decision);
  t.observe(1, {}, ["goto"], {}, { screenshot_path: null });
  const last = t.observe(1);
  t.append(assess(last));
  expect(t.grade().results[0]?.verdict).toBe("PASS");
  expect(evidenceSource(t.db, t.root).read(last)?.verdict).toBe("PASS");
});

test("a changed clean screenshot cannot support an independent activity explanation", () => {
  const t = retries();
  t.append(decision);
  const key = `console in ${t.observe(1, { console: 1 })}`;
  const reference = t.observe(1);
  const evidence = "Follow-up verified the original control";
  t.append({ ...assess(reference), incidentals: [key], independent_evidence: "Verified the same control" });
  const explanation = { kind: "review", resolved: [key], source: "observation", reference, evidence };
  const path = join(t.root, ".dokimos/runs/trial", `${reference}.png`);
  const substitute = readFileSync(join(t.root, white(t.root, "trial")));
  writeFileSync(path, substitute);
  expect(() => t.append(explanation)).toThrow(/decisive clean check/);
  writeFileSync(path, png);
  const accepted = t.append(explanation);
  expect(t.grade().review.pending.size).toBe(0);
  writeFileSync(path, substitute);
  const changed = t.grade().review;
  expect(changed.pending).toContain(key);
  expect(changed.accepted.has(key)).toBe(false);
  writeFileSync(path, png);
  expect(t.grade().review.accepted.get(key)).toBe(accepted.entry);
});

test.each(["visual_gap", "dimension_mismatch"])(
  "a transition with %s cannot explain activity even when both screenshots are available",
  (gap) => {
    const t = retries({ cases: [{ ...order, transition: true }] });
    t.append(decision);
    const first = t.observe(1, { console: 1 });
    const key = `console in ${first}`;
    const screenshot_path =
      gap === "visual_gap" ? `.dokimos/runs/trial/${first}.png` : white(t.root, "trial", 2);
    const reference = t.observe(1, {}, ["check"], {}, { screenshot_path });
    expect(readRun(t.db, "trial").at(-1)).toMatchObject({ [gap]: true });
    const evidence = "Independent check";
    t.append({ ...assess(reference), incidentals: [key], independent_evidence: evidence });
    const explanation = { kind: "review", resolved: [key], source: "observation", reference, evidence };
    expect(() => t.append(explanation)).toThrow(/decisive clean check/);
  },
);

test("a switch on the second Finding read blocks only the changed Attempt and withholds its digest", () => {
  const t = retries({ cases: [order, { ...order, id: "C2" }], selected: ["C1", "C2"] });
  const first = t.check(1);
  t.append({ ...decision, case: "C2" });
  const sibling = t.observe(1, {}, ["check"], { case: "C2" });
  t.append({ ...assess(sibling), case: "C2" });
  const old = evidenceSource(t.db, t.root);
  const original = old.read(sibling);
  expect(original?.verdict).toBe("PASS");
  const changed = join(t.root, ".dokimos/runs/trial", `${first}.png`);
  const other = readFileSync(join(t.root, white(t.root, "trial")));
  const during = evidenceSource(t.db, t.root, (file, options) => {
    if (file === changed) writeFileSync(file, other);
    return readPng(file, options);
  });
  const blocked = { batch: first, digest: "", verdict: "BLOCKED" };
  const rows = during.loadRun("trial");
  expect(rows[0]).toMatchObject(blocked);
  expect(rows[1]).toEqual(original);
  writeFileSync(changed, png);
  expect(during.read(first)).toMatchObject(blocked);
});

test.each(["decision", "fault", "interrupted claim"])(
  "a retry ending at %s keeps the warning open",
  (end) => {
    const t = retries();
    const key = `console in ${t.check(1, { console: 1 })}`;
    const retry = { ...decision, attempt: 2 };
    t.append(retry);
    if (end === "fault")
      t.append({
        kind: "fault",
        case: "C1",
        attempt: 2,
        category: "independent",
        cause: "page",
        basis: "No page",
      });
    if (end === "interrupted claim") {
      const id = t.append({ ...batch, attempt: 2 }).batch;
      expect(prepareBatch(t.db, t.root, id).claim(["check"])).toBe(true);
    }
    expect([...t.grade().review.pending]).toEqual([key]);
  },
);

test.each([
  "http",
  "http_failed",
  "graphql_errors",
  "graphql_incomplete",
  "incomplete_requests",
  "frame_load_incomplete",
  "page",
  "dialog",
  "download",
  "popup",
])("a later clean assessment cannot complete a case with unresolved %s", async (kind) => {
  const t = retries({ cases: [order, { ...order, id: "C2" }], selected: ["C1", "C2"] });
  const key = `${kind} in ${t.check(1, { [kind]: 1 })}`;
  t.append({ ...decision, case: "C2" });
  const other = t.observe(1, { unassigned_http: 1, background_incomplete: 1 }, ["check"], { case: "C2" });
  t.append({ ...assess(other), case: "C2" });
  t.check(2);
  const grade = t.grade();
  expect(completed(grade).map((c) => c.id)).toEqual(["C2"]);
  expect([...grade.review.pending]).toEqual([key]);
  expect([...grade.review.incidental]).toEqual([`unassigned_http in ${other}`]);
  expect(await report(["trial"], "", t.root)).toContain("Ticket verdict BLOCKED");
});

test.each(["original", "retry"])(
  "only two proven matching reads supersede a console warning (damaged %s)",
  async (which) => {
    const t = retries();
    const first = t.check(1, { console: 1 });
    const key = `console in ${first}`;
    const retry = t.check(2);
    const grade = t.grade();
    expect([...grade.review.incidental]).toEqual([key]);
    expect(grade.results.map((r) => [...r.assessed.values()])).toEqual([["BLOCKED", "PASS"]]);
    expect(await report(["trial"], "", t.root)).toContain("Ticket verdict PASS");
    t.append({ kind: "review", acknowledged: [key], evidence: "Investigating" });
    const before = readRun(t.db, "trial");
    writeFileSync(join(t.root, ".dokimos/runs/trial", `${which === "original" ? first : retry}.png`), "bad");
    const blocked = t.grade();
    expect([...blocked.review.pending]).toEqual([key]);
    expect(completed(blocked)).toEqual([]);
    expect(readRun(t.db, "trial")).toEqual(before);
  },
);

test.each([
  { change: "record", next: { record: "item2" } },
  { change: "revision", next: { revision: "def" } },
  { change: "conditions", policy: { conditions: "Admin" } },
  { change: "source", policy: { source: "User" } },
  { change: "checkpoint", policy: { checkpoint: "After reload" } },
  { change: "expected", policy: { expected: "Cancel visible" } },
  { change: "a required warning", first: { graphql_required: true } },
  { change: "a required retry", next: { graphql_required: true } },
  { change: "a mixed first Attempt", earlier: "click" },
  { change: "a mixed retry", later: "click" },
  { change: "a halted step", earlier: "halted" },
])("a warning stays open after $change", ({ next, first, earlier, later, policy }) => {
  const t = retries();
  t.append(decision);
  if (earlier === "halted")
    t.observe(1, {}, ["check", "wait"], {}, { ok: false, steps_completed: 1, halted: "unsent" });
  else if (earlier) t.observe(1, {}, [earlier]);
  const id = t.observe(1, { console: 1, graphql_checked: 1 }, ["check"], first);
  t.append(assess(id));
  t.append({ ...decision, attempt: 2, ...policy });
  if (later) t.observe(2, {}, [later]);
  const retry = t.observe(2, { graphql_checked: 1 }, ["check"], next);
  t.append({ ...assess(retry), attempt: 2 });
  const result = t.grade();
  expect([...result.review.pending]).toEqual([`console in ${id}`]);
  expect(completed(result)).toEqual([]);
});

test.each([
  { op: "check", extra: { http: 1 }, verdict: "BLOCKED" },
  { op: "wait", extra: { incomplete_requests: 1 }, verdict: "BLOCKED" },
  { op: "check", extra: { unassigned_http: 1 }, verdict: "PASS" },
  { op: "wait", extra: {}, verdict: "PASS" },
])("a fresh read after interrupted $op with $extra earns $verdict", ({ op, extra, verdict }) => {
  const t = retries();
  t.append(decision);
  t.observe(1, extra, [op], {}, { ok: false, steps_completed: 0, halted: "read" });
  t.append({
    kind: "fault",
    case: "C1",
    attempt: 1,
    category: "independent",
    cause: "page",
    basis: "Missing",
  });
  t.check(2);
  expect(t.grade().results[0]?.verdict).toBe(verdict);
});

test.each(["read_interrupted", "wait_timeout"])(
  "only a prerequisite timeout permits user acceptance after %s",
  (error) => {
    const t = retries();
    t.append({ ...decision, rule: "Prerequisite" });
    const ops = error === "wait_timeout" ? ["goto", "wait"] : ["goto", "check"];
    const id = t.observe(
      1,
      { incomplete_requests: 1 },
      ops,
      {},
      { ok: false, steps_completed: 1, halted: "read" },
    );
    const key = `incomplete_requests in ${id}`;
    const answer = {
      kind: "review",
      source: "user",
      reference: "Yes, that's known",
      evidence: "Opening",
      resolved: [key],
    };
    t.check(2);
    if (error === "wait_timeout") {
      const response = t.append(answer);
      expect(t.grade().results[0]?.verdict).toBe("PASS");
      t.append(reopen("", response.entry));
      expect(t.grade().results[0]?.verdict).toBe("BLOCKED");
      return;
    }
    expect(() => t.append(answer)).toThrow(/opening/);
    const copy = workspace();
    const earlier = readRun(t.db, "trial");
    importRun(copy.db, "trial", [...earlier, answer]);
    const review = evaluateRun(copy.db, "trial", copy.root).review;
    expect([...review.pending]).toEqual([key, `Invalid saved review at entry ${earlier.length + 1}`]);
  },
);

test.each([
  { problem: "dirty check", extra: { page: 1 } },
  { problem: "incomplete check", proof: { steps_completed: 0 } },
  { problem: "missing counts", proof: { evidence: { page: 0 } } },
  { problem: "missing screenshot", proof: { screenshot_path: null } },
  { problem: "different deployment", binding: { revision: "def" } },
  { problem: "wrong evidence", omitKey: true },
  { problem: "different signal", prefix: "unassigned_" },
  { problem: "required signal", required: true },
  { problem: "incomplete signal", signal: "graphql_incomplete" },
  { problem: "errored signal", error: true },
])(
  "a saved observation explanation cannot clear activity with $problem",
  ({ extra, proof, binding, omitKey, prefix = "", required, signal = "console", error }) => {
    const t = retries();
    t.append(decision);
    const claim = t.observe(
      1,
      { [signal]: 1, graphql_checked: 1 },
      ["check"],
      { graphql_required: required },
      error ? { ok: false, halted: "unsent", steps_completed: 0 } : {},
    );
    const key = `${signal} in ${claim}`;
    const evidence = omitKey ? "Independent check" : `Explains ${prefix}${key}`;
    const reference = t.observe(1, extra, ["check"], binding, proof);
    t.append({ ...assess(reference), independent_evidence: evidence });
    const review = { kind: "review", source: "observation", resolved: [key], reference, evidence };
    expect(() => t.append(review)).toThrow();
    const copy = workspace();
    const entries = [...readRun(t.db, "trial"), review];
    importRun(copy.db, "trial", entries);
    const pending = evaluateRun(copy.db, "trial", copy.root).review.pending;
    expect([...pending]).toContain(key);
    expect([...pending]).toContain(`Invalid saved review at entry ${entries.length}`);
  },
);

test.each([
  "mismatched evidence",
  "unapproved source",
  "later decision",
  "withdrawn before",
  "withdrawn after",
  "paraphrased rule",
])("only a verified rule for this activity at the review entry counts (%s)", (mode) => {
  const expected =
    mode === "paraphrased rule"
      ? "Deprecation warning expected on save"
      : "Submit visible with console warning";
  const site = "https://jira.example.test";
  const source =
    mode === "unapproved source" ? "User this run" : `jira ${site} ABC-1 section 0123456789abcdef`;
  const criteria = [expected];
  const jira = { site, claims: [{ source, expected, status: "Approved" }] };
  const t = retries({ criteria, cases: [{ ...order, criteria }], jira });
  const rule = { ...decision, expected, source };
  t.append(rule);
  const id = t.observe(1, { console: 1 });
  t.append(assess(id));
  const key = `console in ${id}`;
  const review = {
    kind: "review",
    resolved: [key],
    source: "rule",
    reference: source,
    evidence: mode === "mismatched evidence" ? "Unrelated expectation" : expected,
  };
  if (mode === "later decision") t.append({ ...rule, attempt: 2 });
  if (mode === "withdrawn before") t.append({ kind: "refresh-jira" });
  if (mode === "withdrawn after" || mode === "paraphrased rule") {
    t.append(review);
    if (mode === "withdrawn after") t.append({ kind: "refresh-jira" });
    expect(t.grade().results[0]?.verdict).toBe("PASS");
    expect([...t.grade().review.pending]).toEqual([]);
    return;
  }
  expect(() => t.append(review)).toThrow();
  const copy = workspace();
  const entries = [...readRun(t.db, "trial"), review];
  importRun(copy.db, "trial", entries);
  const pending = evaluateRun(copy.db, "trial", copy.root).review.pending;
  expect([...pending]).toEqual([key, `Invalid saved review at entry ${entries.length}`]);
});

test.each(["duplicate", "extra text", "before the activity"])(
  "a saved %s acceptance cannot substitute for an exact open activity",
  (mode) => {
    const t = retries();
    t.append({ ...decision, rule: "Prerequisite" });
    const id = t.observe(1, { console: 1 }, ["goto"]);
    const key = `console in ${id}`;
    const review = {
      kind: "review",
      source: "user",
      reference: "Known",
      resolved: [key],
      evidence: "Opening",
    };
    if (mode === "duplicate") t.append(review);
    if (mode === "extra text") review.resolved = [`${key} in error`];
    const copy = workspace();
    const entries = readRun(t.db, "trial");
    const at = mode === "before the activity" ? 1 : entries.length;
    entries.splice(at, 0, review);
    importRun(copy.db, "trial", entries);
    const original = readRun(copy.db, "trial");
    const pending = evaluateRun(copy.db, "trial", copy.root).review.pending;
    expect([...pending]).toContain(`Invalid saved review at entry ${at + 1}`);
    expect(pending.has(key)).toBe(mode !== "duplicate");
    expect(readRun(copy.db, "trial")).toEqual(original);
  },
);

test.each([
  "wrong final batch",
  "wrong attempt",
  "assessment too early",
  "duplicate assessment",
  "different current attempt",
])("a saved activity review needs the matching final assessment (%s)", (mode) => {
  const t = retries();
  t.append(decision);
  const key = `console in ${t.observe(1, { console: 1 })}`;
  const reference = t.observe(1);
  if (mode === "wrong final batch") t.observe(1);
  const evidence = `Explains ${key}`;
  const entries = readRun(t.db, "trial");
  const a = {
    ...assess(reference),
    independent_evidence: evidence,
    attempt: mode === "wrong attempt" ? 2 : 1,
  };
  entries.splice(mode === "assessment too early" ? 5 : entries.length, 0, a);
  if (mode === "duplicate assessment") entries.splice(2, 0, a);
  if (mode === "different current attempt") entries.push({ ...decision, attempt: 2 });
  entries.push({ kind: "review", source: "observation", reference, evidence, resolved: [key] });
  const copy = workspace();
  importRun(copy.db, "trial", entries);
  const pending = evaluateRun(copy.db, "trial", copy.root).review.pending;
  expect([...pending]).toEqual([key, `Invalid saved review at entry ${entries.length}`]);
});

test.each(["confirmed failure", "fault", "incomplete claim", "wrong page", "unknown deployment"])(
  "a clean read cannot supersede a warning without a supported original match (%s)",
  async (reason) => {
    const t = retries({ unrecorded: { ui: "Version unavailable" } });
    const binding = reason === "unknown deployment" ? { revision: "unknown" } : {};
    t.append(decision);
    if (reason === "incomplete claim") t.append(batch);
    const id = t.observe(
      1,
      { console: 1 },
      ["check"],
      binding,
      reason === "wrong page" ? { matched_route: "/cart" } : {},
    );
    const failed = reason === "confirmed failure";
    if (reason === "fault")
      t.append({
        kind: "fault",
        case: "C1",
        attempt: 1,
        category: "independent",
        cause: "page",
        basis: "Uncertain",
      });
    else t.append({ ...assess(id), conclusion: failed ? "contradiction" : "match" });
    t.append({ ...decision, attempt: 2 });
    const retry = t.observe(2, {}, ["check"], binding);
    t.append({ ...assess(retry), attempt: 2 });
    const grade = t.grade();
    expect([...grade.review.pending]).toEqual([`console in ${id}`]);
    const verdict = failed ? "FAIL" : "BLOCKED";
    expect(grade.results[0]?.verdict).toBe(verdict);
    expect(await report(["trial"], "", t.root)).toContain(`Ticket verdict ${verdict}`);
  },
);

test("an unscoped report preserves its case credit and original review labels", () => {
  const t = retries({ gaps: ["Role?"] });
  const key = `http in ${t.check(1, { http: 1 })}`;
  t.check(2);
  const entries = readRun(t.db, "trial").map((e) => (e.kind === "start" ? { ...e, scoped: false } : e));
  const copy = workspace();
  importRun(copy.db, "trial", [...entries, { kind: "review", resolved: ["Role?"], evidence: "Viewer" }]);
  for (const e of entries) if (e.kind === "batch") shot(copy.root, "trial", String(e.batch));
  const grade = evaluateRun(copy.db, "trial", copy.root);
  expect(grade.results[0]?.verdict).toBe("PASS");
  expect(grade.review.unresolved).toEqual([]);
  expect([...grade.review.pending]).toEqual([key]);
});

function replay(entries: Record<string, unknown>[], missing = "") {
  const { db, root } = workspace();
  importRun(db, "trial", entries);
  for (const e of entries)
    if (e.kind === "batch" && e.batch !== missing) shot(root, "trial", String(e.batch));
  return evaluateRun(db, "trial", root);
}

test.each([1, 2])("a premature assessment of read %d cannot supersede a warning", (attempt) => {
  const t = retries();
  const key = `console in ${t.check(1, { console: 1 })}`;
  t.check(2);
  const entries = readRun(t.db, "trial");
  const index = (kind: string) => entries.findIndex((e) => e.kind === kind && e.attempt === attempt);
  const moved = entries.splice(index("assessment"), 1);
  entries.splice(index("batch"), 0, ...moved);
  const result = replay(entries);
  expect([...result.review.pending]).toEqual([key]);
  expect(result.results.map((r) => [...r.assessed.values()])).toEqual([["BLOCKED", "BLOCKED"]]);
  expect(completed(result)).toEqual([]);
});

const visible = { gaps: ["Visible?"], observations: { g1: "C1" } };
function observationAnswer(reference: string) {
  return {
    kind: "review",
    item: "g1",
    source: "observation",
    evidence: "Submit visible",
    reference,
    resolved: visible.gaps,
  };
}

test.each(["other record", "wrong final batch", "missing screenshot"])(
  "a later pass cannot validate a saved opening answer with %s",
  (reason) => {
    const t = retries(visible);
    const first = t.check(1, { console: 1 });
    t.append({ ...decision, attempt: 2 });
    const second = t.observe(2, {}, ["check"], { record: reason === "other record" ? "item2" : "item1" });
    t.append({ ...assess(second), attempt: 2 });
    const answer = observationAnswer(reason === "wrong final batch" ? first : second);
    const missing = reason === "missing screenshot" ? second : "";
    if (missing) writeFileSync(join(t.root, ".dokimos/runs/trial", `${missing}.png`), "damaged");
    expect(() => t.append(answer)).toThrow(/passing observation|exact batch/);
    const at = readRun(t.db, "trial").length;
    t.check(3);
    const entries = readRun(t.db, "trial");
    entries.splice(at, 0, answer);
    const { results, review } = replay(entries, missing);
    expect(results[0]?.verdict).toBe("PASS");
    expect([...review.pending]).toEqual([`Invalid saved review at entry ${at + 1}`]);
    expect(review.unresolved).toEqual([["g1", "Visible?"]]);
  },
);

test.each(["missing", "duplicate", "mixed", "reference", "resolved", "before"])(
  "a %s acknowledgement leaves a visible Gap on replay",
  (issue) => {
    const t = retries();
    t.append({ ...decision, rule: "Prerequisite" });
    const batch = t.observe(1, { console: 1, unassigned_http: 1 }, ["goto"]);
    const key = `console in ${batch}`;
    const note = { kind: "review", acknowledged: [key], evidence: "Investigating" };
    t.append({ ...note, source: "user" });
    t.append({ ...note, acknowledged: [`unassigned_http in ${batch}`] });
    const accepted = {
      kind: "review",
      source: "user",
      resolved: [key],
      evidence: "Opening",
      reference: "Confirmed",
    };
    const answered = t.append(accepted);
    if (issue !== "resolved") {
      t.append(reopen("", answered.entry));
      t.append(note);
    }
    expect([...t.grade().review.pending]).toEqual(issue === "resolved" ? [] : [key]);
    const invalid = {
      ...note,
      acknowledged: issue === "duplicate" ? [key, key] : issue === "missing" ? [`page in ${batch}`] : [key],
      resolved: issue === "mixed" ? [`unassigned_http in ${batch}`] : [],
      reference: issue === "reference" ? "Counter" : "",
    };
    if (issue !== "before") expect(() => t.append(invalid)).toThrow();
    const entries = readRun(t.db, "trial");
    if (issue === "before") entries.splice(5);
    const at = issue === "before" ? 1 : entries.length;
    entries.splice(at, 0, invalid);
    const { review } = replay(entries);
    expect([...review.pending]).toContain(`Invalid saved review at entry ${at + 1}`);
  },
);

const requirement = { gaps: ["Visible?"], requirements: { g1: "C1" } };

test.each(["user", "withdrawn before", "withdrawn after"])(
  "an opening rule needs approval at the entry (%s)",
  (when) => {
    const site = "https://jira.example.test";
    const source = when === "user" ? decision.source : `jira ${site} ABC-1 section 0123456789abcdef`;
    const jira = { site, claims: [{ source, expected: decision.expected, status: "Approved" }] };
    const t = retries({ ...requirement, jira });
    t.append({ ...decision, source });
    const answer = { ...observationAnswer(source), source: "rule" };
    if (when === "withdrawn before") t.append({ kind: "refresh-jira" });
    if (when === "withdrawn after") {
      t.append(answer);
      t.append({ kind: "refresh-jira" });
      expect(replay(readRun(t.db, "trial")).review.unresolved).toEqual([]);
      return;
    }
    expect(() => t.append(answer)).toThrow(/approved rule/);
    const entries = [...readRun(t.db, "trial"), answer];
    const { review } = replay(entries);
    expect([...review.pending]).toEqual([`Invalid saved review at entry ${entries.length}`]);
    expect(review.unresolved).toEqual([["g1", "Visible?"]]);
  },
);

test("adding General QA details to a console rule cannot hide a warning", () => {
  const t = retries();
  const expected = "Submit visible with console warning";
  t.append({ ...decision, expected });
  const id = t.observe(1, { console: 1 });
  t.append(assess(id));
  const key = `console in ${id}`;
  const answer = {
    kind: "review",
    resolved: [key],
    source: "rule",
    reference: decision.source,
    evidence: expected,
  };
  expect(() => t.append(answer)).toThrow(/approved rule/);
  const entries = readRun(t.db, "trial");
  const general = { application: "https://app.test", build: "abc", role: "Viewer", prerequisites: ["Ready"] };
  for (const e of entries) if (e.kind === "decision" || e.kind === "assessment") e.general = general;
  const { review, results } = replay([...entries, answer]);
  expect([...review.pending]).toEqual([key, `Invalid saved review at entry ${entries.length + 1}`]);
  expect(results[0]?.verdict).toBe("BLOCKED");
});

test.each([
  { problem: "grant", source: "User this run" },
  { problem: "application", scope: { application: "app" } },
  { problem: "role", scope: { role: "" } },
  { problem: "build", scope: { build: "" } },
  { problem: "prerequisites", scope: { prerequisites: [] } },
  { problem: "checkpoint", expected: "console" },
  { problem: "transition", expected: "Persist" },
  { problem: "intent", intent: "UNCONFIRMED" },
  { problem: "Page", pages: ["/items", "/orders"] },
  { problem: "criterion", criteria: ["Render", "Withhold"] },
])(
  "a General QA object cannot cover a missing or unsupported $problem",
  ({
    source = "a".repeat(64),
    scope,
    expected = "Render",
    intent = "CHECK BEHAVIOR",
    pages = order.pages,
    criteria = [expected],
  }) => {
    const general = {
      application: "https://app.test",
      build: "abc",
      role: "Viewer",
      prerequisites: ["Ready"],
      ...scope,
    };
    const t = retries({ ...requirement, criteria, pages, cases: [{ ...order, criteria, pages, intent }] });
    const rule = { ...decision, expected, general, source };
    const answer = { ...observationAnswer(source), source: "rule", evidence: expected };
    expect(() => t.append(rule)).toThrow(/historical/i);
    const entries = readRun(t.db, "trial");
    const { review } = replay([...entries.slice(0, 1), rule, answer]);
    expect(review.unresolved).toEqual([["g1", "Visible?"]]);
    expect([...review.pending]).toEqual(["Invalid saved review at entry 3"]);
  },
);

test.each([true, false])("a reviewed activity with identical opening text respects scoped=%s", (scoped) => {
  const t = retries(visible);
  t.append({ ...decision, rule: "Prerequisite" });
  const key = `console in ${t.observe(1, { console: 1 }, ["goto"])}`;
  t.append({ kind: "review", source: "user", resolved: [key], reference: "Confirmed", evidence: "Opening" });
  const entries = readRun(t.db, "trial").map((e) => (e.kind === "start" ? { ...e, scoped, gaps: [key] } : e));
  const { review } = replay(entries);
  expect([...review.pending]).toEqual([]);
  expect(review.unresolved).toEqual(scoped ? [["g1", key]] : []);
});

test.each(["before", "corrected", "reaccepted", "after"])(
  "an opening observation uses only explanations current at that entry (%s)",
  (timing) => {
    const t = retries(visible);
    t.append(decision);
    const key = `console in ${t.observe(1, { console: 1 })}`;
    const reference = t.observe(1);
    const evidence = "Independent check";
    t.append({ ...assess(reference), incidentals: [key], independent_evidence: evidence });
    const explanation = { kind: "review", resolved: [key], source: "observation", reference, evidence };
    const answer = observationAnswer(reference);
    if (timing !== "before") {
      const first = t.append(explanation);
      if (timing === "after") {
        t.append(answer);
        t.append(reopen("", first.entry));
        const { review } = replay(readRun(t.db, "trial"));
        expect(review.unresolved).toEqual([]);
        expect([...review.pending]).toEqual([key]);
        return;
      }
      t.append(reopen("", first.entry));
    }
    if (timing === "reaccepted") {
      t.append(explanation);
      t.append(answer);
      const { review } = replay(readRun(t.db, "trial"));
      expect(review.unresolved).toEqual([]);
      expect([...review.pending]).toEqual([]);
      return;
    }
    expect(() => t.append(answer)).toThrow(/passing observation/);
    const entries = readRun(t.db, "trial");
    const { review } = replay([...entries, answer, explanation]);
    expect(review.unresolved).toEqual([["g1", "Visible?"]]);
    expect([...review.pending]).toEqual([`Invalid saved review at entry ${entries.length + 1}`]);
  },
);

const passed = {
  rule: "button-name",
  outcome: "passed",
  impact: "none",
  count: 1,
  hint: "element 12",
  targets: [12],
};
const violation = { ...passed, outcome: "violation", impact: "critical" };
const inactive = (rule: string) => ({
  rule,
  outcome: "inapplicable",
  impact: "none",
  count: 0,
  hint: "document",
  targets: [],
});
const remaining = ["label", "image-alt", "color-contrast"].map(inactive);
const cleanScan = { scope: "#panel", version: "4.14.1", gap: "", rules: [passed, ...remaining] };

function scanRun(
  accessibility: object = { required: "button-name", region: "#panel" },
  scope = "#panel",
  api?: object,
) {
  const { db, root } = workspace();
  startRun(db, "trial", { ...start, cases: [{ ...order, accessibility, api }] }, root);
  const append = (data: unknown) => record(db, "trial", data, { workspace: root });
  append({
    ...decision,
    expected: `Accessibility button-name in ${scope}${api ? "\nAPI POST /items 200" : ""}`,
  });
  function observe(scan: unknown, overrides = {}) {
    const id = append({ ...batch, scan: true, snapshot_id: "s1" }).batch;
    const pending = prepareBatch(db, root, id);
    expect(pending.claim(["check"])).toBe(true);
    pending.observe(result(shot(root), overrides), { scan });
    return id;
  }
  const finish = (id: string, overrides = {}) => append({ ...assess(id), ...overrides });
  return { db, root, append, observe, finish };
}

test.each([
  ["other panel", "#other", passed],
  ["other panel violation", "#other", violation],
  ["reversed frames", "#inner > #outer > dialog", passed],
] as const)("a scan of the wrong area earns no report or Finding credit (%s)", (_, scope, row) => {
  const t = scope.includes(">")
    ? scanRun(
        { required: "button-name", frames: ["#outer", "#inner"], region: "dialog" },
        "#outer > #inner > dialog",
      )
    : scanRun();
  const id = t.observe({ ...cleanScan, scope, rules: [row, ...remaining] });
  t.finish(id);
  expect(evaluateRun(t.db, "trial", t.root).results[0]?.verdict).toBe("BLOCKED");
  expect(evidenceSource(t.db, t.root).read(id)).toMatchObject({ verdict: "BLOCKED", digest: "" });
});

const documentScan = { ...cleanScan, scope: "document" };
test.each([
  ["implicit scope", { ...documentScan, scope: undefined }],
  ["implicit version", { ...documentScan, version: undefined }],
  ["missing rules", { ...documentScan, rules: [passed] }],
  ["no applicable nodes", { ...documentScan, rules: [{ ...passed, count: 0 }, ...remaining] }],
  ["too many nodes", { ...documentScan, rules: [{ ...passed, count: 1000 }, ...remaining] }],
  ["duplicate outcome", { ...documentScan, rules: [passed, passed, ...remaining] }],
  ["conflicting outcome", { ...documentScan, rules: [passed, inactive("button-name"), ...remaining] }],
  ["unrecognized impact", { ...documentScan, rules: [{ ...passed, impact: "untrusted" }, ...remaining] }],
] as const)("a required document scan cannot rely on %s", (_, scan) => {
  const t = scanRun({ required: "button-name" }, "document");
  const id = t.observe(scan);
  t.finish(id);
  expect(evidenceSource(t.db, t.root).read(id)).toMatchObject({ verdict: "BLOCKED", digest: "" });
  expect(readRun(t.db, "trial").at(-2)).toMatchObject({ scan: { gap: "unavailable" } });
  expect(() => prepareBatch(t.db, t.root, id)).toThrow(/replay/);
});

const positions = Array.from({ length: 32 }, (_, i) => 12 + i);
const passSample = { ...passed, count: 34, targets: positions };
const missingLabel = inactive("label");
const slotted = { ...passed, impact: "critical", hint: "element 15", targets: [15] };
test.each([
  ["no violation positions", { ...violation, targets: [] }],
  ["short violation sample", { ...violation, count: 2 }],
  ["repeated position", { ...violation, count: 2, targets: [12, 12] }],
  ["wrong first position", { ...violation, hint: "element 40" }],
  ["document violation", { ...violation, hint: "document" }],
  ["unmatched hint", { ...passed, targets: [] }],
  ["impossible sample", { ...passed, targets: [12, 13] }],
  ["document with all positions", { ...passed, hint: "document" }],
  ["document with a full sample", { ...passSample, hint: "document" }],
  ["inapplicable with position", { ...missingLabel, targets: [12] }],
  ["inapplicable with hint", { ...missingLabel, hint: "element 12" }],
  ["oversized sample", { ...passSample, targets: [...positions, 44] }],
  ["zero position", { ...passed, targets: [0] }],
  ["oversized position", { ...passed, hint: "element 100000", targets: [100000] }],
] as const)("invalid scan positions cannot prove a pass or violation (%s)", (_, row) => {
  const t = scanRun();
  const rules = row.rule === "label" ? [passed, row, ...remaining.slice(1)] : [row, ...remaining];
  const id = t.observe({ ...cleanScan, rules });
  t.finish(id);
  expect(evaluateRun(t.db, "trial", t.root).results[0]?.verdict).toBe("BLOCKED");
  expect(readRun(t.db, "trial").at(-2)).toMatchObject({ scan: { gap: "unavailable" } });
});

function savedScanRun(change: (entry: Record<string, unknown>) => object) {
  const t = scanRun();
  const id = t.observe(cleanScan);
  t.finish(id);
  const entries = readRun(t.db, "trial").map(change);
  const copy = workspace();
  shot(copy.root);
  importRun(copy.db, "trial", entries);
  return { ...copy, id, entries };
}

test.each([
  ["private scope", { ...cleanScan, scope: "#untrusted-token" }],
  ["arbitrary scope", { ...cleanScan, scope: "untrusted text" }],
  ["unknown gap", { ...cleanScan, gap: "untrusted text" }],
  ["arbitrary hint", { ...cleanScan, rules: [{ ...passed, hint: "untrusted text" }, ...remaining] }],
  ["missing version", { scope: "#panel", rules: cleanScan.rules, gap: "" }],
  ["missing evidence", null],
] as const)("an old scan with %s stays readable without publishing or crediting it", async (_, scan) => {
  const { db, root, id, entries } = savedScanRun((e) => (e.kind === "observation" ? { ...e, scan } : e));
  const text = await report(["trial"], "", root);
  expect(text).not.toContain("untrusted text");
  expect(text).not.toContain("#untrusted-token");
  expect(text).toContain('"gap":"unavailable"');
  expect(evidenceSource(db, root).read(id)).toMatchObject({ verdict: "BLOCKED", digest: "" });
  expect(readRun(db, "trial").slice(0, -1)).toEqual(entries);
});

const scanBindings = [
  { problem: "a blank record", batch: { record: "" } },
  { problem: "a malformed record", batch: { record: "bad record" } },
  { problem: "no environment", batch: { environment: undefined } },
  { problem: "a malformed environment", batch: { environment: "invalid" } },
  { problem: "a different turn", batch: { turn: "s7" } },
  { problem: "a pre-issued batch", batch: { turn: "" }, valid: true },
  { problem: "a matching turn", batch: { turn: "s1" }, valid: true },
  { problem: "another rule", decision: { expected: "Accessibility label in #panel" } },
  { problem: "partial approval", decision: { expected: "Accessibility button-name in #panel only" } },
  { problem: "another source", decision: { source: "Suggestion" } },
  { problem: "another revision", decision: { revision: "def" } },
  { problem: "missing snapshot", batch: { snapshot_id: "" } },
  { problem: "another live Page", decision: { live: { ...markers, route: "/other" } } },
  { problem: "a child control", batch: { frame: "s1:f1" } },
  { problem: "no build", batch: { build: "" } },
  { problem: "mixed checks", batch: { verify_api: true } },
  { problem: "no scan request", batch: { scan: false } },
  { problem: "another operation", ops: ["wait"] },
];
test.each(
  scanBindings.flatMap(({ valid, ...binding }) => [
    { ...binding, row: passed, verdict: valid ? "PASS" : "BLOCKED" },
    { ...binding, row: violation, verdict: valid ? "FAIL" : "BLOCKED" },
  ]),
)(
  "a saved $row.outcome scan with $problem gives $verdict for reports and Findings",
  ({ decision, batch, ops = ["check"], row, verdict }) => {
    const { db, root, id, entries } = savedScanRun((original) => {
      const e = decode(original);
      if (e.kind === "decision") return { ...e, ...decision };
      if (e.kind === "batch") return { ...e, ...batch };
      if (e.kind === "began") return { ...e, ops, binding: { ...e.binding, ...batch } };
      if (e.kind === "observation")
        return {
          ...e,
          live_checked: true,
          scan: { ...cleanScan, rules: [row, ...remaining] },
          began: { ...e.began, ops, binding: { ...e.began.binding, ...batch } },
        };
      return original;
    });
    expect(evaluateRun(db, "trial", root).results[0]?.verdict).toBe(verdict);
    expect(evidenceSource(db, root).read(id)).toMatchObject({
      verdict,
      digest: verdict === "BLOCKED" ? "" : expect.stringMatching(/^[a-f0-9]{64}$/),
    });
    expect(readRun(db, "trial").slice(0, -1)).toEqual(entries);
  },
);

test("export refuses to drop a requested advisory scan with no saved result", () => {
  const { db, root } = workspace();
  startRun(db, "trial", { ...start, cases: [{ ...order, accessibility: {} }] }, root);
  const append = (data: unknown) => record(db, "trial", data, { workspace: root });
  const id = append([decision, { ...batch, scan: true, snapshot_id: "s1" }]).batch;
  const p = prepareBatch(db, root, id);
  expect(p.claim(["check"])).toBe(true);
  const journey = [captureStep({ op: "check", value: "visible" }, "/items", control(root))];
  p.observe(result(shot(root)), { journey });
  append(assess(id));
  expect(evaluateRun(db, "trial", root).results[0]?.verdict).toBe("PASS");
  expect(() => exportSpec(["spec", "trial"], root)).toThrow(/unsupported browser steps/i);
});

const contrast = { ...passed, rule: "color-contrast" };
const mixedRows = [
  violation,
  slotted,
  { ...contrast, hint: "element 15", targets: [15] },
  ...remaining.slice(0, 2),
];
const tooManyViolations = { ...violation, count: 33, targets: positions };
test.each([
  [
    "34 passes with 32 positions",
    [passSample, { ...passSample, rule: "color-contrast" }, ...remaining.slice(0, 2)],
    "",
    "PASS",
  ],
  [
    "last allowed position",
    [{ ...passed, hint: "element 99999", targets: [99999], count: 999 }, ...remaining],
    "",
    "PASS",
  ],
  ["unindexed document node", [{ ...passed, hint: "document", targets: [] }, ...remaining], "", "PASS"],
  [
    "an unindexed first node in a larger sample",
    [{ ...passSample, hint: "document", targets: positions.slice(1) }, ...remaining],
    "",
    "PASS",
  ],
  ["violation", [violation, ...remaining], "", "FAIL"],
  ["violation alongside a pass", mixedRows, "", "FAIL"],
  [
    "pass with manual review",
    [passed, { ...slotted, outcome: "manual review" }, ...remaining],
    "",
    "BLOCKED",
  ],
  ["no applicable control", [inactive("button-name"), ...remaining], "", "BLOCKED"],
  ["33 violations with 32 positions", [tooManyViolations, ...remaining], "truncated", "BLOCKED"],
  ["timeout", [], "timeout", "BLOCKED"],
] as const)("a browser scan preserves %s and grades only complete evidence", (_, rules, gap, verdict) => {
  const t = scanRun({ required: "button-name" }, "document");
  const scan = { ...documentScan, gap, rules };
  const id = t.observe(scan);
  t.finish(id);
  expect(evaluateRun(t.db, "trial", t.root).results[0]?.verdict).toBe(verdict);
  expect(evidenceSource(t.db, t.root).read(id)?.verdict).toBe(verdict);
  expect(readRun(t.db, "trial").at(-2)?.scan).toEqual(scan);
});

test.each([
  ["a different scanner", { ...cleanScan, version: "5" }],
  ["an unknown rule", { ...cleanScan, rules: [{ ...passed, rule: "unrecognized" }, ...remaining] }],
  ["negative count", { ...cleanScan, rules: [{ ...passed, count: -1 }, ...remaining] }],
  ["extra fields", { ...cleanScan, raw: true }],
] as const)("structurally invalid scans keep the claim locked (%s)", (_, scan) => {
  const t = scanRun();
  expect(() => t.observe(scan)).toThrow(/Invalid report fields/);
  const last = readRun(t.db, "trial").at(-1);
  expect(last).toMatchObject({ kind: "began", ops: ["check"] });
  expect(() => t.observe(cleanScan)).toThrow(/locked/);
});

test.each([
  ["missing scan", undefined, {}, "BLOCKED"],
  ["wrong route", cleanScan, { matched_route: "/elsewhere" }, "BLOCKED"],
  ["no picture", cleanScan, { screenshot_path: null }, "BLOCKED"],
  ["only a gap", { ...cleanScan, gap: "frames omitted" }, {}, "BLOCKED"],
  ["wrong scope", { ...cleanScan, scope: "#elsewhere", rules: mixedRows }, {}, "BLOCKED"],
  ["unsent scan", cleanScan, { ok: false, halted: "unsent", steps_completed: 0 }, "BLOCKED"],
  ["matching violation", { ...cleanScan, rules: mixedRows }, {}, "FAIL"],
] as const)("later passing scans cannot erase an earlier batch with %s", (_, scan, result, verdict) => {
  const t = scanRun();
  t.observe(cleanScan);
  t.observe(scan, result);
  const last = t.observe(cleanScan);
  t.finish(last);
  expect(evidenceSource(t.db, t.root).read(last)?.verdict).toBe(verdict);
});

test.each(["UI", "API"])("an invalid scan cannot hide an independent %s contradiction", (kind) => {
  const api = kind === "API" ? { method: "POST", path: "/items", status: 200 } : undefined;
  const t = scanRun(undefined, undefined, api);
  if (api) {
    const id = t.append({ ...batch, verify_api: true, snapshot_id: "s1" }).batch;
    const p = prepareBatch(t.db, t.root, id);
    expect(p.claim(["click"])).toBe(true);
    p.observe(result(shot(t.root)), { api: { status: 409 } });
  }
  const failed = { ok: false, check_failed: true, steps_completed: 0 };
  const last = t.observe({ ...cleanScan, scope: "#other" }, api ? {} : failed);
  t.finish(last, api ? {} : { conclusion: "contradiction", actual: "Submit absent" });
  expect(evidenceSource(t.db, t.root).read(last)?.verdict).toBe("FAIL");
});

test.each([
  ["#outer > #inner > dialog", { frames: ["#outer", "#inner"], region: "dialog" }],
  ["#a > #b > #c > #d > document", { frames: ["#a", "#b", "#c", "#d"] }],
] as const)("a valid scan in %s keeps its original Finding evidence after import", (scope, area) => {
  const t = scanRun({ required: "button-name", ...area }, scope);
  const id = t.observe({ ...cleanScan, scope });
  t.finish(id);
  const original = evidenceSource(t.db, t.root).read(id);
  expect(original).toMatchObject({ verdict: "PASS", digest: expect.stringMatching(/^[a-f0-9]{64}$/) });
  const copy = workspace();
  shot(copy.root);
  importRun(copy.db, "trial", readRun(t.db, "trial"));
  expect(evidenceSource(copy.db, copy.root).read(id)).toEqual(original);
});

test("startCheck resolves configured context_markers and validates start overrides", () => {
  const { db, root } = workspace();
  const configPath = join(root, ".dokimos/config.toml");
  writeFileSync(
    configPath,
    `[app]\nbase_url="https://app.example.test"\n[start_check]\npath="/home"\nrole=["#role","Nurse"]\n[start_check.context_markers]\nclinic=["#clinic","Clinic East"]\nenvironment=["#env","Staging"]\n`,
    { mode: 0o600 },
  );
  const cfg = loadConfig(configPath);
  startRun(db, "r1", { ...start, start_check: { context_markers: { clinic: "Clinic West" } } }, root);
  expect(startCheck(db, "r1", cfg)).toEqual({
    path: "/home",
    fields: [
      { name: "role", marker: ["#role", "Nurse"] },
      { name: "clinic", marker: ["#clinic", "Clinic West"] },
      { name: "environment", marker: ["#env", "Staging"] },
    ],
  });
  expect(() =>
    startRun(db, "r2", { ...start, start_check: { context_markers: { region: "North" } } }, root),
  ).toThrow(/Configure each context marker in \[start_check\.context_markers\]/);
});

test("a user clarification does not silently discharge a different original requirement", async () => {
  const { root, db } = workspace();
  const criteria = ["Shipping is free"];
  const expectation = {
    origin: "user",
    expected: decision.expected,
    source: decision.source,
    obligations: ["REQ1"],
  };
  startRun(db, "trial", { ...start, criteria, cases: [{ ...order, criteria, expectation }] }, root);
  const append = (data: unknown) => record(db, "trial", data, { workspace: root });
  const id = append([decision, batch]).batch;
  const p = prepareBatch(db, root, id);
  p.claim(["check"]);
  p.observe(result(shot(root)));
  append(assess(id));
  const text = await report(["trial"], "", root);
  expect(text).toContain("Ticket verdict BLOCKED");
  expect(text).toContain("Shipping is free uncovered");
});
