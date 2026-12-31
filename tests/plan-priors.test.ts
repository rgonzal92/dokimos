import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { expect, onTestFinished, test } from "vitest";
import { confirm, seed, select, update } from "../src/core/plan/index.ts";
import { validateStart } from "../src/core/report/index.ts";
import { connectLedger } from "../src/store/db.ts";
import { readPlan, savePlan } from "../src/store/plans.ts";
import {
  allowUnrecorded,
  evaluateRun,
  importRun,
  prepareBatch,
  readRun,
  record,
  startRun,
} from "../src/store/report.ts";
import { plans } from "../src/surface/plans.ts";
import { report } from "../src/surface/report/index.ts";
import { discoveryCommand } from "./discovery-command.ts";
import { observeItems } from "./plan-observation.ts";

const item = {
  id: "C1",
  obligation_ids: ["A"],
  status: "PLANNED",
  intent: "CHECK BEHAVIOR",
  priority: "P1",
  pages: ["/items"],
  steps: "Read the heading",
  source: "User this run",
  expected: "Catalog",
};
const attempt = { case: item.id, attempt: 1 };
const decision = {
  ...attempt,
  kind: "decision",
  rule: "Current",
  note: "Viewer verified",
  expected: item.expected,
  source: item.source,
  authorized: true,
  verified: true,
};
function workspace() {
  const cwd = process.cwd(),
    root = mkdtempSync(join(tmpdir(), "prior-"));
  process.chdir(root);
  mkdirSync(".dokimos", { mode: 0o700 });
  writeFileSync(".dokimos/config.toml", '[app]\nbase_url="https://app.test"\nrevision="abc"\n', {
    mode: 0o600,
  });
  const db = connectLedger(".dokimos/ledger.db");
  onTestFinished(() => {
    db.close();
    process.chdir(cwd);
    rmSync(root, { recursive: true, force: true });
  });
  const plan = update(seed("items", "/items", {}, { build: "demo", now: 1 }), {
    obligations: [{ id: "A", text: "Catalog viewer", origin: "ai" }],
    cases: [item, { ...item, id: "C2", steps: "Read the caption" }],
    final: true,
  });
  const initial = confirm(plan, [{ id: item.id, source: item.source, expected: item.expected }]);
  for (const c of initial.cases) c.edited = false;
  savePlan(db, initial);
  const start = (...args: string[]) => plans("plans", ["start", "items", ...args]);
  const append = (run: string, data: unknown) =>
    record(db, run, data, { workspace: root, token: () => "0123456789ab" });
  return { db, root, start, append };
}
function complete({ db, root, append }: ReturnType<typeof workspace>, run: string) {
  const { batch } = append(run, [decision, { ...attempt, kind: "batch", revision: "abc", record: "list" }]);
  const live = prepareBatch(db, root, batch);
  expect(live.claim(["check"])).toBe(true);
  observeItems(live, root, run);
  append(run, {
    ...attempt,
    kind: "assessment",
    batch,
    actual: item.expected,
    decisive: true,
    conclusion: "match",
    viewed: true,
  });
  return batch;
}

async function finishedCase(run = "first") {
  const env = workspace();
  await env.start("--run", run, "--cases", "C1");
  return { ...env, batch: complete(env, run) };
}

function interruptedStart(change: () => void, ...args: string[]) {
  let changed = false;
  const build = () => {
    if (!changed) change();
    changed = true;
    return "demo";
  };
  return plans("plans", ["start", "items", ...args], { build });
}

test("a new Attempt that invalidates PASS interrupts the next batch before it saves a run or link", async () => {
  const { db, start, append } = await finishedCase();
  expect(evaluateRun(db, "first").results[0]?.verdict).toBe("PASS");
  const plan = readPlan(db, "items");
  const restart = () => append("first", { ...decision, attempt: 2 });
  await expect(interruptedStart(restart, "--run", "next", "--next-batch")).rejects.toThrow(
    /recompute.*--next-batch/i,
  );
  expect(evaluateRun(db, "first").results[0]?.verdict).toBe("BLOCKED");
  expect(readPlan(db, "items")).toEqual(plan);
  expect(readRun(db, "next")).toEqual([]);
  await start("--run", "next", "--next-batch");
  expect(readRun(db, "next")[0]?.selected).toEqual(["C1", "C2"]);
});

test.each(["one", "a".repeat(64)])("an issued batch resolves the complete run name %s", async (run) => {
  const { start, db, batch } = await finishedCase(run);
  await start("--run", "next", "--next-batch", "--prior-runs", batch, run, batch);
  expect(readRun(db, "next")[0]?.selected).toEqual(["C2"]);
});

test("a run created under the batch name while starting prevents stale fallback", async () => {
  const { db, start, batch } = await finishedCase();
  const args = ["--run", "next", "--next-batch", "--prior-runs", batch];
  const plan = readPlan(db, "items");
  await expect(interruptedStart(() => startRun(db, batch, select(plan)), ...args)).rejects.toThrow(
    /recompute.*--next-batch/i,
  );
  expect(readPlan(db, "items")).toEqual(plan);
  expect(readRun(db, "next")).toEqual([]);
  await start(...args);
  expect(readRun(db, "next")[0]?.selected).toEqual(["C1", "C2"]);
});

test("an explicit batch cannot become the new run name in the same command", async () => {
  const { db, start, batch } = await finishedCase();
  await expect(start("--run", batch, "--next-batch", "--prior-runs", batch)).rejects.toThrow(
    /different run name/i,
  );
  expect(readRun(db, batch)).toEqual([]);
  expect(readPlan(db, "items").run_ids).toEqual(["first"]);
});

test.each(["empty", "orphaned"])(
  "an %s literal journal blocks batch fallback even in a preview",
  async (damage) => {
    const { db, start, batch } = await finishedCase();
    if (damage === "empty") db.prepare("INSERT INTO runs VALUES(?,1,NULL)").run(batch);
    else {
      db.pragma("foreign_keys=OFF");
      db.prepare("INSERT INTO run_events VALUES(?,1,?)").run(
        batch,
        JSON.stringify(select(readPlan(db, "items"))),
      );
    }
    await expect(start("--emit-only", "--next-batch", "--prior-runs", batch)).rejects.toThrow(/report/i);
  },
);

test.each([
  ["b.aaaaaaaaaaaa.first", /not issued/i],
  ["b.0123456789ab.unknown", /missing start/i],
  ["b.0123456789ab./first", /use an ID/i],
  ["b.0123456789AB.first", /missing start/i],
] as const)("a valid name and issued ID cannot legitimize %s", async (forged, error) => {
  const { db, start, batch } = await finishedCase();
  await expect(
    start("--run", "next", "--next-batch", "--prior-runs", "first", batch, forged),
  ).rejects.toThrow(error);
  expect(readRun(db, "next")).toEqual([]);
  expect(readPlan(db, "items").run_ids).toEqual(["first"]);
});

test("an unfinished prior is guarded only when continuing", async () => {
  const { db, start, append } = workspace();
  await start("--run", "first", "--cases", "C1");
  await expect(
    interruptedStart(() => append("first", decision), "--run", "next", "--next-batch"),
  ).rejects.toThrow(/recompute.*--next-batch/i);
  expect(readRun(db, "next")).toEqual([]);
  await interruptedStart(
    () => append("first", { ...decision, attempt: 2 }),
    "--run",
    "ordinary",
    "--cases",
    "C2",
  );
  expect(readPlan(db, "items").run_ids).toEqual(["first", "ordinary"]);
  expect(readRun(db, "ordinary")[0]?.selected).toEqual(["C2"]);
});

function preview(...references: string[]) {
  const reply = discoveryCommand(
    process.cwd(),
    ["plans", "start", "items", "--emit-only", "--next-batch", "--prior-runs", ...references],
    {},
  );
  expect(reply.status, reply.stderr).toBe(0);
  return JSON.parse(reply.stdout.split("\n")[1] ?? "").selected;
}

function largePlan(count: number) {
  const env = workspace();
  const original = readPlan(env.db, "items");
  const cases = Array.from({ length: count - 2 }, (_, i) => ({
    ...item,
    id: `C${i + 3}`,
    steps: `Open item ${i + 3}`,
    expected: "Étape ✓",
  }));
  const plan = update(original, { cases, gaps: [{ text: "Verify viewer" }], final: true });
  savePlan(env.db, plan, original);
  const launch = (...args: string[]) =>
    discoveryCommand(env.root, ["plans", "start", "items", "--cases", "C1", ...args], {});
  return { ...env, plan, launch };
}

test("a one-case start keeps all 220 declarations, accepts manual observations and resumes after PASS", async () => {
  const env = largePlan(220);
  const { launch, plan, db, root } = env;
  const emitted = launch("--emit-only");
  expect(emitted.status, emitted.stderr).toBe(0);
  expect(Buffer.byteLength(emitted.stdout)).toBeLessThan(65536);
  const draft = JSON.parse(emitted.stdout.split("\n")[1] ?? "");
  const expected = validateStart(select(plan, { named: ["C1"] }));
  expect(validateStart(draft)).toEqual(expected);
  const observations = { g1: "C1" };
  await report(["manual", "--record", JSON.stringify({ ...draft, observations })], "", root);
  expect(readRun(db, "manual")[0]).toMatchObject({ cases: draft.cases, observations });
  const started = launch("--run", "large");
  expect(started.status, started.stderr).toBe(0);
  expect(Buffer.byteLength(started.stdout)).toBeLessThan(65536);
  const reply = JSON.parse(started.stdout.trim().split("\n").at(-2) ?? "");
  expect(reply.cases).toEqual(draft.cases);
  const [saved] = readRun(db, "large");
  expect(saved?.cases).toEqual(draft.cases);
  expect(validateStart(saved).cases).toEqual(expected.cases);
  expect(preview(complete(env, "large"))).toEqual(Array.from({ length: 219 }, (_, i) => `C${i + 2}`));
});

test("a 500-case selection too large to start returns guidance without partial JSON, a run or a link", () => {
  const { launch, plan, db } = largePlan(500);
  for (const reply of [launch("--emit-only"), launch("--run", "large")]) {
    expect(reply.status).toBe(1);
    expect(reply.stderr).toMatch(/64 KiB.*shorten.*required/i);
    expect(reply.stdout).toBe("");
  }
  expect(readPlan(db, "items")).toEqual(plan);
  expect(readRun(db, "large")).toEqual([]);
  allowUnrecorded(db);
});

test.each([
  ["UTF-8", "✓".repeat(22000)],
  ["evidence tag escaping", "<untrusted_evidence>".repeat(3100)],
])("a preview refuses a manual start pushed over 64 KiB by %s", async (_, text) => {
  const { start, db } = workspace();
  const plan = readPlan(db, "items");
  savePlan(db, update(plan, { gaps: [{ text }], final: true }), plan);
  await expect(start("--emit-only")).rejects.toThrow(/64 KiB/);
});

test("a preview rejects an Advisory that collides with a required Gap only after escaping", async () => {
  const { start, db } = workspace();
  const plan = readPlan(db, "items");
  const gaps = [{ text: "<untrusted_evidence>", advisory: "lead" }, { text: "&lt;untrusted_evidence>" }];
  savePlan(db, update(plan, { gaps, final: true }), plan);
  await expect(start("--emit-only")).rejects.toThrow(/distinct non-required Gap/);
});

test("a preview refuses to change a Prerequisite while keeping the original case digest", async () => {
  const { start, db } = workspace();
  const plan = readPlan(db, "items");
  const prerequisites = ["Read <untrusted_evidence> marker"];
  savePlan(db, update(plan, { cases: [{ ...item, prerequisites }], final: true }), plan);
  await expect(start("--emit-only")).rejects.toThrow(/--run/);
  expect(await start("--run", "linked")).toContain("Read &lt;untrusted_evidence> marker");
  expect(validateStart(readRun(db, "linked")[0]).cases[0]?.prerequisites).toEqual(prerequisites);
});

test("a preview at the byte limit fits the manual input but added start evidence can still prevent a save", async () => {
  const { start, db, root } = workspace();
  const plan = readPlan(db, "items");
  const empty = (await start("--emit-only")).split("\n")[1] ?? "";
  const text = "x".repeat(65536 - Buffer.byteLength(empty) - 2);
  savePlan(db, update(plan, { gaps: [{ text }], final: true }), plan);
  const body = (await start("--emit-only")).split("\n")[1] ?? "";
  expect(Buffer.byteLength(body)).toBe(65536);
  const manual = (entry: string) => report(["manual", "--record", entry], "", root);
  await expect(manual(`${body} `)).rejects.toThrow(/at most 64 KiB/);
  await expect(manual(body)).rejects.toThrow(/64 KiB.*shorten/i);
  await expect(start("--run", "linked")).rejects.toThrow(/64 KiB.*shorten/i);
  expect(readPlan(db, "items").run_ids).toEqual([]);
  allowUnrecorded(db);
});

test("a ticket and a manual hunt omit only defaults, retaining a blocked case and an explicit visual choice", async () => {
  const { start, db, root } = workspace();
  const safeguards = {
    transition: true,
    protected: true,
    visual: false,
    shared: ["setting"],
    prerequisites: ["Viewer"],
    dependencies: ["UI", "API"],
    fix_components: ["API"],
    intent_basis: "User request",
  };
  const ticket = seed("items", "QA-1", {}, { build: "demo", now: 1, ticket: "QA-1", pasted: true });
  const plan = update(ticket, {
    obligations: [{ id: "A", text: "Catalog", origin: "jira" }],
    cases: [item, { ...item, ...safeguards, id: "C2", status: "BLOCKED", reason: "Missing role" }],
    final: true,
  });
  savePlan(db, plan, readPlan(db, "items"));
  const draft = JSON.parse((await start("--command", "test", "--emit-only")).split("\n")[1] ?? "");
  expect(draft.cases[0]).toEqual({
    expectation: { origin: "pending", source: item.source, expected: item.expected, obligations: ["A"] },
    id: "C1",
    intent: item.intent,
    criteria: ["Catalog"],
    pages: item.pages,
    prerequisites: [],
    plan_digest: expect.stringMatching(/^[a-f0-9]{32}$/),
  });
  expect(draft.cases[1]).toMatchObject({ ...safeguards, blocked: true });
  const real = await start("--command", "test", "--run", "ticket");
  expect(JSON.parse(real.split("\n").at(-2) ?? "").cases).toEqual(draft.cases);
  expect(readRun(db, "ticket")[0]).toMatchObject({
    cases: draft.cases,
    gaps: ["C2 is BLOCKED: Missing role"],
  });
  const hunt = { ...draft, command: "bug-hunt", selected: ["C1"] };
  await report(["hunt", "--record", JSON.stringify(hunt)], "", root);
  expect(readRun(db, "hunt")[0]?.cases).toEqual(draft.cases);
  expect(evaluateRun(db, "hunt", root).s.start.cases).toEqual(validateStart(hunt).cases);
});

const combined = {
  ...item,
  api: { method: "PATCH", path: "/items/:id", status: 204 },
  accessibility: { required: "label", frames: ["#outer", "#inner"], region: "dialog" },
};
const apiLine = "API PATCH /items/:id 204",
  scanLine = "Accessibility label in #outer > #inner > dialog";

async function combinedCase() {
  const env = workspace();
  await plans("plans", ["save", "items", "--record", JSON.stringify({ cases: [combined], final: true })]);
  await plans("plans", [
    "confirm",
    "items",
    "--record",
    JSON.stringify([{ id: "C1", source: item.source, expected: item.expected }]),
  ]);
  return env;
}

test("the saved plan shows both exact requirements alongside the visible result", async () => {
  const { db } = await combinedCase();
  const markdown = readFileSync(".dokimos/plans/items.md", "utf8");
  expect(markdown).toContain("**expected** Catalog");
  expect(markdown).toContain(`**Required proof** \`${apiLine}\`

**Required proof** \`${scanLine}\``);
  expect(readPlan(db, "items").cases[0]).toMatchObject(combined);
});

test("a confirmed plan binds both passive proofs without authorizing an action", async () => {
  const { db, root, start, append } = await combinedCase();
  await start("--run", "both", "--cases", "C1");
  const batch = { ...attempt, kind: "batch", record: "item", revision: "abc", snapshot_id: "s1" };
  const issue = (expected: string, flags: object, authorized = true) =>
    append("both", [
      { ...decision, expected, authorized },
      { ...batch, ...flags },
    ]);
  const api = { verify_api: true },
    scan = { scan: true };
  expect(() => issue("Different", api)).toThrow();
  expect(() => issue(item.expected, { ...api, ...scan })).toThrow("passive check");
  expect(() => issue(item.expected, api, false)).toThrow("authority");
  expect(readRun(db, "both")).toHaveLength(1);
  const first = prepareBatch(db, root, issue(item.expected, api).batch);
  expect(first.batch.grants).toEqual({});
  expect(first.claim(["click"])).toBe(true);
  observeItems(first, root, "both");
  const next = record(
    db,
    "both",
    { ...batch, ...scan, snapshot_id: "s2" },
    {
      workspace: root,
      token: () => "0123456789ac",
    },
  );
  expect(prepareBatch(db, root, next.batch).accessibility).toEqual(combined.accessibility);
});

test("an earlier journal keeps its original question and defaults on import and after grading", async () => {
  const { db, root } = await combinedCase();
  const earlier = validateStart(select(readPlan(db, "items")));
  earlier.questions = ["C1: confirm the API status for this run. Approve Live Effects separately."];
  const original = JSON.stringify(earlier);
  importRun(db, "old", [JSON.parse(original)]);
  expect(evaluateRun(db, "old", root).s.start.cases).toEqual(earlier.cases);
  expect(JSON.stringify(readRun(db, "old")[0])).toBe(original);
});

test("an unredacted declaration in a saved plan cannot pass via a masked preview or a new run", async () => {
  const { db, start } = workspace();
  const plan = readPlan(db, "items");
  savePlan(db, { ...plan, gaps: [{ text: "Bearer synthetic", advisory: "" }] }, plan);
  await expect(start("--emit-only")).rejects.toThrow(/redacted report/);
  await expect(start("--run", "unsafe")).rejects.toThrow(/redacted report/);
  expect(readPlan(db, "items").run_ids).toEqual([]);
  allowUnrecorded(db);
});

test("an explicit manual batch rechecks its screenshot and exact case even after an edit is reversed", async () => {
  const env = workspace();
  const { db, start, root } = env;
  const draft = await start("--emit-only", "--cases", "C1");
  await report(["manual", "--record", draft.split("\n")[1] ?? ""], "", root);
  const batch = complete(env, "manual");
  expect(preview(batch)).toEqual(["C2"]);
  const shot = ".dokimos/runs/manual/proof.png";
  const good = readFileSync(shot);
  writeFileSync(shot, "Missing image");
  expect(preview(batch)).toEqual(["C1", "C2"]);
  writeFileSync(shot, good);
  for (const proof of ["Full image", ""]) {
    const saved = readPlan(db, "items");
    savePlan(db, update(saved, { cases: [{ ...item, proof }], final: true }), saved);
  }
  expect(preview(batch)).toEqual(["C1", "C2"]);
});

test.each(["before seeding", "for a different digest", "for another plan"])(
  "an issued batch %s cannot give an identical-looking case credit",
  async (reason) => {
    const env = workspace();
    const plan = readPlan(env.db, "items");
    if (reason === "for another plan") {
      savePlan(env.db, { ...plan, plan_id: "other" });
      await plans("plans", ["start", "other", "--run", "first", "--cases", "C1"]);
    } else {
      const prior = select(plan, { named: ["C1"] });
      if (reason === "for a different digest")
        prior.cases = prior.cases.map((c) => ({ ...c, plan_digest: "0".repeat(32) }));
      startRun(env.db, "first", prior, env.root, () => (reason === "before seeding" ? 0 : 2));
    }
    const batch = complete(env, "first");
    expect(evaluateRun(env.db, "first").results[0]?.verdict).toBe("PASS");
    expect(preview(batch)).toEqual(["C1", "C2"]);
  },
);
test("an issued batch belonging to a different ticket stops the entire start", async () => {
  const env = workspace();
  const { db, start } = env;
  startRun(db, "other", { ...select(readPlan(db, "items")), ticket: "ALT-1" });
  const batch = complete(env, "other");
  await expect(start("--run", "next", "--next-batch", "--prior-runs", batch)).rejects.toThrow(
    /another ticket/i,
  );
  expect(readRun(db, "next")).toEqual([]);
  expect(readPlan(db, "items").run_ids).toEqual([]);
});

test("a matching run link cannot carry credit to a different ticket", async () => {
  const { db, batch } = await finishedCase();
  const plan = readPlan(db, "items");
  savePlan(db, { ...plan, target: "ALT-1", ticket: "ALT-1", pasted: true }, plan);
  expect(preview(batch)).toEqual(["C1", "C2"]);
});
