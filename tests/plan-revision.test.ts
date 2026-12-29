import { mkdirSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { beforeEach, expect, test } from "vitest";
import { seed } from "../src/core/plan/index.ts";
import { connectLedger } from "../src/store/db.ts";
import { savePlan } from "../src/store/plans.ts";
import { discoveryCommand } from "./discovery-command.ts";

let cwd: string;
beforeEach(() => {
  cwd = mkdtempSync(join(tmpdir(), "plan-revision-"));
  mkdirSync(join(cwd, ".dokimos"), { mode: 0o700 });
  const db = connectLedger(join(cwd, ".dokimos/ledger.db"));
  try {
    savePlan(db, seed("demo", "/home", {}, { now: 1, build: "dev" }));
  } finally {
    db.close();
  }
  return () => rmSync(cwd, { recursive: true, force: true });
});

const cli = (...args: string[]) => discoveryCommand(cwd, ["plans", ...args], {});
function revision(...args: string[]): string {
  const { status, stdout, stderr } = cli(...args);
  expect(status, stderr).toBe(0);
  const row = stdout.split("\n").find((line) => line.startsWith('{"plan_id":'));
  const { revision } = JSON.parse(row ?? "");
  expect(revision).toMatch(/^[a-f0-9]{64}$/);
  return revision;
}
const inspect = () => revision("demo", "--inspect");
const markdown = () => readFileSync(join(cwd, ".dokimos/plans/demo.md"), "utf8");
const gap = ["save", "demo", "--record", '{"gaps":[{"text":"History unavailable"}]}'];

test("an existing plan exposes the same revision until a legacy save changes its gaps", () => {
  const initial = inspect();
  expect(revision("demo")).toBe(initial);
  const changed = revision(...gap);
  expect(changed).not.toBe(initial);
  expect(inspect()).toBe(changed);
  expect(markdown()).toContain("History unavailable");
});

test("a lost reply and another writer cannot replay a gap or overwrite newer work", () => {
  const shared = inspect();
  const first = revision(...gap, "--expected-revision", shared);
  const before = markdown();
  const edit = ["--record", '{"notes":["Reviewed"]}'];
  for (const args of [gap, ["save", "demo", ...edit]]) {
    const refused = cli(...args, "--expected-revision", shared);
    expect(refused.status).toBe(1);
    expect(refused.stderr).toContain("plans demo --inspect");
    expect(markdown()).toBe(before);
    expect(inspect()).toBe(first);
  }
  const next = revision("save", "demo", "--expected-revision", first, ...edit);
  expect(next).not.toBe(first);
  expect(markdown()).toContain("Reviewed");
  expect(markdown().match(/History unavailable/g)).toHaveLength(1);
});

test("duplicate and malformed guards cannot silently accept a write", () => {
  const initial = revision("demo");
  const before = markdown();
  const flag = "--expected-revision";
  for (const args of [[flag, initial, flag, initial], [flag, "bad"], [flag], [flag, ""]]) {
    const refused = cli(...gap, ...args);
    expect(refused.status).toBe(1);
    expect(refused.stderr).not.toContain("The plan changed");
    expect(markdown()).toBe(before);
    expect(inspect()).toBe(initial);
  }
});

test("confirmation requires the revision the user reviewed when a guard is supplied", () => {
  const idea = {
    id: "A",
    priority: "P1",
    status: "UNCONFIRMED",
    intent: "UNCONFIRMED",
    obligation_ids: ["one"],
    expected: "Visible",
    source: "Guess",
    steps: "Inspect",
  };
  const changes = { obligations: [{ id: "one", text: "Check tab", origin: "jira" }], cases: [idea] };
  const shared = revision("save", "demo", "--record", JSON.stringify(changes));
  const confirm = ["confirm", "demo", "--record"];
  const current = revision(...confirm, '[{"id":"A","source":"User goal","intent":"CHECK BEHAVIOR"}]');
  const before = markdown();
  const rule = '[{"id":"A","source":"User rule","expected":"Visible"}]';
  const refused = cli(...confirm, rule, "--expected-revision", shared);
  expect(refused.status).toBe(1);
  expect(refused.stderr).toContain("plans demo --inspect");
  expect(markdown()).toBe(before);
  expect(inspect()).toBe(current);
  const answered = revision(...confirm, rule, "--expected-revision", current);
  expect(answered).not.toBe(current);
  expect(markdown()).toContain("PLANNED");
});
