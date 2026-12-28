import { expect, test } from "vitest";
import { checkPlan, confirm, render, seed, select, update } from "../src/core/plan/index.ts";

const example = (value = "3", measure = "characters", unit = "days", choices = ["A", "B"]) => ({
  generation: `cycle${value}`,
  pages: [
    {
      route: "/orders",
      views: ["Orders"],
      obligations: [
        {
          kind: "rule",
          id: "limit",
          text: `less than ${value} ${unit}`,
          source: "web:page.ts:1",
          digest: value + unit,
          seeds: [{ case: "below", value, measure }],
        },
        {
          kind: "rule",
          id: "status",
          text: "allowed",
          digest: choices.join(","),
          source: "web:page.ts:4",
          seeds: choices.map((value) => ({ case: `valid:${value}`, value })),
        },
      ],
    },
  ],
});
const plan = () => seed("orders", "/orders", example(), { build: "release", now: 42 });
const entry = {
  id: "C1",
  priority: "P1",
  intent: "CHECK BEHAVIOR",
  obligation_ids: ["limit:below"],
  status: "PLANNED",
  pages: ["/orders"],
  source: "User this run",
  expected: "Allowed",
  steps: "Check limit",
  proof: "Result image",
};
const final = () =>
  update(plan(), {
    cases: [
      entry,
      { ...entry, id: "C2", steps: "Check status", priority: "P0", obligation_ids: ["status:valid:A"] },
    ],
    rest: [{ disposition: "uncovered", reason: "Later" }],
    final: true,
  });
test("a saved plan cannot invent coverage or skip unknown rules", () => {
  expect(() => update(plan(), { final: true })).toThrow(/unknown/i);
  expect(() => update(plan(), { dispositions: [{ ids: ["limit"], disposition: "covered" }] })).toThrow();
  expect(() => update(plan(), { cases: [{ ...entry, obligation_ids: ["missing"] }] })).toThrow();
  const next = final();
  expect(next.obligations.find((x) => x.id === "limit:below")?.disposition).toBe("covered");
  expect(render(next)).toContain("Result image");
  expect(select(next, { size: 1 }).selected).toEqual(["C2"]);
  expect(select(next, { done: new Set(["C2"]) }).selected).toEqual(["C1"]);
});
test("saved case digests preserve units, whitespace and the particular enum option", () => {
  const saved = final();
  expect(checkPlan(saved, example()).stale).toEqual([]);
  for (const next of [example("3", "days"), example("3", "characters", "hours"), example(" 3")])
    expect(checkPlan(saved, next).stale).toEqual(["C1"]);
  expect(checkPlan(saved, example("3", "characters", "days", ["B", "A", "C"])).stale).toEqual([]);
  expect(checkPlan(saved, example("3", "characters", "days", ["B", "C"])).stale).toEqual(["C2"]);
});
test("confirmation updates one unconfirmed case without trusting other edits", () => {
  const draft = update(plan(), { cases: [{ ...entry, status: "UNCONFIRMED" }] });
  expect(confirm(draft, [{ id: "C1", source: "User approved", expected: "Changed" }]).cases[0]).toMatchObject(
    { expected: "Changed", status: "PLANNED" },
  );
  expect(() => confirm(draft, [{ id: "C1", source: "User", edited: true }])).toThrow();
});
test("a blocked page cannot complete coverage and partial decisions persist", () => {
  const p = plan();
  const row = p.obligations.find((o) => o.id === "limit:below");
  if (!row) throw Error("seed missing");
  row.also.push("/copy");
  const blocked = { ...entry, id: "C2", pages: ["/copy"], reason: "No access", status: "BLOCKED" };
  expect(update(p, { cases: [entry, blocked] }).obligations.find((o) => o.id === row.id)?.disposition).toBe(
    "partial",
  );
  expect(() => update(p, { cases: [{ ...entry, pages: ["/other"] }] })).toThrow(/Page/);
  const partial = update(plan(), {
    cases: [entry],
    dispositions: [{ ids: [row.id], disposition: "partial", reason: "Pending second role" }],
  });
  expect(update(partial, { notes: ["Kept"] }).obligations.find((o) => o.id === row.id)?.disposition).toBe(
    "partial",
  );
});
test("ticket scope retains uncovered criteria while map guesses are advisory", () => {
  const p = final();
  p.ticket = "ABC-4";
  const saved = update(p, {
    obligations: [{ id: "AC1", text: "Additional behavior", page: "/details", origin: "jira" }],
    dispositions: [{ ids: ["AC1"], disposition: "uncovered", reason: "Needs review" }],
    final: true,
  });
  const start = select(saved, { command: "test" });
  expect(start.criteria).toContain("Additional behavior");
  expect(start.pages).toContain("/details");
  expect(Object.values(start.advisories)).toContain("lead");
});
