import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, readFileSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { PNG } from "pngjs";
import { parse } from "valibot";
import { expect, onTestFinished, test } from "vitest";
import { act } from "../src/core/models.ts";
import { active, admissionRefusal, admit, type Case, decode } from "../src/core/report/index.ts";
import { connectLedger } from "../src/store/db.ts";
import {
  evaluateRun,
  nextCheck,
  planBatch,
  prepareBatch,
  readRun,
  record,
  startRun,
} from "../src/store/report.ts";
import { itemsResult } from "./plan-observation.ts";

const run = "faults";
const expected = "Items visible";
const decision = (id: string, attempt = 1) => ({
  kind: "decision",
  case: id,
  attempt,
  note: "Viewer verified",
  rule: "Current",
  source: "User this run",
  expected,
  authorized: true,
  verified: true,
});
const batch = (id: string, attempt = 1) => ({
  kind: "batch",
  case: id,
  attempt,
  record: id,
  revision: "abc",
});
function trial(opening = {}, variants: Record<string, Partial<Case>> = {}) {
  const workspace = mkdtempSync(join(tmpdir(), "faults-"));
  const dir = join(workspace, ".dokimos");
  mkdirSync(join(dir, "runs", run), { mode: 0o700, recursive: true });
  writeFileSync(join(dir, "config.toml"), '[app]\nbase_url="https://app.test"\n', { mode: 0o600 });
  const db = connectLedger(join(dir, "ledger.db"));
  onTestFinished(() => {
    db.close();
    rmSync(workspace, { recursive: true, force: true });
  });
  const selected = ["A", "B", "check", "C", "next", "other"];
  const criteria = [expected];
  const cases = selected.map((id) => ({
    id,
    intent: "CHECK BEHAVIOR",
    pages: [id === "other" ? "/basket" : "/items"],
    criteria,
    prerequisites: ["Viewer"],
    ...variants[id],
  }));
  const pages = [...new Set(cases.flatMap((c) => c.pages))];
  const start = { kind: "start", command: "test", ticket: "ABC-1", pages };
  const { started_ms } = startRun(
    db,
    run,
    { ...start, cases, selected, criteria, ...opening },
    workspace,
    () => 1000,
  );
  const append = (data: unknown, at = started_ms) => record(db, run, data, { workspace, now: () => at });
  const journal = () => readRun(db, run);
  const grade = (id: string) => evaluateRun(db, run, workspace).results.find((r) => r.c.id === id)?.verdict;
  function fault(id: string, category = "automation", attempt = 1, cause = "renderer") {
    append(decision(id, attempt));
    append({ ...classification(id, category), attempt, cause });
  }
  function check(
    data: unknown,
    { route = "/items", errors = 0, color = 0, generation = 0, fail = false } = {},
  ) {
    const id = append(data).batch;
    const live = prepareBatch(db, workspace, id);
    const cmd = generation
      ? parse(act, { steps: [{ op: "check", target: "#items", value: "text=Items" }] })
      : undefined;
    expect(live.claim(["check"], cmd)).toBe(true);
    const screenshot_path = join(".dokimos/runs", run, `${id}.png`);
    const image = new PNG({ width: 1, height: 1 });
    image.data.fill(color);
    image.data[3] = 255;
    writeFileSync(join(workspace, screenshot_path), PNG.sync.write(image), { mode: 0o600 });
    const result = itemsResult(screenshot_path, route, { errors, fail });
    live.observe(result, generation ? { live_checked: true, generation } : {});
    return id;
  }
  function assess({
    id = "check",
    attempt = 1,
    route = "/items",
    revision = "abc",
    fail = false,
    claim = {},
  } = {}) {
    const issued = { ...batch(id, attempt), revision };
    const result = check([decision(id, attempt), issued], { route, fail });
    append({
      ...assessment(result),
      case: id,
      attempt,
      conclusion: fail ? "contradiction" : "match",
      actual: fail ? "Items missing" : expected,
      ...claim,
    });
    return result;
  }
  return { db, workspace, started_ms, append, fault, assess, journal, grade, check };
}
const classification = (id: string, category: string) => ({
  kind: "fault",
  case: id,
  attempt: 1,
  category,
  cause: "renderer",
  basis: "Browser stopped",
  independent_evidence: "Browser log",
});
const assessment = (id: string) => ({
  kind: "assessment",
  case: "check",
  attempt: 1,
  batch: id,
  actual: expected,
  decisive: true,
  conclusion: "match",
});

test.each([
  { reason: "a different Page", route: "/basket" },
  { reason: "unknown relevance", claim: { relevance: "unknown" } },
  { reason: "an uncertain conclusion", claim: { conclusion: "uncertain" } },
])("$reason cannot interrupt an automation streak", ({ route, claim }) => {
  const t = trial();
  t.fault("A");
  t.fault("B");
  t.assess({ route, claim });
  t.fault("C");
  expect(t.grade("check")).toBe("BLOCKED");
  const before = t.journal();
  expect(() => t.append(decision("next"))).toThrow(/automation faults.*Page.*report RUN/);
  expect(t.journal()).toEqual(before);
  expect(t.append(decision("other")).entry).toBe(before.length + 1);
});

test("reopening a requirement withdraws current credit without fusing earlier environment faults", () => {
  const t = trial({ gaps: ["Role"], requirements: { g1: "check" } });
  const answer = {
    kind: "review",
    item: "g1",
    source: "user",
    reference: "Viewer rule",
    evidence: "Viewer",
    resolved: ["Role"],
  };
  const first = t.append(answer);
  t.fault("A", "environment");
  t.fault("B", "environment");
  t.assess();
  t.fault("C", "environment");
  expect(t.grade("check")).toBe("PASS");
  const amendment = t.append({
    kind: "review",
    item: "g1",
    source: "correction",
    reference: `${run}:${first.entry}`,
    evidence: "Role changed",
  });
  expect(t.grade("check")).toBe("BLOCKED");
  t.append({ ...answer, after: amendment.entry });
  expect(t.grade("check")).toBe("BLOCKED");
  expect(t.append(decision("next")).entry).toBe(amendment.entry + 2);
});

test.each(["none", "two", "independent", "other Page", "safety"])(
  "admission can decide without reading screenshots for %s",
  (kind) => {
    const t = trial();
    if (kind !== "none") {
      t.fault("A");
      t.fault("B");
    }
    t.assess();
    if (kind === "independent" || kind === "safety") t.fault("C", kind);
    if (kind === "other Page") t.fault("C");
    const s = active(t.journal().map(decode), run);
    const next = decision(kind === "other Page" ? "other" : "next");
    const check = () =>
      admit(s, decode(next), () => {
        throw new Error("Unexpected proof read");
      });
    if (kind === "safety") expect(check).toThrow(/safety fault stops the run.*report RUN/i);
    else expect(check).not.toThrow();
  },
);

test.each([true, false])(
  "a supporting review counts through the next decision only (immediate %s)",
  (immediate) => {
    const t = trial();
    t.fault("A", "environment");
    t.fault("B", "environment");
    const initial = t.check([decision("check"), batch("check")], { errors: 1 });
    const last = t.check(batch("check"));
    const activity = `console in ${initial}`;
    const evidence = `Independent check explains ${activity}`;
    t.append({ ...assessment(last), independent_evidence: evidence });
    expect(t.grade("check")).toBe("BLOCKED");
    if (!immediate) t.append(decision("other"));
    const answer = t.append({
      kind: "review",
      source: "observation",
      reference: last,
      resolved: [activity],
      evidence,
    });
    expect(t.grade("check")).toBe("PASS");
    t.append({
      kind: "review",
      source: "correction",
      reference: `${run}:${answer.entry}`,
      evidence: "Reopen",
    });
    expect(t.grade("check")).toBe("BLOCKED");
    t.fault("C", "environment");
    if (immediate) expect(t.append(decision("next")).entry).toBe(answer.entry + 4);
    else expect(() => t.append(decision("next"))).toThrow(/stops the run/);
  },
);

test.each(["saved", "in-call"])("%s batches can start only once and only while proof remains", (mode) => {
  const t = trial();
  t.fault("A");
  t.fault("B");
  const earlier = t.assess();
  t.fault("C");
  const data = [decision("next"), batch("next")];
  const pending =
    mode === "saved"
      ? prepareBatch(t.db, t.workspace, t.append(data).batch)
      : planBatch(t.db, t.workspace, run, { data, turn: "s1" });
  const before = t.journal();
  const proof = join(t.workspace, ".dokimos/runs", run, `${earlier}.png`);
  renameSync(proof, `${proof}.moved`);
  assert.throws(
    () => pending.claim(["check"]),
    (error) => /automation faults.*Page.*report RUN/.test(admissionRefusal(error) ?? ""),
  );
  expect(t.journal()).toEqual(before);
  renameSync(`${proof}.moved`, proof);
  expect(pending.claim(["check"])).toBe(true);
  expect(pending.claim(["check"])).toBe(false);
  const added = t
    .journal()
    .slice(before.length)
    .map((e) => e.kind);
  expect(added).toEqual(mode === "saved" ? ["began"] : ["decision", "batch", "began"]);
});

test("a replaced transition diff blocks both saved and in-call plans without spending a batch", () => {
  const t = trial({}, { check: { transition: true } });
  t.fault("A");
  t.fault("B");
  const first = t.check([decision("check"), batch("check")]);
  const last = t.check(batch("check"), { color: 255 });
  t.append(assessment(last));
  t.fault("C");
  expect(t.grade("check")).toBe("PASS");
  const before = t.journal();
  const data = [decision("next"), batch("next")];
  const plan = () => planBatch(t.db, t.workspace, run, { data, turn: "s1" });
  expect(() => admit(active(before.map(decode), run), decode(decision("next")))).toThrow(/automation/);
  const pending = plan();
  expect(pending.batch.case).toBe("next");
  const diff = join(t.workspace, String(before.find((e) => e.diff_path)?.diff_path));
  const original = readFileSync(diff);
  const otherImage = readFileSync(join(t.workspace, ".dokimos/runs", run, `${first}.png`));
  writeFileSync(diff, otherImage);
  expect(t.grade("check")).toBe("BLOCKED");
  expect(() => pending.claim(["check"])).toThrow(/automation/);
  expect(plan).toThrow(/automation/);
  expect(() => t.append(data)).toThrow(/automation/);
  expect(t.journal()).toEqual(before);
  writeFileSync(diff, original);
  const writer = connectLedger(join(t.workspace, ".dokimos/ledger.db"));
  onTestFinished(() => {
    writer.close();
  });
  const fresh = planBatch(writer, t.workspace, run, { data, turn: "s2" });
  expect(fresh.claim(["check"])).toBe(true);
  writeFileSync(diff, otherImage);
  expect(pending.claim(["check"])).toBe(false);
  expect(fresh.claim(["check"])).toBe(false);
  expect(
    t
      .journal()
      .slice(before.length)
      .map((e) => e.kind),
  ).toEqual(["decision", "batch", "began"]);
});

test("continuing an intermittent check rechecks missing proof before issuing the next attempt", () => {
  const t = trial({}, { next: { intent: "REPRODUCE" } });
  t.fault("A");
  t.fault("B");
  const earlier = t.assess();
  t.fault("C");
  const sample = {
    ...decision("next"),
    conditions: "Viewer signed in",
    checkpoint: "Items visible",
    live: {
      account: ["#account", "Someone"],
      context: { scope: ["#agency", "Agency"] },
      role: ["#role", "Viewer"],
      ready: ["h1", "Items"],
      route: "/items",
    },
    revision: "abc",
    intermittent: {
      frequency: "Once per refresh",
      trigger: "Refresh",
      impact: "Items disappear",
      independence: "New data",
      threshold: 2,
      rationale: "Compare two samples",
      generation: ["#cycle", "1"],
      revision: "#revision",
      target: "#items",
      value: "text=Items",
    },
  };
  const id = t.check([sample, { ...batch("next"), snapshot_id: "s1" }], { generation: 1 });
  const before = t.journal();
  const path = join(t.workspace, ".dokimos/runs", run, `${earlier}.png`);
  renameSync(path, `${path}.moved`);
  const resume = () => nextCheck(t.db, t.workspace, id);
  expect(resume).toThrow(/automation/);
  expect(t.journal()).toEqual(before);
  renameSync(`${path}.moved`, path);
  expect(resume()?.batch).toMatchObject({ case: "next", attempt: 2 });
  expect(resume).toThrow(/replay/);
  expect(
    t
      .journal()
      .slice(before.length)
      .map((e) => e.kind),
  ).toEqual(["decision", "batch"]);
});

test.each([true, false])(
  "a retry needs its own supported result after a confirmed failure (fails again %s)",
  (fail) => {
    const t = trial();
    t.fault("A");
    t.fault("B");
    t.assess({ fail: true });
    t.fault("C");
    t.fault("A", "automation", 2);
    t.assess({ attempt: 2, fail });
    t.fault("B", "automation", 2);
    expect(t.grade("check")).toBe("FAIL");
    const next = () => t.append(decision("next"));
    if (fail) expect(next).not.toThrow();
    else expect(next).toThrow(/automation/);
  },
);

test.each([
  { mode: "component", fail: false },
  { mode: "component", fail: true },
  { mode: "single", fail: false },
  { mode: "single", fail: true },
])(
  "a new $mode revision changes current credit without joining old faults (failure $fail)",
  ({ mode, fail }) => {
    const scope = { dependencies: ["ui"] };
    const t = trial({}, mode === "component" ? { check: scope, next: scope } : {});
    function deploy(revision: string) {
      if (mode !== "component") return;
      const began = t
        .journal()
        .map(decode)
        .findLast((e) => e.kind === "began");
      const observed_ms = began?.at ?? t.started_ms;
      const component = {
        component: "ui",
        source: "user",
        observed_ms,
        environment: "https://app.test",
        revision,
        correction: revision === "abc" ? "" : "fix",
      };
      t.append({ kind: "deployment", reason: "change", components: [component] }, observed_ms);
    }
    deploy("abc");
    t.fault("A", "environment");
    t.fault("B", "environment");
    t.assess({ fail });
    t.fault("C", "environment");
    expect(t.grade("check")).toBe(fail ? "FAIL" : "PASS");
    deploy("def");
    t.assess({ id: "next", revision: "def" });
    expect(t.grade("check")).toBe("BLOCKED");
    expect(t.grade("next")).toBe("PASS");
  },
);

const review = {
  kind: "review",
  reset_id: "a".repeat(16),
  counts: { unassigned_http: 1 },
  evidence: "Independent page reload",
};

test.each(["Pages", "unplaced cases"])(
  "unknown faults across three %s stop reviews until reclassified",
  (scope) => {
    const unplaced = { pages: [] };
    const t = trial(
      {},
      scope === "Pages"
        ? { B: { pages: ["/basket"] }, C: { pages: ["/cart"] } }
        : { A: unplaced, B: unplaced, C: unplaced },
    );
    t.fault("A", "unknown");
    t.fault("B", "unknown");
    t.assess({ claim: { relevance: "unknown" } });
    t.fault("C", "unknown", 1, "connection");
    const before = t.journal();
    expect(() => t.append(decision("other"))).toThrow(/unknown fault.*stops the run.*report RUN/i);
    expect(() => t.append(review)).toThrow(/stops the run/);
    expect(t.journal()).toEqual(before);
    t.append(classification("C", "independent"));
    expect(t.append(review).entry).toBe(before.length + 2);
    expect(() => t.append(decision("A", 2))).toThrow(/Unknown fault.*case.*report RUN/);
    expect(t.append(decision("next")).entry).toBe(before.length + 3);
  },
);

test.each(["automation", "environment"])("%s needs a shared cause on three distinct cases", (category) => {
  const t = trial();
  t.fault("A", category, 1, "connection");
  t.fault("B", category, 1, "connection");
  t.fault("C", category);
  t.fault("C", category, 2);
  t.fault("B", category, 2);
  t.fault("A", category, 2);
  const before = t.journal();
  expect(() => t.append(decision("next"))).toThrow(
    category === "automation" ? /automation/ : /stops the run/,
  );
  if (category === "automation") expect(t.append(review).entry).toBe(before.length + 1);
  else expect(() => t.append(review)).toThrow(/environment fault.*stops the run.*report RUN/i);
});

test("a supported result on a different Page separates unknown faults while the faulty cases stay blocked", () => {
  const t = trial({}, { B: { pages: ["/cart"] }, C: { pages: ["/checkout"] } });
  t.fault("A", "unknown");
  t.fault("B", "unknown");
  t.assess({ id: "other", route: "/basket" });
  t.fault("C", "unknown");
  expect(t.grade("other")).toBe("PASS");
  expect(() => t.append(decision("A", 2))).toThrow(/Unknown fault/);
  expect(() => t.append(decision("next"))).not.toThrow();
});

test.each([true, false])(
  "a retry supports an opening answer and interrupts a fault streak only on the same record (same %s)",
  (same) => {
    const t = trial({ gaps: ["Items shown?"], observations: { g1: "check" } });
    t.fault("A");
    t.fault("B");
    const initial = t.check([decision("check"), batch("check")], { errors: 1 });
    t.append(assessment(initial));
    const retry = t.check([
      decision("check", 2),
      { ...batch("check", 2), record: same ? "check" : "changed" },
    ]);
    t.append({ ...assessment(retry), attempt: 2 });
    const state = active(t.journal().map(decode), run);
    expect(() =>
      admit(state, decode(decision("next")), () => {
        throw new Error("No third fault requires a proof read");
      }),
    ).not.toThrow();
    const answer = () =>
      t.append({
        kind: "review",
        item: "g1",
        source: "observation",
        reference: retry,
        evidence: expected,
        resolved: ["Items shown?"],
      });
    if (same) expect(answer).not.toThrow();
    else expect(answer).toThrow(/passing observation/);
    t.fault("C");
    const issue = () => t.append([decision("next"), batch("next")]).batch;
    if (!same) {
      expect(issue).toThrow(/automation faults/);
      return;
    }
    const pending = prepareBatch(t.db, t.workspace, issue());
    const path = join(t.workspace, ".dokimos/runs", run, `${initial}.png`);
    renameSync(path, `${path}.moved`);
    expect(() => pending.claim(["check"])).toThrow(/automation faults/);
    renameSync(`${path}.moved`, path);
    expect(pending.claim(["check"])).toBe(true);
  },
);
