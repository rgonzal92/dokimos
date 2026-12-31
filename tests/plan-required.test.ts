import { expect, test } from "vitest";
import { checked, render, seed, select, update } from "../src/core/plan/index.ts";

const plan = seed("orders", "ABC-4", {}, { build: "release", now: 42, ticket: "ABC-4" });
const risk = { id: "risk", origin: "ai", text: "Quantity" };
const claim = { id: "AC", origin: "jira", text: "Order limit" };
const entry = (id: string, obligation_ids = ["risk"]) => ({
  id,
  obligation_ids,
  priority: "P1",
  intent: "CHECK BEHAVIOR",
  status: "PLANNED",
  source: "User this run",
  expected: "Allowed",
  steps: `Check ${id}`,
});

test("a ticket criterion takes the only slot ahead of a same-priority suggestion", () => {
  const saved = update(plan, {
    obligations: [risk, claim],
    cases: [entry("suggested"), entry("mixed", ["risk", "AC"])],
    final: true,
  });
  expect(select(saved, { size: 1 }).selected).toEqual(["mixed"]);
  const excluded = checked({
    ...saved,
    obligations: saved.obligations.map((o) => (o.id === "AC" ? { ...o, disposition: "excluded" } : o)),
  });
  expect(select(excluded, { size: 1 }).selected).toEqual(["suggested"]);
  expect(() => select(excluded, { command: "test" })).toThrow("Include at least one ticket claim.");
});

test("omitting required on replacement retains the flag and prior run credit until explicitly cleared", () => {
  const one = entry("one");
  const legacy = update(plan, { obligations: [risk], cases: [one], final: true });
  const historical = checked({ ...legacy, cases: legacy.cases.map((c) => ({ ...c, infer: false })) });
  expect(select(historical).cases[0]?.plan_digest).toBe("dda8ba9eb8cb43faeaab6be382e5f983");
  expect(legacy.cases[0]).not.toHaveProperty("infer");
  const digest = select(legacy).cases[0]?.plan_digest;
  expect(digest).toBeDefined();
  const optional = checked({ ...legacy, cases: legacy.cases.map((c) => ({ ...c, required: false })) });
  expect(select(optional).cases[0]?.plan_digest).toBe(digest);
  const saved = update(plan, { obligations: [risk], cases: [{ ...one, required: true }], final: true });
  expect(render(saved)).toContain("Required");
  const linked = checked({ ...saved, run_ids: ["first"] });
  const same = update(linked, { cases: [one], final: true });
  expect(same.cases).toEqual(linked.cases);
  const cleared = update(same, { cases: [{ ...one, required: false }], final: true });
  expect(cleared.cases[0]).toMatchObject({ edited: true, after_runs: 1 });
  expect(render(cleared)).toBe(render({ ...legacy, run_ids: ["first"] }));
  expect(select(cleared).cases[0]?.plan_digest).toBe(digest);
});

test("required checks precede suggestions within a priority, then the agent order breaks ties", () => {
  const saved = update(plan, {
    obligations: [risk, claim, { ...risk, id: "auto" }],
    cases: [
      entry("optionalAuto", ["auto"]),
      entry("optional"),
      { ...entry("requiredAuto", ["auto"]), required: true },
      { ...entry("requiredMixed", ["auto", "risk"]), required: true },
      entry("criterion", ["AC"]),
      { ...entry("critical"), priority: "P0" },
    ],
    final: true,
  });
  const automated = checked({
    ...saved,
    obligations: saved.obligations.map((o) => (o.id === "auto" ? { ...o, disposition: "automated" } : o)),
  });
  expect(select(automated, { named: ["optional", "critical"], size: 1 }).selected).toEqual(["optional"]);
  expect(select(automated).selected).toEqual([
    "critical",
    "requiredAuto",
    "requiredMixed",
    "criterion",
    "optionalAuto",
    "optional",
  ]);
});

test("a required proposal needs confirmation and cannot qualify a ticket on its own", () => {
  const proposal = { ...entry("proposal"), required: true, status: "UNCONFIRMED" };
  const saved = update(plan, { obligations: [risk], cases: [proposal], final: true });
  expect(() => select(saved, { command: "test" })).toThrow("Include at least one ticket claim.");
  const linked = update(saved, { obligations: [claim], cases: [entry("criterion", ["AC"])], final: true });
  const start = select(linked, { command: "test" });
  expect(start.selected).toEqual(["proposal", "criterion"]);
  expect(start.questions).toContain("Confirm the expected result for proposal");
});

test("matching cases merge only when the requirement is equivalent", () => {
  const one = entry("one");
  const saved = update(plan, {
    obligations: [risk],
    cases: [one, { ...one, id: "two", required: true }, { ...one, id: "three", required: false }],
  });
  expect(saved.cases.map((c) => c.id)).toEqual(["one", "two"]);
  const revised = update(saved, {
    cases: [
      { ...one, id: "two", steps: "Changed" },
      { ...one, id: "four", steps: "Changed", required: true },
    ],
  });
  expect(revised.cases.map((c) => c.id)).toEqual(["one", "two"]);
});

test.each([9, 25])("all modes include %i eligible critical checks by default", (count) => {
  const cases = Array.from({ length: count }, (_, i) => ({ ...entry(`C${i}`), priority: "P0" }));
  const saved = update(plan, { obligations: [risk], cases, final: true });
  expect(select(saved, { mode: "smoke", size: 0 }).selected).toHaveLength(count);
  for (const mode of ["regression", "comprehensive"] as const)
    expect(select(saved, { mode }).selected).toHaveLength(count);
  const first = select(saved, { mode: "smoke", size: 1 });
  expect(first.selected).toEqual(["C0"]);
  expect(first.gaps.join("\n")).toContain("C1 deferred");
  expect(select(saved, { size: 1, done: new Set(first.selected) }).selected).toEqual(["C1"]);
});

test("required minor risks are eligible in every mode", () => {
  const saved = update(plan, {
    obligations: [risk],
    cases: [entry("ordinary"), { ...entry("minor"), required: true, priority: "P3" }],
    final: true,
  });
  expect(select(saved).selected).toEqual(["ordinary", "minor"]);
  expect(select(saved, { mode: "smoke" }).selected).toContain("minor");
  expect(select(saved, { mode: "comprehensive" }).selected).toEqual(["ordinary", "minor"]);
  expect(select(saved, { named: ["minor", "ordinary"] }).selected).toEqual(["minor", "ordinary"]);
});
