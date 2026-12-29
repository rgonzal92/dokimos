import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { PNG } from "pngjs";
import { parse } from "valibot";
import { expect, onTestFinished, test } from "vitest";
import { outcome } from "../src/core/models.ts";
import { seed, select, update } from "../src/core/plan/index.ts";
import { connectLedger } from "../src/store/db.ts";
import { readPlan, savePlan } from "../src/store/plans.ts";
import { evaluateRun, prepareBatch, readRun, record, startRun } from "../src/store/report.ts";
import { plans } from "../src/surface/plans.ts";
import { report } from "../src/surface/report/index.ts";
import { discoveryCommand } from "./discovery-command.ts";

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
  savePlan(db, plan);
  const start = (...args: string[]) => plans("plans", ["start", "items", ...args]);
  const append = (run: string, data: unknown) =>
    record(db, run, data, { workspace: root, token: () => "0123456789ab" });
  return { db, root, start, append };
}
function complete({ db, root, append }: ReturnType<typeof workspace>, run: string) {
  const { batch } = append(run, [decision, { ...attempt, kind: "batch", revision: "abc", record: "list" }]);
  const live = prepareBatch(db, root, batch);
  expect(live.claim(["check"])).toBe(true);
  const dir = join(".dokimos/runs", run);
  mkdirSync(dir, { recursive: true, mode: 0o700 });
  const screenshot_path = join(dir, "proof.png");
  writeFileSync(screenshot_path, PNG.sync.write(new PNG({ width: 1, height: 1 })), { mode: 0o600 });
  const { result } = parse(outcome, {
    result: {
      ok: true,
      steps_completed: 1,
      current_url: "",
      matched_route: "/items",
      screenshot_path,
      evidence: {
        console: 0,
        page: 0,
        http: 0,
        graphql_checked: 0,
        graphql_errors: 0,
        graphql_incomplete: 0,
      },
    },
  });
  if (!result) throw new Error("Missing result");
  live.observe(result);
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
