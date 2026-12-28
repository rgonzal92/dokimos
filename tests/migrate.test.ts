import { hash } from "node:crypto";
import { chmodSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import Database from "better-sqlite3";
import { beforeEach, expect, test } from "vitest";
import { connectLedger, connectMap } from "../src/store/db.ts";
import { migrate } from "../src/store/migrate.ts";
import { getLocator } from "../src/store/navigation.ts";
import { readPlan } from "../src/store/plans.ts";
import { verifyRuntime } from "../src/store/runtime.ts";

let work: string, dir: string;
const put = (path: string, data: unknown) =>
  writeFileSync(join(dir, path), `${JSON.stringify(data)}\n`, { mode: 0o600 });
const plan = { schema_version: 1, plan_id: "demo", ticket: "", target: "/a", dokimos_build: "old" };
beforeEach(() => {
  work = mkdtempSync(join(tmpdir(), "import-"));
  dir = join(work, ".dokimos");
  for (const folder of ["plans", "runs/previous"])
    mkdirSync(join(dir, folder), { mode: 0o700, recursive: true });
  return () => rmSync(work, { recursive: true, force: true });
});
function legacy() {
  const path = join(dir, "state.db");
  const db = new Database(path, { nativeBinding: verifyRuntime() });
  db.exec(readFileSync("tests/fixtures/legacy.sql", "utf8"));
  db.exec(`INSERT INTO pages(page_id,route_pattern) VALUES(21,'/a');
 INSERT INTO locator_cache(page_id,intent,aria_role,aria_name,hit_count,updated_ms) VALUES(21,'save','button','Save',5,1000);
 INSERT INTO findings(finding_id,fingerprint,page_id,severity,title,symptom,first_seen_ms,last_seen_ms)
 VALUES('0011223344556677','0011223344556677'||lower(hex(zeroblob(24))),21,'medium','Red button','Cannot open',2,3);`);
  db.close();
  chmodSync(path, 0o600);
  return () => hash("sha256", readFileSync(path));
}
test("resuming after interruption imports the original plan, finding and learned controls once", () => {
  const original = legacy(),
    digest = original();
  put("plans/demo.plan.json", plan);
  expect(() =>
    migrate(work, () => {
      throw new Error("interrupted");
    }),
  ).toThrow(/interrupted/);
  migrate(work);
  migrate(work);
  expect(original()).toBe(digest);
  expect(JSON.parse(readFileSync(join(dir, "plans/demo.plan.json"), "utf8"))).toEqual(plan);
  const ledger = connectLedger(join(dir, "ledger.db")),
    map = connectMap(join(dir, "map.db"));
  try {
    expect(readPlan(ledger, "demo")).toMatchObject(plan);
    expect(ledger.prepare("SELECT count(*) n FROM findings").get()).toEqual({ n: 1 });
    const row = map.prepare("SELECT page_id FROM pages WHERE route_pattern='/a'").pluck().get();
    expect(getLocator(map, Number(row), "save")).toMatchObject({ aria_name: "Save" });
    expect(map.prepare("SELECT hit_count FROM page_locators").pluck().get()).toBe(5);
  } finally {
    ledger.close();
    map.close();
  }
});
test("an unfinished journal, swapped plan ID and linked input never receive a completed receipt", () => {
  put("plans/wrong.plan.json", plan);
  expect(() => migrate(work)).toThrow();
  rmSync(join(dir, "plans/wrong.plan.json"));
  writeFileSync(join(dir, "runs/previous/report.jsonl"), '["previous",', { mode: 0o600 });
  expect(() => migrate(work)).toThrow();
  rmSync(join(dir, "runs/previous/report.jsonl"));
  symlinkSync(join(work, "outside"), join(dir, "state.db"));
  expect(() => migrate(work)).toThrow();
});

test("an open legacy run stays sealed and prevents unrecorded actions until closed", () => {
  const c = { id: "C1", intent: "CHECK BEHAVIOR", criteria: ["Shown"], pages: ["/a"], prerequisites: [] };
  const item = {
    kind: "start",
    command: "run",
    ticket: "",
    criteria: c.criteria,
    pages: c.pages,
    cases: [c],
    selected: [c.id],
  };
  put("runs/previous/report.jsonl", ["previous", item]);
  put("runs/.active-previous", "previous");
  expect(() => requireUpgrade(work)).toThrow(/import/);
  migrate(work);
  migrate(work);
  requireUpgrade(work);
  const db = connectLedger(join(dir, "ledger.db"));
  try {
    expect(readRun(db, "previous")).toMatchObject([item, { kind: "finish", active: true, imported: true }]);
    expect(() => allowUnrecorded(db)).toThrow(/active/);
    finishRun(db, "previous");
    allowUnrecorded(db);
  } finally {
    db.close();
  }
});

import { requireUpgrade } from "../src/store/migrate.ts";
import { allowUnrecorded, finishRun, readRun } from "../src/store/report.ts";

test("an interrupted empty journal reserves the name and permits other work", () => {
  put("runs/.active-previous", "previous");
  writeFileSync(join(dir, "runs/previous/report.jsonl"), "", { mode: 0o600 });
  migrate(work);
  const db = connectLedger(join(dir, "ledger.db"));
  try {
    allowUnrecorded(db);
    expect(readRun(db, "previous")).toEqual([{ kind: "finish", imported: true }]);
  } finally {
    db.close();
  }
});
test("pre-link history remains readable and cannot authenticate an earlier run", () => {
  put("plans/demo.plan.json", { ...plan, run_ids: ["first", "older"] });
  migrate(work);
  const db = connectLedger(join(dir, "ledger.db"));
  try {
    expect(readPlan(db, "demo")).toMatchObject({ run_ids: ["first", "older"], run_links: ["", ""] });
    expect(db.prepare("SELECT count(*) n FROM plan_runs").get()).toEqual({ n: 0 });
  } finally {
    db.close();
  }
});
