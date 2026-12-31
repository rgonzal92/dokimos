import { expect, test } from "vitest";
import { checked, render, seed, select, update } from "../src/core/plan/index.ts";

function orders(also = ["/copy"], values: string[] = []) {
  const rule = { id: "limit", kind: "rule", text: "Order limit", digest: "limit", also };
  const plan = seed(
    "orders",
    "/orders",
    {
      pages: [
        {
          route: "/orders",
          obligations: [rule, ...values.map((value) => ({ ...rule, id: `limit:${value}`, text: value }))],
        },
      ],
    },
    { build: "release", now: 42 },
  );
  if (also.length && plan.obligations[0]) plan.obligations[0].origin = "user";
  return plan;
}
const entry = {
  id: "C1",
  priority: "P1",
  intent: "CHECK BEHAVIOR",
  obligation_ids: ["limit"],
  status: "PLANNED",
  pages: ["/orders"],
  source: "User this run",
  expected: "Allowed",
  steps: "Check limit",
  proof: "Result image",
};
const copy = { ...entry, id: "C2", pages: ["/copy"] };
const finish = { dispositions: [{ ids: ["limit"], disposition: "covered" }], final: true };
const warning = "Some Pages remain unchecked.";

test.each(["Second role pending", warning])(
  "only explicit completion releases a manual partial for %s",
  (reason) => {
    const partial = { ids: ["limit"], disposition: "partial", reason };
    const held = update(orders(), { cases: [entry], dispositions: [partial] });
    expect(() => update(held, finish)).toThrow("A linked case decides coverage.");
    for (const status of ["BLOCKED", "UNCONFIRMED"])
      expect(() => update(held, { ...finish, cases: [{ ...copy, status, reason: "Pending" }] })).toThrow(
        "A linked case decides coverage.",
      );
    const ready = update(checked(JSON.parse(JSON.stringify(held))), { cases: [copy], final: true });
    expect(select(ready).gaps.join("\n")).toContain(reason);
    const complete = update(ready, finish);
    expect(complete.obligations[0]).toMatchObject({ disposition: "covered", reason: "" });
    expect(render(complete)).not.toContain(reason);
    expect(select(complete).gaps).toEqual([]);
  },
);

test("linked cases retire outside decisions and clear the automatic warning when all Pages are ready", () => {
  const outside = update(orders(), {
    dispositions: [
      { ids: ["limit"], disposition: "outside_browser", outside: "manual", reason: "Manual only" },
    ],
  });
  const partial = update(outside, { cases: [entry], final: true });
  expect(partial.obligations[0]).toMatchObject({ disposition: "partial", outside: "", reason: warning });
  expect(render(partial)).not.toContain("Manual only");
  expect(select(partial).gaps.join("\n")).toContain(warning);
  const complete = update(partial, { cases: [copy], final: true });
  expect(render(complete)).not.toContain(warning);
  expect(select(complete).gaps).toEqual([]);
});

test.each(["BLOCKED", "UNCONFIRMED", "PLANNED"])(
  "moving the last %s link reopens only the former suggestion",
  (status) => {
    const plan = orders([], ["A", "B"]);
    const check = { ...entry, status, reason: "Waiting", obligation_ids: ["limit:A"] };
    const independent = { ids: ["manual"], disposition: "blocked", reason: "No access" };
    const saved = update(plan, {
      obligations: [{ id: "manual", text: "Manual review", origin: "jira" }],
      dispositions: [independent, { ids: ["limit"], disposition: "deferred", reason: "Later" }],
      cases: [check],
      final: true,
    });
    const cases = [{ ...check, obligation_ids: ["limit"] }];
    const finalUnlinked = update(saved, { cases, final: true });
    expect(finalUnlinked.obligations.find((o) => o.id === "limit:A")).toMatchObject({
      disposition: "uncovered",
    });
    const jiraCase = {
      ...check,
      id: "C_JIRA",
      steps: "Check manual requirement",
      obligation_ids: ["manual"],
    };
    const jiraSaved = update(saved, {
      cases: [jiraCase],
      final: true,
    });
    const noLongerLinked = update(jiraSaved, {
      cases: [{ ...jiraCase, obligation_ids: ["limit"] }],
      final: true,
    });
    expect(noLongerLinked.obligations.find((row) => row.id === "manual")).toMatchObject({
      disposition: "uncovered",
    });
    const draft = update(saved, { cases });
    expect(draft.obligations.slice(1)).toMatchObject([
      { id: "limit:A", disposition: "unknown", reason: "" },
      { id: "limit:B", disposition: "uncovered" },
      { id: "manual", disposition: "blocked", reason: "No access" },
    ]);
    const repaired = update(draft, {
      cases: [{ ...entry, id: "C2", obligation_ids: ["limit:A"], steps: "Retry" }],
      final: true,
    });
    expect(repaired.obligations[1]?.disposition).toBe("covered");
  },
);

test.each([
  [warning, "covered"],
  ["Waiting for user", "partial"],
])("older plans treat %s according to the original Page warning convention", (reason, disposition) => {
  const saved = update(orders(), { cases: [entry] });
  const obligations = saved.obligations.map((row) => ({ ...row, reason }));
  const older = checked({ ...saved, obligations });
  expect(update(older, { cases: [copy] }).obligations[0]?.disposition).toBe(disposition);
});

test("moving a partial case clears its hold before relinking to a single Page", () => {
  const held = update(orders(), {
    cases: [entry],
    dispositions: [{ ids: ["limit"], disposition: "partial", reason: warning }],
  });
  const moved = update(held, {
    obligations: [{ id: "other", text: "Other claim", origin: "jira" }],
    cases: [{ ...entry, obligation_ids: ["other"] }],
  });
  expect(moved.obligations[0]).toMatchObject({ disposition: "unknown", reason: "" });
  const relinked = update(moved, { cases: [entry] });
  expect(update(relinked, { cases: [copy] }).obligations[0]?.disposition).toBe("covered");
});
