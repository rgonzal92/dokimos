import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { expect, test } from "vitest";
import { confirm, seed, select, update } from "../src/core/plan/index.ts";
import { connectLedger } from "../src/store/db.ts";
import { readPlan, savePlan } from "../src/store/plans.ts";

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
const goal = { id: "A", source: "User goal", intent: "CHECK BEHAVIOR" };
const rule = { id: "A", source: "User rule", expected: "Visible" };
const suggestion = () =>
  update(seed("test", "/home", {}, { now: 1, build: "dev" }), {
    obligations: [{ id: "one", text: "Check tab", origin: "jira" }],
    cases: [idea],
    final: true,
  });
test.each([
  [goal, rule, "expected result"],
  [rule, goal, "intent"],
] as const)("only the unanswered question remains after %j", (first, last, missing) => {
  const partial = confirm(suggestion(), [first]);
  expect(partial.cases[0]?.status).toBe("UNCONFIRMED");
  expect(select(partial).questions).toEqual([`Confirm the ${missing} for A`]);
  const ready = confirm(partial, [last]);
  expect(ready.cases[0]).toMatchObject({ status: "PLANNED", source: "User rule", intent_basis: "User goal" });
  expect(select(ready).questions).toEqual([]);
});
test("a source alone cannot confirm a known goal's suggestion", () => {
  const known = confirm(suggestion(), [goal]);
  expect(() => confirm(known, [{ id: "A", source: "User" }])).toThrow();
});
test("a complete edit can resolve a suggestion in one save", () => {
  const change = { ...idea, status: "PLANNED", intent: goal.intent };
  expect(update(suggestion(), [change]).cases[0]?.status).toBe("PLANNED");
});

test.each([false, true])("old shared attributions need a rule answer, final=%s", (final) => {
  const root = mkdtempSync(join(tmpdir(), "old-plan-"));
  const file = join(root, "ledger.db");
  const db = connectLedger(file),
    other = connectLedger(file);
  try {
    const old = {
      ...suggestion(),
      run_ids: ["past"],
      run_links: ["previous-link"],
      final,
      cases: [
        { ...idea, status: "PLANNED", intent: goal.intent, intent_basis: idea.source },
        {
          ...idea,
          id: "B",
          status: "PLANNED",
          intent: goal.intent,
          intent_basis: "User command",
          source: "Approved requirement",
        },
        { ...idea, id: "C", status: "BLOCKED", reason: "Unavailable" },
      ],
    };
    db.prepare("INSERT INTO plans(plan_id,seeded_ms,details) VALUES(?,?,?)").run(
      "test",
      1,
      JSON.stringify(old),
    );
    const before = readPlan(db, "test");
    const parallel = readPlan(other, "test");
    expect(before.cases[0]).toMatchObject({ requested: true });
    expect(before.cases.map((c) => c.status)).toEqual(["UNCONFIRMED", "UNCONFIRMED", "BLOCKED"]);
    expect(select({ ...before, final: true }).questions).toEqual([
      "Confirm the expected result for A",
      "Confirm the expected result for B",
    ]);
    savePlan(other, confirm(parallel, [rule]), parallel);
    expect(() => savePlan(db, confirm(before, [rule]), before)).toThrow(/changed/);
    expect(readPlan(db, "test")).toMatchObject({
      final,
      run_ids: ["past"],
      run_links: ["previous-link"],
      cases: [{ status: "PLANNED" }, { status: "UNCONFIRMED" }, { status: "BLOCKED" }],
    });
  } finally {
    db.close();
    other.close();
    rmSync(root, { recursive: true, force: true });
  }
});

test("a goal can be revised directly or left open for confirmation", () => {
  const ready = confirm(suggestion(), [{ ...goal, ...rule }]);
  const revised = { ...idea, source: rule.source, intent: "REPRODUCE" };
  expect(update(ready, { cases: [revised] }).cases[0]?.intent).toBe("REPRODUCE");
  const pending = update(ready, { cases: [{ ...revised, intent: "UNCONFIRMED" }], final: true });
  expect(select(pending).questions).toEqual(["Confirm the intent for A"]);
});
test("merged suggestions keep both claim links and require the changed rule", () => {
  const draft = update(suggestion(), {
    obligations: [{ id: "two", text: "Check again", origin: "jira" }],
    cases: [{ ...idea, id: "B", obligation_ids: ["two"] }],
    final: true,
  });
  const ready = confirm(draft, [{ ...goal, ...rule }]);
  expect(ready.cases).toMatchObject([{ status: "PLANNED", obligation_ids: ["one", "two"] }]);
  const revised = update(ready, {
    cases: [
      {
        ...idea,
        intent: goal.intent,
        intent_basis: rule.source,
        obligation_ids: ["one", "two"],
        expected: "Hidden",
      },
    ],
    final: true,
  });
  expect(select(revised).questions).toEqual(["Confirm the expected result for A"]);
  expect(revised.obligations.map((o) => o.disposition)).toEqual(["needs_confirmation", "needs_confirmation"]);
});

test("planning a checkpoint from code cannot replace the requirement", () => {
  const saved = update(seed("limits", "ABC-1", {}, { ticket: "ABC-1", now: 1, build: "dev" }), {
    obligations: [{ origin: "jira", text: "Limit: five", id: "one" }],
    cases: [
      { ...idea, expected: "Limit: ten", intent: goal.intent, status: "PLANNED", source: "src/limit.ts:4" },
    ],
    final: true,
  });
  expect(saved.cases[0]?.rule_confirmed).toBe(false);
  const opened = select(saved);
  expect(opened.cases[0]?.criteria).toEqual(["Limit: five"]);
  expect(opened.questions).toContain("Confirm the expected result for A");
});
