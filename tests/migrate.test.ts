import { spawnSync } from "node:child_process";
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
  expect(spawnSync("git", ["clone", "-q", "--no-checkout", "--shared", process.cwd(), work]).status).toBe(0);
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
      expect(() => migrate(work)).toThrow(/in progress/);
      throw new Error("interrupted");
    }),
  ).toThrow(/interrupted/);
  expect(() => requireUpgrade(work)).toThrow(/import/);
  const interrupted = connectLedger(join(dir, "ledger.db"));
  try {
    expect(
      interrupted.prepare("SELECT entries FROM legacy_imports WHERE source='ledger_imported'").pluck().get(),
    ).toBe(1);
  } finally {
    interrupted.close();
  }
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

function openRun(run: string) {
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
  mkdirSync(join(dir, "runs", run), { mode: 0o700, recursive: true });
  put(`runs/${run}/report.jsonl`, [run, item]);
  put(`runs/.active-${run}`, run);
  return item;
}
test("setup reports a bounded group of sealed runs without hiding outstanding work", () => {
  for (let i = 0; i < 21; i++) openRun(`previous${i}`);
  const result = spawnSync(
    process.execPath,
    [join(process.cwd(), "src/surface/cli.ts"), "setup", "preflight", "--json"],
    {
      cwd: work,
      encoding: "utf8",
      env: { PATH: process.env.PATH, HOME: work },
    },
  );
  expect(result.status, result.stderr).toBe(0);
  const data = JSON.parse(result.stdout);
  expect(data.moreSealedRuns).toBe(true);
  expect(data.sealedRuns).toHaveLength(20);
});
test("an open legacy run stays sealed and prevents unrecorded actions until closed", () => {
  const item = openRun("previous");
  expect(() => requireUpgrade(work)).toThrow(/import/);
  expect(migrate(work)).toEqual(["previous"]);
  const init = spawnSync(process.execPath, [join(process.cwd(), "src/surface/cli.ts"), "init"], {
    cwd: work,
    encoding: "utf8",
    env: { PATH: process.env.PATH, HOME: work },
  });
  expect(init.stdout).toContain("report previous --finish");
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
  expect(migrate(work)).toEqual([]);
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

test("an older receipt waits for navigation and a rebuilt map recovers saved controls", () => {
  legacy();
  migrate(work);
  const ledger = connectLedger(join(dir, "ledger.db"));
  try {
    ledger.exec("DELETE FROM legacy_imports WHERE source='ledger_imported'");
  } finally {
    ledger.close();
  }
  const mapPath = join(dir, "map.db");
  rmSync(join(dir, "state.db"));
  rmSync(mapPath);
  expect(() => requireUpgrade(work)).toThrow(/import/);
  for (let attempt = 0; attempt < 2; attempt++) {
    connectMap(mapPath).close();
    expect(() => requireUpgrade(work)).toThrow(/import/);
    migrate(work);
    requireUpgrade(work);
    const map = connectMap(mapPath);
    try {
      expect(map.prepare("SELECT hit_count FROM page_locators").pluck().all()).toEqual([5]);
    } finally {
      map.close();
    }
    rmSync(mapPath);
  }
});

test("a linked run directory cannot conceal legacy history during initialization", () => {
  symlinkSync(join(dir, "runs/previous"), join(dir, "runs/alias"));
  expect(() => migrate(work)).toThrow(/History unverified/);
});
