import { hash } from "node:crypto";
import { chmodSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { expect, onTestFinished, test } from "vitest";
import { seed, update } from "../src/core/plan/index.ts";
import { connectLedger } from "../src/store/db.ts";
import { savePlan } from "../src/store/plans.ts";
import { discoveryCommand } from "./discovery-command.ts";

const claim = { id: "AC", origin: "jira", text: "Allow\n  five seats." };
const entry = {
  id: "C1",
  obligation_ids: ["AC"],
  pages: ["/one"],
  priority: "P1",
  intent: "CHECK BEHAVIOR",
  status: "PLANNED",
  steps: "Enter five",
  expected: "Allowed",
  source: "User",
};

function scenario(
  record: unknown = { obligations: [claim], cases: [entry] },
  inventory: unknown = { pages: [] },
  target = "QA-1",
  trusted = false,
) {
  const home = mkdtempSync(join(tmpdir(), "plan-check-"));
  onTestFinished(() => rmSync(home, { recursive: true, force: true }));
  const cwd = join(home, "project");
  mkdirSync(cwd);
  mkdirSync(join(cwd, ".dokimos"), { mode: 0o700 });
  const file = (path: string, text: string) => writeFileSync(join(cwd, path), text, { mode: 0o600 });
  file(
    ".dokimos/config.toml",
    '[app]\nbase_url="https://app.test"\n[[repos]]\nid="ui"\nrole="frontend"\nroot="."\n[jira]\nproject_key="QA"\n' +
      (trusted ? 'trusted_criteria_site="https://jira.test"\ntrusted_criteria=["description"]\n' : ""),
  );
  const db = connectLedger(join(cwd, ".dokimos/ledger.db"));
  try {
    const plan = seed("demo", target, inventory, {
      ticket: target === "QA-1" ? target : "",
      build: "release",
      now: 42,
    });
    savePlan(
      db,
      update(plan, record, () => true),
    );
  } finally {
    db.close();
  }
  function check(fields: unknown, replies?: unknown[]) {
    const result = discoveryCommand(cwd, ["plans", "check", "demo", "--no-sync"], {
      issue: { fields, key: "QA-1", self: "https://jira.test/rest/api/3/issue/QA-1" },
      replies,
      trusted,
    });
    if (result.status) throw Error(result.stderr);
    return result.stdout;
  }
  return { check, file, cwd };
}

test("ticket comparisons ignore whitespace but preserve punctuation and case", () => {
  const { check } = scenario();
  expect(check({ summary: "Allow five\tseats." })).toContain("Stale Cases (0)");
  for (const summary of ["allow five seats.", "Allow five seats"])
    expect(check({ summary })).toContain("Stale Cases (1): C1");
});

test.each([null, { summary: "No claim here", comment: { comments: [], total: 1 } }])(
  "incomplete ticket %j leaves its claim and case unchecked",
  (fields) => {
    const { check } = scenario();
    const report = check(fields);
    expect(report).toContain("Unchecked: AC");
    expect(report).toContain("Unchecked Cases: C1");
    expect(report).toContain("Stale Cases (0)");
    expect(report).toContain("Gap: ticket unavailable or incomplete.");
  },
);

test("unavailable proof needs review while changed or removed tests count as drift", () => {
  const source = "test('orders',()=>{})";
  const citation = {
    page: "/one",
    file: "ui:Order.test.ts",
    revision: hash("sha256", source),
    declaration: 1,
    line: 2,
    check: "Allowed",
  };
  const { check, file, cwd } = scenario({
    obligations: [{ ...claim, page: "/one", origin: "ai" }],
    cases: [entry],
    dispositions: [{ ids: ["AC"], disposition: "automated", citation }],
  });
  const report = () => check({ summary: "Test" });
  expect(report()).toContain("Unchecked Cases: C1");
  file("Order.test.ts", source);
  function sync() {
    const synced = discoveryCommand(cwd, ["map", "sync"], {});
    if (synced.status) throw Error(synced.stderr);
  }
  sync();
  file("Order.test.ts", "test('orders changed',()=>{})");
  chmodSync(join(cwd, "Order.test.ts"), 0o666);
  expect(report()).toContain("Unchecked Cases: C1");
  chmodSync(join(cwd, "Order.test.ts"), 0o600);
  expect(report()).toContain("Stale Cases (1): C1");
  sync();
  file("Order.test.ts", source);
  const restored = report();
  expect(restored).toContain("Stale Cases (0)");
  expect(restored).toContain("Unchecked Cases: C1");
  rmSync(join(cwd, "Order.test.ts"));
  expect(report()).toContain("Stale Cases (1): C1");
  sync();
  expect(report()).toContain("Stale Cases (1): C1");
}, 15000);

test("counts and recovery survive even when the changed list exceeds the evidence fence", () => {
  const obligations = Array.from({ length: 500 }, (_, i) => ({ ...claim, id: `long-claim-name-${i}` }));
  const { check } = scenario({ obligations });
  const report = check({ summary: "No claims" });
  expect(report.split("Changed:")[0]).toContain(
    "Stale Cases (0) · Changed (500) · New (0) · Unchecked (0) · Unchecked Cases (0) · Gaps (1)",
  );
  expect(report).toContain("… (more omitted)");
  expect(report).toContain("plans demo --inventory");
  expect(report).toContain("Gap: no specific source target");
  expect(report.length).toBeLessThan(6050);
});

test("a partial ticket leaves missing targets unchecked alongside verified map changes", () => {
  const rule = { kind: "rule", id: "limit", digest: "before", text: "Limited" };
  const { check } = scenario(
    { obligations: [claim], cases: [{ ...entry, obligation_ids: ["AC", "limit", "other"] }] },
    {
      pages: [{ route: "/one", obligations: [rule, { ...rule, id: "other" }] }],
    },
  );
  const generation = "a".repeat(64);
  const data = { generation, pages: [{ route: "/one", obligations: [{ ...rule, digest: "after" }] }] };
  const report = check({ summary: "Check /one", comment: { comments: [], total: 1 } }, [
    { outcome: "ok", generation, data, text: "" },
  ]);
  expect(report).toContain("Stale Cases (1): C1");
  expect(report).toContain("Changed (1)");
  expect(report).toContain("Changed: limit");
  expect(report).toContain("Unchecked: other, AC");
  expect(report).toContain("Unchecked Cases: C1");
});

test.each([
  { also: [], changed: 0, unchecked: 1 },
  { also: ["/three"], changed: 1, unchecked: 0 },
])(
  "a partial ticket distinguishes missing and new Pages for a shared rule ($also)",
  ({ also, changed, unchecked }) => {
    const rule = { kind: "rule", id: "limit", digest: "same", text: "Limited" };
    const { check } = scenario(
      { cases: [{ ...entry, obligation_ids: ["limit"] }] },
      { pages: [{ route: "/one", obligations: [{ ...rule, also: ["/two"] }] }] },
    );
    const generation = "a".repeat(64);
    const data = { generation, pages: [{ route: "/one", obligations: [{ ...rule, also }] }] };
    const report = check({ summary: "Check /one", comment: { comments: [], total: 1 } }, [
      { outcome: "ok", generation, data, text: "" },
    ]);
    expect(report).toContain(`Stale Cases (${changed})`);
    expect(report).toContain(`Unchecked Cases (${unchecked})`);
  },
);

test.each([undefined, [{ outcome: "failed", text: "Gap: lookup failed" }]])(
  "a missing map or failed direct lookup leaves mapped cases unchecked (%j)",
  (replies) => {
    const rule = { kind: "rule", id: "limit", digest: "same", text: "Limited" };
    const { check } = scenario(
      { cases: [{ ...entry, obligation_ids: ["limit"] }] },
      { pages: [{ route: "/one", obligations: [rule] }] },
      "/one",
    );
    const report = check(null, replies);
    expect(report).toContain("Stale Cases (0)");
    expect(report).toContain("Unchecked: limit");
    expect(report).toContain("Unchecked Cases: C1");
  },
);

test("verified Jira lines follow their field revision even with stale or incomplete comments", () => {
  const text = "Allow five seats.";
  const revision = hash("sha256", JSON.stringify([["description", text]])).slice(0, 16);
  const source = `jira https://jira.test QA-1 description ${revision}`;
  const { check } = scenario(
    { obligations: [{ ...claim, text }], cases: [{ ...entry, expected: text, source }] },
    {},
    "QA-1",
    true,
  );
  expect(
    check({ description: "Allow ten seats.", comment: { comments: [{ body: text }], total: 1 } }),
  ).toContain("Stale Cases (1): C1");
  expect(check({ description: text, comment: { comments: [], total: 1 } })).toContain("Unchecked (0)");
  expect(check({ description: `${text}\nMore` })).toContain("Changed: AC");
  expect(check({ description: `${text}\n${text}` })).toContain("Unchecked: AC");
});
