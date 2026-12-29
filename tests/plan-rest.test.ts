import { expect, test } from "vitest";
import { checked, seed, update } from "../src/core/plan/index.ts";

function orders() {
  const pages = ["orders", "returns"].map((id) => ({
    route: `/${id}`,
    obligations: [
      {
        id,
        kind: "rule",
        text: "Order limit",
        digest: id,
        seeds: ["max", "above"].map((value) => ({ case: value, value })),
      },
    ],
  }));
  return seed("orders", "/orders", { pages }, { build: "release", now: 42 });
}

test.each(["uncovered", "deferred", "blocked"])(
  "the %s sweep reaches both suggestions before their parent and stops at the selected Page",
  (disposition) => {
    const plan = orders();
    plan.obligations.reverse();
    const decision = { disposition, reason: "No inventory" };
    const saved = update(plan, {
      rest: [{ ...decision, pages: ["/orders"] }],
      obligations: [
        { id: "AC", origin: "jira", page: "/orders", text: "Accept orders" },
        { id: "risk", origin: "ai", page: "/orders", text: "Duplicate orders" },
      ],
    });
    expect(checked(JSON.parse(JSON.stringify(saved))).obligations).toMatchObject([
      { id: "returns:above", disposition: "needs_confirmation", reason: "" },
      { id: "returns:max", disposition: "needs_confirmation", reason: "" },
      { id: "returns", disposition: "unknown" },
      { id: "orders:above", ...decision },
      { id: "orders:max", ...decision },
      { id: "orders", ...decision },
      { id: "AC", disposition: "unknown" },
      { id: "risk", disposition: "unknown" },
    ]);
  },
);

const check = {
  id: "C1",
  status: "UNCONFIRMED",
  priority: "P1",
  intent: "CHECK BEHAVIOR",
  obligation_ids: ["orders:max"],
  pages: ["/orders"],
  steps: "Order five",
  expected: "Accepted",
  source: "Candidate",
};

test("links and individual decisions from either save take precedence over a parent sweep", () => {
  const saved = update(orders(), {
    dispositions: [{ ids: ["orders:above"], disposition: "needs_confirmation", reason: "Ask buyer" }],
    cases: [check],
  });
  const final = update(checked(JSON.parse(JSON.stringify(saved))), {
    dispositions: [{ ids: ["returns:max"], disposition: "blocked", reason: "Missing receipt" }],
    rest: [{ disposition: "deferred", reason: "Later" }],
    final: true,
  });
  expect(final.obligations).toMatchObject([
    { id: "orders", disposition: "deferred" },
    { id: "orders:max", disposition: "needs_confirmation", reason: "" },
    { id: "orders:above", disposition: "needs_confirmation", reason: "Ask buyer" },
    { id: "returns", disposition: "deferred" },
    { id: "returns:max", disposition: "blocked", reason: "Missing receipt" },
    { id: "returns:above", disposition: "deferred", reason: "Later" },
  ]);
});

test("a reopened suggestion can match rest directly while untouched siblings await confirmation", () => {
  const saved = update(orders(), { cases: [check] });
  const draft = update(saved, { cases: [{ ...check, obligation_ids: ["returns"] }] });
  expect(draft.obligations[1]).toMatchObject({ id: "orders:max", disposition: "unknown" });
  const decision = { disposition: "needs_confirmation", reason: "Review order" };
  const final = update(draft, { rest: [decision], final: true });
  expect(final.obligations.slice(0, 3)).toMatchObject([
    { id: "orders", ...decision },
    { id: "orders:max", ...decision },
    { id: "orders:above", disposition: "needs_confirmation", reason: "" },
  ]);
});
