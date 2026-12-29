import { mkdtempSync, readdirSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { expect, onTestFinished, test } from "vitest";
import { preview } from "../src/core/report/index.ts";
import { report } from "../src/surface/report/index.ts";

const context = {
  build: "tool",
  revision: "",
  environment: "https://app.example.test",
  now: 42,
  verify: () => false,
};
function candidate(id: string, page = `web:/items/${id}`) {
  return {
    id,
    page,
    basis: "rule",
    priority: "P1",
    risk: "Missing item",
    source: "Requirement R1",
    conditions: "Viewer",
    checkpoint: "Open details",
  };
}

test.each([
  ["bug-hunt", "CHECK BEHAVIOR", "CHECK BEHAVIOR", "CHECK BEHAVIOR"],
  ["regression", "REPRODUCE", "UNCONFIRMED", "VERIFY FIX"],
  ["smoke", "REPRODUCE", "UNCONFIRMED", "VERIFY FIX"],
])(
  "%s uses its own defaults while honoring explicit goals and blocking unproven fixes",
  (mode, symptom, unknown, fix) => {
    const proof = {
      deployment_fix: "patch",
      deployment: {
        source: "user",
        revision: "new",
        component: "web",
        environment: context.environment,
        correction: "patch",
        observed_ms: 12,
      },
    };
    const cases = [
      { ...candidate("A"), basis: "symptom" },
      { ...candidate("B"), basis: "unknown", goal: null },
      { ...candidate("C"), ...proof },
      { ...candidate("D"), goal: "REPRODUCE" },
      { ...candidate("E"), goal: "UNCONFIRMED" },
      { ...candidate("F"), goal: "CHECK BEHAVIOR", ...proof },
      { ...candidate("G"), goal: "VERIFY FIX", ...proof },
      { ...candidate("H"), goal: "VERIFY FIX" },
    ];
    expect(preview({ kind: "plan", mode, cases }, context)).toContain(
      [
        `A | ${symptom} | unknown | selected`,
        `B | ${unknown} | unknown | selected`,
        `C | ${fix} | unknown | selected`,
        "D | REPRODUCE | unknown | selected",
        "E | UNCONFIRMED | unknown | selected",
        "F | CHECK BEHAVIOR | unknown | selected",
        "G | VERIFY FIX | unknown | selected",
        `H | VERIFY FIX | unknown | ${mode === "smoke" ? "Gap cap" : "selected"} | BLOCKED deployment`,
      ].join("\n"),
    );
  },
);

const route = "web:/items/:id";
const alias = "web:/items/:item/";
function hunt(cases: unknown[], options = {}) {
  return preview({ kind: "plan", mode: "bug-hunt", cases, ...options }, context);
}

test("a hunt keeps the required alias first and counts ten distinct Pages before asking for progress", () => {
  const rows = hunt([
    candidate("Earlier", route),
    { ...candidate("Required", alias), basis: "symptom", source: "User", required: true },
    { ...candidate("OtherRisk", route), risk: "Missing price" },
    { ...candidate("API"), outside: "API" },
    candidate("Bare", "/items/:id"),
    candidate("Admin", "admin:/items/:id"),
    candidate("Optional", "web:/items/:id?"),
    candidate("Renamed", "web:/items/:item?"),
    candidate("First", "web:/items/123"),
    candidate("Second", "web:/items/456"),
    candidate("Label", "Modal: Settings"),
    candidate("OtherLabel", "Modal: Settings/"),
    candidate("Tenth"),
    { ...candidate("Eleventh"), expand: "New risk" },
  ]);
  expect(rows).toContain(
    "Required | CHECK BEHAVIOR | unknown | selected\nEarlier | CHECK BEHAVIOR | unknown | duplicate Required",
  );
  expect(rows).toContain("OtherRisk | CHECK BEHAVIOR | unknown | selected");
  expect(rows).toContain("API | CHECK BEHAVIOR | unknown | outside API");
  expect(rows).toContain("Tenth | CHECK BEHAVIOR | unknown | selected");
  expect(rows).toContain("Eleventh | CHECK BEHAVIOR | unknown | Gap no progress");
});

test.each([
  ["bug-hunt", route, {}, "full"],
  ["bug-hunt", route, { conditions: "Admin" }, "partial"],
  ["bug-hunt", route, { checkpoint: "Reload" }, "partial"],
  ["bug-hunt", route, { risk: "Missing price" }, "unrelated"],
  ["bug-hunt", "/items/:id", {}, "unrelated"],
  ["bug-hunt", "admin:/items/:id", {}, "unrelated"],
  ["bug-hunt", route, { revision: "stale" }, "unknown"],
  ["smoke", route, {}, "unrelated"],
  ["regression", route, {}, "unrelated"],
] as const)("%s compares %s with the verified assertion (%j) as %s", (mode, page, changes, rating) => {
  const row = candidate("A", page);
  const assertion = {
    page: alias,
    conditions: row.conditions,
    checkpoint: row.checkpoint,
    risk: row.risk,
    file: "web:items.spec.ts",
    line: 2,
    declaration: 1,
    check: "expect(title).toBeVisible()",
    revision: "123456abcdef7890",
    ...changes,
  };
  const result = preview(
    { kind: "plan", mode, cases: [{ ...row, assertion }] },
    {
      ...context,
      verify: (p) => p.page === alias && p.revision === "123456abcdef7890",
    },
  );
  expect(result).toContain(`A | CHECK BEHAVIOR | ${rating} | selected`);
});

const initial = Array.from({ length: 10 }, (_, i) => candidate(`C${i + 1}`));
const progress = { C1: "Verified the viewer role" };

test("a Gap leaves the eleventh Page open for a justified alias and the sixteenth outside the cap", () => {
  const rows = hunt(
    [
      ...initial,
      candidate("Gap", route),
      { ...candidate("Admitted", alias), expand: "New risk" },
      candidate("Later", route),
      ...Array.from({ length: 5 }, (_, i) => ({ ...candidate(`C${i + 12}`), expand: "Distinct risk" })),
      { ...candidate("Outside", "web:/items/C16"), outside: "manual" },
    ],
    { progress },
  );
  expect(rows).toContain("Gap | CHECK BEHAVIOR | unknown | Gap reason");
  expect(rows).toContain("Admitted | CHECK BEHAVIOR | unknown | expanded");
  expect(rows).toContain("Later | CHECK BEHAVIOR | unknown | duplicate Admitted");
  expect(rows).toContain("C15 | CHECK BEHAVIOR | unknown | expanded");
  expect(rows).toContain("C16 | CHECK BEHAVIOR | unknown | Gap cap");
  expect(rows).toContain("Outside | CHECK BEHAVIOR | unknown | outside manual");
});

test.each(["equivalent", "unrelated", "limit", "safety"])(
  "a %s stop explains each omitted alias despite progress and expansion reasons",
  (stop) => {
    const rows = hunt(
      [
        ...initial,
        { ...candidate("A", route), expand: "New risk" },
        { ...candidate("B", alias), expand: "Further evidence" },
      ],
      { progress, stop },
    );
    expect(rows).toContain(`A | CHECK BEHAVIOR | unknown | Gap ${stop}`);
    expect(rows).toContain(`B | CHECK BEHAVIOR | unknown | Gap ${stop}`);
  },
);

test("a Page alias only merges risks with matching conditions, checkpoint, goal and outside category", () => {
  const rows = hunt([
    candidate("Original", route),
    { ...candidate("Role", alias), conditions: "Editor" },
    { ...candidate("Time", alias), checkpoint: "After reload" },
    { ...candidate("Fix", alias), goal: "VERIFY FIX" },
    { ...candidate("Manual", alias), outside: "manual" },
    { ...candidate("Unit", route), outside: "unit" },
    { ...candidate("Alias", route), outside: "manual" },
  ]);
  expect(rows).toContain("Role | CHECK BEHAVIOR | unknown | selected");
  expect(rows).toContain("Time | CHECK BEHAVIOR | unknown | selected");
  expect(rows).toContain("Fix | VERIFY FIX | unknown | selected | BLOCKED deployment");
  expect(rows).toContain("Manual | CHECK BEHAVIOR | unknown | outside manual");
  expect(rows).toContain("Unit | CHECK BEHAVIOR | unknown | outside unit");
  expect(rows).toContain("Alias | CHECK BEHAVIOR | unknown | duplicate Manual");
});

test.each(["smoke", "regression"])("%s keeps its original Page spelling for duplicate decisions", (mode) => {
  const cases = [candidate("A", route), candidate("B", alias), candidate("C", route)];
  const result = preview({ kind: "plan", mode, cases }, context);
  expect(result).toContain("B | CHECK BEHAVIOR | unknown | selected");
  expect(result).toContain("C | CHECK BEHAVIOR | unknown | duplicate A");
});

test("the report command groups bare routes without creating a ledger or Run Report", async () => {
  const root = mkdtempSync(join(tmpdir(), "hunt-preview-"));
  onTestFinished(() => rmSync(root, { recursive: true, force: true }));
  const cases = [candidate("A", "/items/:id"), candidate("B", "/items/:item/")];
  const plan = JSON.stringify({ kind: "plan", mode: "bug-hunt", cases });
  const result = await report(["preview", "--record", plan], "", root);
  expect(result).toContain("B | CHECK BEHAVIOR | unknown | duplicate A");
  expect(readdirSync(root)).toEqual([]);
});
