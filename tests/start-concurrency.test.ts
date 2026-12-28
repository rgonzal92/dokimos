import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { expect, onTestFinished, test } from "vitest";
import { seed, update } from "../src/core/plan/index.ts";
import { connectLedger } from "../src/store/db.ts";
import { readPlan, savePlan } from "../src/store/plans.ts";
import { readRun } from "../src/store/report.ts";
import { plans } from "../src/surface/plans.ts";
import type { StartServices } from "../src/surface/report/index.ts";

function setup() {
  const cwd = process.cwd(),
    home = mkdtempSync(join(tmpdir(), "opening-"));
  process.chdir(home);
  mkdirSync(".dokimos", { mode: 0o700 });
  const settings = (environment = "staging") =>
    writeFileSync(
      ".dokimos/config.toml",
      `[app]
base_url="https://app.test"
[[gitlab.components]]
host="gitlab.example.test"
project="team/web"
environment="${environment}"
id="web"
`,
    );
  settings();
  const db = connectLedger(".dokimos/ledger.db");
  onTestFinished(() => {
    db.close();
    process.chdir(cwd);
    rmSync(home, { recursive: true, force: true });
  });
  db.pragma("busy_timeout=0");
  const plan = update(seed("demo", "/home", {}, { now: 1, build: "previous" }), {
    final: true,
    obligations: [{ id: "a", origin: "ai", text: "Home" }],
    cases: [
      {
        id: "heading",
        status: "PLANNED",
        intent: "CHECK BEHAVIOR",
        priority: "P0",
        steps: "Read",
        expected: "Home",
        source: "User",
        obligation_ids: ["a"],
        dependencies: ["web"],
        pages: ["/home"],
      },
    ],
  });
  savePlan(db, plan);
  const start = (versions: StartServices["versions"], build?: () => string) =>
    plans("plans", ["start", "demo", "--run", "opening"], { versions, build });
  return { db, settings, start };
}
test("a pending deployment read leaves the ledger available to other plans", async () => {
  const { db, start } = setup();
  const versions: NonNullable<StartServices["versions"]> = () => {
    savePlan(db, seed("other", "/page", {}, { now: 2, build: "previous" }));
    return { components: [], unrecorded: { web: "unavailable" }, notes: {} };
  };
  await start(versions);
  expect(readPlan(db, "other").target).toBe("/page");
  expect(readRun(db, "opening").map((item) => item.kind)).toEqual(["start", "deployment"]);
});
test("editing the plan during deployment lookup rolls back its link and the entire run", async () => {
  const { db, start } = setup();
  const versions: NonNullable<StartServices["versions"]> = () => {
    const saved = readPlan(db, "demo");
    savePlan(db, update(saved, { notes: ["check deployment"], final: true }), saved);
    return { components: [], unrecorded: { web: "unavailable" }, notes: {} };
  };
  await expect(start(versions)).rejects.toThrow("The plan changed");
  expect(readPlan(db, "demo")).toMatchObject({ notes: ["check deployment"], run_ids: [] });
  expect(readRun(db, "opening")).toEqual([]);
  await start(() => ({ components: [], unrecorded: { web: "unavailable" }, notes: {} }));
  expect(readPlan(db, "demo").run_ids).toEqual(["opening"]);
});
test.each(["environment", "clock", "component", "build"])(
  "a stale %s invalidates the deployment read before saving",
  async (reason) => {
    const { db, start, settings } = setup();
    let build = "unchanged";
    const versions: NonNullable<StartServices["versions"]> = () => {
      if (reason === "environment") settings("other");
      if (reason === "build") build = "updated";
      return {
        components: [
          {
            source: "history",
            component: reason === "component" ? "other" : "web",
            environment: "https://app.test",
            revision: "release",
            links: [],
            correction: "",
            observed_ms: reason === "clock" ? 1 : Date.now(),
          },
        ],
        unrecorded: {},
        notes: {},
      };
    };
    await expect(start(versions, () => build)).rejects.toThrow(/changed|stale/i);
    expect(readPlan(db, "demo").run_links).toEqual([]);
    expect(readRun(db, "opening")).toEqual([]);
  },
);
