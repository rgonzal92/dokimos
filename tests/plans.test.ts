import { expect, test } from "vitest";
import {
  checked,
  checkPlan,
  completeSelection,
  confirm,
  prepareSelection,
  render,
  seed,
  select,
  update,
} from "../src/core/plan/index.ts";
import { active, evaluate, render as report, validateStart } from "../src/core/report/index.ts";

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
          digest: JSON.stringify([value, unit, measure]),
        },
        {
          kind: "rule",
          id: "status",
          text: "allowed",
          digest: choices.join(","),
          source: "web:page.ts:4",
        },
        { kind: "rule", id: "available", text: "availability", digest: "available" },
      ],
    },
  ],
});
const plan = () => seed("orders", "/orders", example(), { build: "release", now: 42 });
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
const final = () =>
  update(plan(), {
    cases: [entry, { ...entry, id: "C2", steps: "Check status", priority: "P0", obligation_ids: ["status"] }],
    final: true,
  });
test("map omissions are advisory while unavailable ticket authority remains required", () => {
  const p = seed(
    "case",
    "QA-1",
    { gaps: ["Unmapped dependency"], omitted: { pages: 2 } },
    { build: "test", now: 42, ticket: "QA-1", missingTicket: true },
  );
  expect(p.gaps.map((g) => g.advisory)).toEqual(["mapping", "mapping", ""]);
});
test("a saved plan records uncovered rules and rejects invented coverage", () => {
  expect(
    update(plan(), { final: true }).obligations.every(
      (o) => o.disposition === "uncovered" || o.disposition === "needs_confirmation",
    ),
  ).toBe(true);
  expect(
    update(plan(), {
      obligations: [{ id: "AC1", text: "Required claim", page: "/orders", origin: "jira" }],
      final: true,
    }).obligations.find((o) => o.id === "AC1"),
  ).toMatchObject({ disposition: "uncovered", reason: "No planned case covers this requirement" });
  expect(() => update(plan(), { dispositions: [{ ids: ["limit"], disposition: "covered" }] })).toThrow();
  expect(() => update(plan(), { cases: [{ ...entry, obligation_ids: ["missing"] }] })).toThrow();
  const next = final();
  expect(next.obligations.find((x) => x.id === "limit")?.disposition).toBe("covered");
  expect(render(next)).toContain("Result image");
  expect(select(next, { size: 1 }).selected).toEqual(["C2"]);
  expect(select(next, { done: new Set(["C2"]) }).selected).toEqual(["C1"]);
});
test("saved case digests preserve units, whitespace and changes to enum choices", () => {
  const saved = final();
  expect(checkPlan(saved, example()).stale).toEqual([]);
  for (const next of [example("3", "days"), example("3", "characters", "hours"), example(" 3")])
    expect(checkPlan(saved, next).stale).toEqual(["C1"]);
  expect(checkPlan(saved, example("3", "characters", "days", ["B", "A", "C"])).stale).toEqual(["C2"]);
  expect(checkPlan(saved, example("3", "characters", "days", ["B", "C"])).stale).toEqual(["C2"]);
});
test("confirmation updates one unconfirmed case without trusting other edits", () => {
  const draft = update(plan(), { cases: [{ ...entry, status: "UNCONFIRMED" }] });
  expect(confirm(draft, [{ id: "C1", source: "User approved", expected: "Changed" }]).cases[0]).toMatchObject(
    { expected: "Changed", status: "PLANNED" },
  );
  expect(() => confirm(draft, [{ id: "C1", source: "User", edited: true }])).toThrow();
});
test("mapped consumers are leads and explicit partial decisions persist", () => {
  const p = plan();
  const row = p.obligations.find((o) => o.id === "limit");
  if (!row) throw Error("seed missing");
  row.also.push("/copy");
  const blocked = { ...entry, id: "C2", pages: ["/copy"], reason: "No access", status: "BLOCKED" };
  expect(update(p, { cases: [entry, blocked] }).obligations.find((o) => o.id === row.id)?.disposition).toBe(
    "covered",
  );
  expect(() => update(p, { cases: [{ ...entry, pages: ["/other"] }] })).not.toThrow();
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
    cases: [{ ...entry, obligation_ids: ["limit", "AC"] }],
    obligations: [claim, { id: "AC1", text: "Additional behavior", page: "/details", origin: "jira" }],
    dispositions: [{ ids: ["AC1"], disposition: "uncovered", reason: "Needs review" }],
    final: true,
  });
  const start = select(saved, { command: "test" });
  expect(start.criteria).toContain("Additional behavior");
  expect(start.pages).toContain("/details");
  expect(Object.values(start.advisories)).toContain("lead");
});

const ticket = () => seed("orders", "ABC-4", example(), { build: "release", now: 42, ticket: "ABC-4" });
const risk = { id: "R1", origin: "ai", text: "Unexpected quantity" };
const claim = { id: "AC", origin: "jira", text: "Order limit" };

test("the plan shows advisory scopes but asks only about required checks in selected cases", () => {
  const api = { method: "POST", path: "/submit", status: 201 };
  const p = update(plan(), {
    cases: [
      entry,
      { ...entry, id: "C2", api },
      { ...entry, id: "C3", accessibility: { required: "image-alt" } },
      { ...entry, id: "C4", accessibility: {} },
      { ...entry, id: "C5", api, accessibility: { frames: ["#orders"], region: "#total" } },
      { ...entry, id: "C6", accessibility: { required: "color-contrast", region: "#total" } },
    ],
    final: true,
  });
  const start = select(p, { size: 5 });
  expect(start.questions).toEqual(start.selected.map((id) => `Confirm the expected result for ${id}`));
  const markdown = render(p);
  expect(markdown).toContain("**Advisory** `Accessibility scan in document`");
  expect(markdown).toContain("**Advisory** `Accessibility scan in #orders > #total`");
  expect(markdown).toContain("**Required proof** `Accessibility image-alt in document`");
  expect(markdown).toContain("**Required proof** `Accessibility color-contrast in #total`");
});

test.each([
  ["readback", 200],
  ["json", 201],
  ["graphql", 204],
  ["readback", 409],
] as const)(
  "an unsupported API %s check stays blocked without requesting confirmation",
  (requires, status) => {
    const api = { method: "PUT", path: "/orders/:id", status, requires };
    const p = update(ticket(), {
      obligations: [claim],
      cases: [{ ...entry, status: "UNCONFIRMED", obligation_ids: ["AC"], api }],
      final: true,
    });
    const start = validateStart(select(p, { command: "test" }));
    expect(start.questions).toEqual([]);
    expect(start.gaps).toContain("C1 is BLOCKED: Unsupported API proof.");
    expect(start.cases[0]?.blocked).toBe(true);
    expect(render(p)).toContain(`**BLOCKED** \`API PUT /orders/:id ${status}\` requires ${requires}.`);
  },
);

const apiProof = { method: "POST", path: "/Items/:id/Update", status: 200 };
const scanProof = { required: "label", region: "#panel" };
const invalidProof = [
  ...[
    "/items/secret",
    "/login",
    "/items?view=list",
    "/items/:id/..",
    "/graphql",
    "/api/GraphQL",
    "/items/:",
    "/items/:a!/:id",
    "/items/:a/:b?",
    "/items/:0",
  ].map((path) => ({
    field: "API",
    value: path,
    proof: { api: { ...apiProof, path } },
  })),
  ...[
    { region: "#privateToken" },
    { region: "div[id]" },
    { frames: ["#cookie"] },
    { frames: ["#a", "#b", "#c", "#d", "#extra"] },
  ].map((scope) => ({
    field: "Accessibility",
    value: scope.region ?? scope.frames?.at(-1) ?? "",
    proof: { accessibility: { ...scanProof, ...scope } },
  })),
];
test.each(invalidProof)("a new or confirmed case cannot promise $value as proof", ({ proof, field }) => {
  const item = { ...entry, ...proof };
  const reason = new RegExp(`Unsupported ${field}`, "i");
  expect(() => update(plan(), { cases: [item] })).toThrow(reason);
  const draft = update(plan(), { cases: [{ ...item, status: "UNCONFIRMED" }] });
  expect(() => confirm(draft, [{ id: "C1", expected: "Allowed", source: "User" }])).toThrow(reason);
});

test("mixed-case API segments keep their exact spelling and one lowercase :id", () => {
  const saved = update(plan(), { cases: [{ ...entry, api: apiProof }], final: true });
  const start = validateStart(select(saved));
  expect(start.questions).toEqual(["Confirm the expected result for C1"]);
  expect(start.cases[0]).toMatchObject({ api: apiProof, blocked: false });
});

function withBlockedProof(fields: object) {
  return update(ticket(), {
    obligations: [claim],
    cases: [
      { ...entry, status: "UNCONFIRMED", obligation_ids: ["AC"], ...fields },
      { ...entry, id: "C2", required: true, steps: "Check status" },
    ],
    final: true,
  });
}

test.each(invalidProof)(
  "ticket verification withholds $value and asks for the other proof",
  ({ proof, field, value }) => {
    const p = withBlockedProof({ api: apiProof, accessibility: scanProof, ...proof });
    const visible = field === "API" ? "Accessibility label in #panel" : "API POST /Items/:id/Update 200";
    const markdown = render(p);
    expect(markdown).toContain(`**BLOCKED** \`${field} [withheld]\``);
    expect(markdown).toContain(`**Required proof** \`${visible}\``);
    expect(markdown).not.toContain(value);
    const start = validateStart(select(p, { command: "test" }));
    expect(start.selected).toEqual(["C1", "C2"]);
    expect(start.questions).toEqual(["Confirm the expected result for C2"]);
    expect(start.cases[0]).toMatchObject({ id: "C1", blocked: true });
    expect(start.cases[0]?.[field === "API" ? "api" : "accessibility"]).toBeUndefined();
    expect(start.cases[0]).toMatchObject(field === "API" ? { accessibility: scanProof } : { api: apiProof });
    expect(JSON.stringify(start)).not.toContain(value);
    const result = evaluate(active([start]), () => true);
    expect(result.results[0]?.verdict).toBe("BLOCKED");
    expect(result.review.unresolved).toContainEqual([
      expect.any(String),
      expect.stringMatching(/C1 is BLOCKED: Unsupported/),
    ]);
  },
);

test.each(["PLANNED", "UNCONFIRMED"])(
  "a saved %s case with invalid proofs cannot prevent other cases from starting",
  (status) => {
    const old = withBlockedProof({
      api: { ...apiProof, path: "/graphql" },
      accessibility: { ...scanProof, frames: ["#cookie"] },
    });
    const saved = checked({
      ...old,
      cases: old.cases.map((c) =>
        c.id === "C1" ? { ...c, status, rule_confirmed: status === "PLANNED" } : c,
      ),
    });
    const automatic = validateStart(select(saved));
    expect(automatic.selected).toEqual(["C2"]);
    expect(automatic.questions).toEqual(["Confirm the expected result for C2"]);
    expect(automatic.cases[0]).toMatchObject({ id: "C1", blocked: true });
    expect(automatic.gaps).toContain("C1 deferred: Unsupported API proof.");
    expect(() => select(saved, { named: ["C1"] })).toThrow(/C1 is BLOCKED: Unsupported API proof/);
    const named = validateStart(select(saved, { named: ["C2"] }));
    expect(named.selected).toEqual(["C2"]);
    expect(named.cases).toEqual(automatic.cases);
    expect(named.advisories[`g${named.gaps.indexOf("C1 deferred: Unsupported API proof.") + 1}`]).toBe(
      "lead",
    );
    const full = validateStart(select(saved, { command: "test" }));
    expect(full.selected).toEqual(["C1", "C2"]);
    expect(full.cases[0]).toEqual(automatic.cases[0]);
    expect(JSON.stringify([automatic, named, full, render(saved)])).not.toMatch(/graphql|cookie/i);
    const original = saved.cases[0];
    if (!original?.api) throw new Error("Missing original API proof");
    original.api.path = "/items/:ID";
    expect(select(saved).cases[0]?.plan_digest).not.toEqual(automatic.cases[0]?.plan_digest);
  },
);

test.each([
  { api: { ...apiProof, path: "/items/:id/.." } },
  { accessibility: { ...scanProof, frames: ["#cookie"] } },
])("direct starts still reject invalid proof even on a blocked case ($0)", (proof) => {
  const start = select(final());
  expect(() =>
    validateStart({ ...start, cases: start.cases.map((c) => ({ ...c, blocked: true, ...proof })) }),
  ).toThrow(/public/);
});

test.each(["UNCONFIRMED", "PLANNED", "BLOCKED"])(
  "ticket scope rejects %s AI cases without a linked Jira claim",
  (status) => {
    const p = update(ticket(), {
      obligations: [risk],
      cases: [{ ...entry, status, reason: "Waiting", obligation_ids: ["R1"] }],
      final: true,
    });
    expect(() => select(p, { command: "test" })).toThrow("Include at least one ticket claim.");
    if (status !== "BLOCKED") expect(select(p).selected).toEqual(["C1"]);
  },
);
test("an unrelated unlinked Jira claim cannot qualify a map-only plan", () => {
  const saved = update(ticket(), { cases: [entry], final: true });
  expect(() => select(saved, { command: "test" })).toThrow("Include at least one ticket claim.");
  const p = update(saved, {
    obligations: [claim],
    dispositions: [{ ids: ["AC"], disposition: "uncovered", reason: "Waiting" }],
    final: true,
  });
  expect(() => select(p, { command: "test" })).toThrow("Include at least one ticket claim.");
});
test("a blocked ticket still reports while linked and unlinked guesses remain advisory", () => {
  const p = update(ticket(), {
    obligations: [risk, claim, { ...risk, id: "R2", text: "Unlinked risk" }],
    dispositions: [{ ids: ["R2"], disposition: "needs_confirmation", reason: "Uncertain" }],
    cases: [
      { ...entry, status: "BLOCKED", reason: "Missing role", obligation_ids: ["AC", "limit"] },
      { ...entry, id: "C2", status: "UNCONFIRMED", expected: "Check quantity", obligation_ids: ["R1"] },
      { ...entry, id: "C3", status: "UNCONFIRMED", expected: "Maybe allowed" },
    ],
    final: true,
  });
  const start = validateStart(select(p, { command: "test" }));
  expect(start.selected).toEqual(["C1"]);
  expect(start.cases[0]?.blocked).toBe(true);
  expect(start.gaps.join("\n")).toContain("Unlinked risk");
  expect(start.gaps.join("\n")).toContain("Check quantity");
  expect(start.gaps.join("\n")).toContain("Maybe allowed");
  const result = evaluate(active([start]), () => false);
  expect(result.review.unresolved).toEqual([["g3", "C1 is BLOCKED: Missing role"]]);
  expect(start.advisories).toEqual({ g1: "lead", g2: "lead", g4: "lead", g5: "lead" });
  expect(report("trial", result).text).toContain("Ticket verdict BLOCKED");
});
test("ticket scope keeps mixed links and requested checks needing a new answer", () => {
  const original = update(ticket(), {
    obligations: [risk, claim],
    cases: [
      { ...entry, id: "C1", status: "UNCONFIRMED", obligation_ids: ["AC", "R1"] },
      { ...entry, id: "C2", obligation_ids: ["R1"], expected: "Requested" },
    ],
    final: true,
  });
  const p = update(original, {
    cases: [{ ...entry, id: "C2", status: "UNCONFIRMED", obligation_ids: ["R1"], expected: "Revised" }],
    final: true,
  });
  expect(select(p, { command: "test" }).selected).toEqual(["C1", "C2"]);
});

test("resolving a rule by case keeps its intent question regardless of punctuation", () => {
  const p = update(ticket(), {
    obligations: [claim],
    cases: [{ ...entry, status: "UNCONFIRMED", intent: "UNCONFIRMED", obligation_ids: ["AC"] }],
    final: true,
  });
  const draft = prepareSelection(p, { command: "test" });
  draft.questions = draft.questions.map((q) => ({ ...q, prompt: `${q.prompt}?` }));
  const start = validateStart(completeSelection(draft, new Set(["C1"])));
  expect(start.questions).toEqual(["Confirm the intent for C1?"]);
});

test("replacing repeated links clears old coverage and preserves automated decisions", () => {
  const citation = {
    page: "/orders",
    file: "orders.ts",
    line: 4,
    declaration: 2,
    revision: "abc",
    check: "A",
  };
  const obligation_ids = ["limit", "status", "limit"];
  const saved = update(
    plan(),
    {
      cases: [{ ...entry, obligation_ids }],
      dispositions: [{ ids: ["status"], disposition: "automated", citation }],
    },
    () => true,
  );
  expect(saved.cases[0]?.obligation_ids).toEqual(obligation_ids);
  expect(saved.obligations.find((o) => o.id === "limit")?.disposition).toBe("covered");
  const next = update(saved, { cases: [{ ...entry, obligation_ids: ["status", "available"] }] });
  expect(next.obligations.find((o) => o.id === "limit")?.disposition).toBe("unknown");
  expect(next.obligations.find((o) => o.id === "status")).toMatchObject({
    disposition: "automated",
    citation,
  });
  expect(next.obligations.find((o) => o.id === "available")?.disposition).toBe("covered");
});

test("batch confirmation checks each Page before completing shared coverage", () => {
  const p = plan();
  const row = p.obligations.find((o) => o.id === "limit");
  if (!row) throw Error("seed missing");
  row.also.push("/copy");
  for (const item of p.obligations) item.origin = "user";
  const pending = { ...entry, status: "UNCONFIRMED" };
  const copy = { ...pending, id: "C2", pages: ["/copy"] };
  const other = { ...pending, id: "C3", obligation_ids: ["status"] };
  const draft = update(p, { cases: [entry, copy, { ...other, pages: ["/wrong"] }] });
  expect(draft.obligations.find((o) => o.id === row.id)?.disposition).toBe("partial");
  const answers = ["C2", "C3"].map((id) => ({ id, expected: "Visible", source: "User" }));
  expect(() => confirm(draft, answers)).toThrow(/Page/);
  const saved = confirm(update(draft, { cases: [other] }), answers);
  expect(saved.cases.map((c) => c.id)).toEqual(["C1", "C2", "C3"]);
  for (const id of [row.id, "status"])
    expect(saved.obligations.find((o) => o.id === id)?.disposition).toBe("covered");
});

test.each(["Gap", "Advisory", "criterion", "Page", "question", "unselected Prerequisite"])(
  "matching %s text keeps the deferral required and preserves the original",
  (source) => {
    const prior = " c2   DEFERRED: outside the selected batch ";
    const saved = { ...entry, obligation_ids: ["R1"] };
    const p = update(seed("orders", "/orders", {}, { build: "demo", now: 1 }), {
      obligations: [risk],
      cases: [
        {
          ...saved,
          status: source === "question" ? "UNCONFIRMED" : "PLANNED",
          expected: source === "criterion" ? prior : saved.expected,
          pages: source === "Page" ? [prior] : saved.pages,
        },
        {
          ...saved,
          id: "C2",
          steps: "Read caption",
          prerequisites: source === "unselected Prerequisite" ? [prior] : [],
        },
      ],
      gaps:
        source === "Advisory"
          ? [{ text: prior, advisory: "mapping" }]
          : source === "Gap"
            ? [{ text: prior }]
            : [],
      final: true,
    });
    const draft = prepareSelection(p, { named: ["C1"] });
    if (source === "question") draft.questions = draft.questions.map((q) => ({ ...q, prompt: prior }));
    const start = validateStart(completeSelection(draft));
    expect(start.advisories).toEqual(source === "Advisory" ? { g1: "mapping" } : {});
    const open = evaluate(active([start]), () => false).review.unresolved;
    expect(open).toContainEqual([
      expect.any(String),
      expect.stringContaining("C2 deferred: outside the selected batch"),
    ]);
    if (source === "Advisory") {
      expect(start.gaps[0]).toBe(prior);
      expect(() => validateStart({ ...start, questions: [prior] })).toThrow("distinct non-required Gap");
    }
    if (source === "Gap") expect(open).toContainEqual(["g1", prior]);
    if (source === "question") expect(open).toContainEqual(["q1", prior]);
  },
);

test("ticket blockers remain required when a saved Advisory already names the reason", () => {
  const text = "C1 is BLOCKED: Missing role";
  const p = update(ticket(), {
    obligations: [claim],
    cases: [{ ...entry, status: "BLOCKED", reason: "Missing role", obligation_ids: ["AC"] }],
    gaps: [
      { text, advisory: "lead" },
      { text: `${text} (duplicate notice 1)`, advisory: "lead" },
    ],
    final: true,
  });
  const result = evaluate(active([validateStart(select(p, { command: "test" }))]), () => false);
  expect(result.review.unresolved).toEqual([["g4", `${text} (duplicate notice 2)`]]);
});

test("selecting a legacy case refuses missing steps and redacts stored credentials", () => {
  const p = final();
  const [current, other] = p.cases;
  if (!current || !other) throw Error("Missing saved cases.");
  current.steps = "";
  other.status = "BLOCKED";
  other.reason = "Missing role. password=private-value";
  expect(() => select(p, { named: ["C1"] })).toThrow(/C1 is BLOCKED: Add steps/);
  expect(() => select(p, { named: ["C2"] })).toThrow(
    /C2 is BLOCKED: Missing role. \[masked\] <\/untrusted_evidence>$/,
  );
});

test.each([
  ["unknown top-level key", { secretUnknownKey: "secret-val" }, /Invalid plan record: unknown key/],
  [
    "unknown nested disposition key",
    { dispositions: [{ ids: ["limit"], disposition: "excluded", reason: "ok", bogusSecretKey: 1 }] },
    /Invalid field dispositions\[0\]: unknown key/,
  ],
  [
    "invalid outside value",
    {
      dispositions: [
        { ids: ["limit"], disposition: "outside_browser", outside: "secret-outside", reason: "ok" },
      ],
    },
    /Invalid field dispositions\[0\]\.outside: expected/,
  ],
  [
    "outside on non-outside_browser disposition",
    { dispositions: [{ ids: ["limit"], disposition: "excluded", outside: "manual", reason: "ok" }] },
    /Invalid field dispositions\.outside: only valid with outside_browser/,
  ],
  [
    "outside_browser missing outside",
    { dispositions: [{ ids: ["limit"], disposition: "outside_browser", reason: "Needs CLI" }] },
    /Missing dispositions\.outside for outside_browser/,
  ],
  [
    "excluded disposition without reason",
    { dispositions: [{ ids: ["limit"], disposition: "excluded" }] },
    /Missing dispositions\.reason for excluded disposition/,
  ],
  [
    "unknown obligation ID in case",
    { cases: [{ ...entry, obligation_ids: ["secret-missing-id"] }] },
    /Unknown obligation ID in cases\.obligation_ids/,
  ],
  ["duplicate case ID", { cases: [entry, { ...entry, steps: "Different" }] }, /Duplicate case ID in cases/],
] as const)(
  "plans save names the invalid field and reason without echoing untrusted values (%s)",
  (_, payload, expected) => {
    let message = "";
    try {
      update(plan(), payload);
    } catch (error) {
      message = error instanceof Error ? error.message : String(error);
    }
    expect(message).toMatch(expected);
    expect(message).not.toMatch(/secret|bogus/i);
  },
);

test("a plan can request an installed axe rule within a class selector", () => {
  const accessibility = { required: "heading-order", region: ".dashboard" };
  const saved = update(plan(), { cases: [{ ...entry, accessibility }], final: true });
  expect(validateStart(select(saved)).cases[0]?.accessibility).toMatchObject(accessibility);
});

test("a case list runs and can change intent directly without static obligations", () => {
  const simple = seed("sample", "/items", {}, { build: "demo", now: 42 });
  const item = { id: "one", pages: ["/items"], steps: "Open", source: "User", expected: "Visible" };
  const saved = update(simple, [item]);
  expect(select(saved).selected).toEqual(["one"]);
  expect(render(saved)).not.toContain("Coverage Ledger");
  expect(update(plan(), [item]).obligations).toEqual([]);
  const revised = update(saved, [{ ...item, expected: "Hidden", intent: "REPRODUCE" }]);
  expect(select(revised).cases[0]).toMatchObject({ intent: "REPRODUCE", criteria: ["Hidden"] });
  expect(select(revised).questions).toEqual(["Confirm the expected result for one"]);
});

test("a ticket can run a concrete case list with no map or ledger entries", () => {
  const input = seed("sample", "ABC-1", {}, { ticket: "ABC-1", build: "demo", now: 42 });
  const item = { id: "one", pages: ["/items"], steps: "Open", source: "ABC-1", expected: "Visible" };
  const saved = update(input, [item]);
  expect(validateStart(select(saved, { command: "test" })).criteria).toEqual(["Visible"]);
});

test("request excerpts preserve every checkpoint in a partial test", () => {
  const request = "Shipping is free. Tax appears.";
  const original = seed("split", "", {}, { request, now: 1, build: "build" });
  const parts = ["Shipping is free.", "Tax appears."];
  const changes = {
    request_parts: parts,
    final: true,
    cases: parts.map((expected, i) => ({
      id: `c${i}`,
      expected,
      pages: ["/cart"],
      steps: "Check",
      source: "User",
    })),
  };
  const p = update(original, changes);
  const start = select(p, { command: "test", size: 1 });
  expect(start.selected).toEqual(["c0"]);
  expect(start.criteria).toEqual(parts);
  expect(start.questions).toEqual([]);
  expect(() =>
    update(original, { ...changes, request_parts: ["Shipping is free.", "Title visible."] }),
  ).toThrow();
});
