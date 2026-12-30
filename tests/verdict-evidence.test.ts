import { existsSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import * as v from "valibot";
import { expect, onTestFinished, test } from "vitest";
import { outcome } from "../src/core/models.ts";
import { seed, update } from "../src/core/plan/index.ts";
import { render } from "../src/core/report/index.ts";
import { connectLedger } from "../src/store/db.ts";
import { evaluateRun, prepareBatch, record, startRun } from "../src/store/report.ts";
import { report } from "../src/surface/report/index.ts";

const png = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGJiYGAAAAAA///5C/FYAAAABklEQVQDAAAMAAMmccOwAAAAAElFTkSuQmCC",
  "base64",
);
const baseCounts = {
  console: 0,
  page: 0,
  http: 0,
  graphql_checked: 0,
  graphql_errors: 0,
  graphql_incomplete: 0,
};

function setup() {
  const root = mkdtempSync(join(tmpdir(), "phase3-verdict-"));
  const data = join(root, ".dokimos");
  mkdirSync(data, { mode: 0o700 });
  writeFileSync(
    join(data, "config.toml"),
    '[app]\nbase_url="https://staging.example.test"\nrevision="r-300"\n',
    {
      mode: 0o600,
    },
  );
  const db = connectLedger(join(data, "ledger.db"));
  onTestFinished(() => {
    db.close();
    rmSync(root, { recursive: true, force: true });
  });
  return { root, db };
}

function shot(root: string, run: string, name: string) {
  const rel = `.dokimos/runs/${run}/${name}.png`;
  mkdirSync(join(root, ".dokimos/runs", run), { recursive: true, mode: 0o700 });
  writeFileSync(join(root, rel), png, { mode: 0o600 });
  return rel;
}

function obs(screenshot: string, route: string, counts: Record<string, number> = baseCounts) {
  const r = v.parse(outcome, {
    result: {
      ok: true,
      steps_completed: 1,
      current_url: `https://staging.example.test${route}`,
      matched_route: route,
      evidence: counts,
      screenshot_path: screenshot,
    },
  }).result;
  if (!r) throw new Error("Missing result.");
  return r;
}

test("final plan defaults untouched map candidates to uncovered while still requiring ticket obligations and exclusion reasons", () => {
  const plan = seed(
    "p3-plan",
    "PROJ-30",
    {
      pages: [
        {
          route: "/tickets/new",
          obligations: [
            {
              id: "map:hint1",
              kind: "rule",
              text: "Unrelated max length on helper",
              digest: "d2",
              also: [],
              seeds: [],
            },
          ],
        },
      ],
    },
    { build: "release", now: 42, ticket: "PROJ-30" },
  );
  const withTicket = update(plan, {
    obligations: [{ id: "ticket:1", text: "Rename priority label", page: "/tickets/new", origin: "jira" }],
  });

  expect(() => update(withTicket, { final: true })).toThrow("Unknown obligations: ticket:1");
  expect(() =>
    update(withTicket, {
      dispositions: [{ ids: ["ticket:1"], disposition: "excluded", reason: "   " }],
      final: true,
    }),
  ).toThrow(/reason/i);

  const saved = update(withTicket, {
    cases: [
      {
        id: "C1",
        obligation_ids: ["ticket:1"],
        status: "PLANNED",
        intent: "VERIFY FIX",
        priority: "P0",
        pages: ["/tickets/new"],
        source: "Jira AC1",
        steps: "Verify Critical label",
        expected: "Priority shows Critical",
      },
    ],
    final: true,
  });
  expect(saved.obligations.find((o) => o.id === "ticket:1")?.disposition).toBe("covered");
  expect(saved.obligations.find((o) => o.id === "map:hint1")).toMatchObject({
    disposition: "uncovered",
    reason: "Unreviewed map candidate",
  });
});

test("persistence cases reject a standalone read-only UI check and pass only after save, reload, and readback", () => {
  const { root, db } = setup();
  const c1 = {
    id: "C1",
    intent: "CHECK BEHAVIOR",
    criteria: ["Saved priority persists across reload"],
    pages: ["/tickets/1"],
    prerequisites: ["SupportAgent"],
    persistence: true,
  };
  startRun(
    db,
    "persist-run",
    {
      kind: "start",
      command: "test",
      ticket: "PROJ-31",
      criteria: c1.criteria,
      pages: c1.pages,
      cases: [c1],
      selected: ["C1"],
    },
    root,
  );
  const append = (data: unknown) => record(db, "persist-run", data, { workspace: root });

  const b1 = append([
    {
      kind: "decision",
      case: "C1",
      attempt: 1,
      rule: "Current",
      note: "Check heading only without saving",
      expected: "Priority persists after reload",
      source: "User this run",
      authorized: true,
      verified: true,
    },
    { kind: "batch", case: "C1", attempt: 1, revision: "r-300", record: "rec1" },
  ]).batch;
  const p1 = prepareBatch(db, root, b1);
  p1.claim(["check"]);
  p1.observe(obs(shot(root, "persist-run", "read-only"), "/tickets/1"));
  append({
    kind: "assessment",
    case: "C1",
    attempt: 1,
    batch: b1,
    actual: "Heading visible",
    conclusion: "match",
    decisive: true,
    viewed: true,
  });
  expect(evaluateRun(db, "persist-run", root).results[0]?.verdict).toBe("BLOCKED");

  const b2a = append([
    {
      kind: "decision",
      case: "C1",
      attempt: 2,
      rule: "Current",
      note: "Save, reload, and verify readback",
      expected: "Priority persists after reload",
      source: "User this run",
      authorized: true,
      verified: true,
    },
    { kind: "batch", case: "C1", attempt: 2, revision: "r-300", record: "rec1" },
  ]).batch;
  const p2a = prepareBatch(db, root, b2a);
  p2a.claim(["click"]);
  p2a.observe(obs(shot(root, "persist-run", "saved"), "/tickets/1"));

  const b2b = append({ kind: "batch", case: "C1", attempt: 2, revision: "r-300", record: "rec1" }).batch;
  const p2b = prepareBatch(db, root, b2b);
  p2b.claim(["reload"]);
  p2b.observe(obs(shot(root, "persist-run", "reloaded"), "/tickets/1"));

  const b2w = append({ kind: "batch", case: "C1", attempt: 2, revision: "r-300", record: "rec1" }).batch;
  const p2w = prepareBatch(db, root, b2w);
  p2w.claim(["wait"]);
  p2w.observe(obs(shot(root, "persist-run", "waited-only"), "/tickets/1"));
  append({
    kind: "assessment",
    case: "C1",
    attempt: 2,
    batch: b2w,
    actual: "Waited after reload without checking value",
    conclusion: "match",
    decisive: true,
    viewed: true,
  });
  expect(evaluateRun(db, "persist-run", root).results[0]?.verdict).toBe("BLOCKED");

  const b3a = append([
    {
      kind: "decision",
      case: "C1",
      attempt: 3,
      rule: "Current",
      note: "Save, reload, and explicitly check value",
      expected: "Priority persists after reload",
      source: "User this run",
      authorized: true,
      verified: true,
    },
    { kind: "batch", case: "C1", attempt: 3, revision: "r-300", record: "rec1" },
  ]).batch;
  const p3a = prepareBatch(db, root, b3a);
  p3a.claim(["click"]);
  p3a.observe(obs(shot(root, "persist-run", "saved3"), "/tickets/1"));
  const b3b = append({ kind: "batch", case: "C1", attempt: 3, revision: "r-300", record: "rec1" }).batch;
  const p3b = prepareBatch(db, root, b3b);
  p3b.claim(["reload"]);
  p3b.observe(obs(shot(root, "persist-run", "reloaded3"), "/tickets/1"));
  const b3c = append({ kind: "batch", case: "C1", attempt: 3, revision: "r-300", record: "rec1" }).batch;
  const p3c = prepareBatch(db, root, b3c);
  p3c.claim(["check"]);
  p3c.observe(obs(shot(root, "persist-run", "verified3"), "/tickets/1"));

  append({
    kind: "assessment",
    case: "C1",
    attempt: 3,
    batch: b3c,
    actual: "Priority remained Critical after reload",
    conclusion: "match",
    decisive: true,
    viewed: true,
  });
  expect(evaluateRun(db, "persist-run", root).results[0]?.verdict).toBe("PASS");
});

test("expected HTTP 403 is counted separately from unexplained errors and blocks pass when absent", () => {
  const { root, db } = setup();
  const c1 = {
    id: "C1",
    intent: "CHECK BEHAVIOR",
    criteria: ["Non-admin receives HTTP 403 on /admin/sla"],
    pages: ["/admin/sla"],
    prerequisites: ["SupportAgent"],
    expected_http: 403 as const,
  };
  startRun(
    db,
    "rbac-run",
    {
      kind: "start",
      command: "test",
      ticket: "PROJ-32",
      criteria: c1.criteria,
      pages: c1.pages,
      cases: [c1],
      selected: ["C1"],
    },
    root,
  );
  const append = (data: unknown) => record(db, "rbac-run", data, { workspace: root });

  const b1 = append([
    {
      kind: "decision",
      case: "C1",
      attempt: 1,
      rule: "Current",
      note: "No 403 recorded",
      expected: "HTTP 403 denied",
      source: "User this run",
      authorized: true,
      verified: true,
    },
    { kind: "batch", case: "C1", attempt: 1, revision: "r-300", record: "sla1" },
  ]).batch;
  const p1 = prepareBatch(db, root, b1);
  p1.claim(["check"]);
  p1.observe(obs(shot(root, "rbac-run", "no403"), "/admin/sla", baseCounts));
  append({
    kind: "assessment",
    case: "C1",
    attempt: 1,
    batch: b1,
    actual: "Access denied text shown",
    conclusion: "match",
    decisive: true,
    viewed: true,
  });
  expect(evaluateRun(db, "rbac-run", root).results[0]?.verdict).toBe("BLOCKED");

  const b2 = append([
    {
      kind: "decision",
      case: "C1",
      attempt: 2,
      rule: "Current",
      note: "Expected 403 observed separately from errors",
      expected: "HTTP 403 denied",
      source: "User this run",
      authorized: true,
      verified: true,
    },
    { kind: "batch", case: "C1", attempt: 2, revision: "r-300", record: "sla1" },
  ]).batch;
  const p2 = prepareBatch(db, root, b2);
  p2.claim(["check"]);
  p2.observe(obs(shot(root, "rbac-run", "got403"), "/admin/sla", { ...baseCounts, http_expected: 1 }));
  append({
    kind: "assessment",
    case: "C1",
    attempt: 2,
    batch: b2,
    actual: "HTTP 403 returned as expected",
    conclusion: "match",
    decisive: true,
    viewed: true,
  });
  const evaluation = evaluateRun(db, "rbac-run", root);
  expect(evaluation.results[0]?.verdict).toBe("PASS");
  expect(evaluation.review.pending.size).toBe(0);
  const rendered = render("rbac-run", evaluation);
  expect(rendered.summary.verdict).toBe("PASS");
  expect(rendered.jiraComment).toContain("Expected HTTP 403 (1 observed separately from errors)");
});

test("uncertain evidence renders INCONCLUSIVE while keeping stored verdict BLOCKED for compatibility", async () => {
  const { root, db } = setup();
  const c1 = {
    id: "C1",
    intent: "CHECK BEHAVIOR",
    criteria: ["Dropdown label matches requirement"],
    pages: ["/tickets/new"],
    prerequisites: ["SupportAgent"],
  };
  startRun(
    db,
    "inc-run",
    {
      kind: "start",
      command: "test",
      ticket: "PROJ-33",
      criteria: c1.criteria,
      pages: c1.pages,
      cases: [c1],
      selected: ["C1"],
    },
    root,
  );
  const append = (data: unknown) => record(db, "inc-run", data, { workspace: root });
  const b1 = append([
    {
      kind: "decision",
      case: "C1",
      attempt: 1,
      rule: "Current",
      note: "Observe dropdown label",
      expected: "Matches updated requirement",
      source: "User this run",
      authorized: true,
      verified: true,
    },
    { kind: "batch", case: "C1", attempt: 1, revision: "r-300", record: "rec1" },
  ]).batch;
  const p1 = prepareBatch(db, root, b1);
  p1.claim(["check"]);
  p1.observe(obs(shot(root, "inc-run", "ambig"), "/tickets/new"));
  append({
    kind: "assessment",
    case: "C1",
    attempt: 1,
    batch: b1,
    actual: "Conflicting label across sections",
    conclusion: "uncertain",
    decisive: false,
    viewed: true,
  });

  const evaluation = evaluateRun(db, "inc-run", root);
  expect(evaluation.results[0]?.verdict).toBe("BLOCKED");
  const rendered = render("inc-run", evaluation);
  expect(rendered.summary.verdict).toBe("BLOCKED");
  expect(rendered.summary.label).toContain("Ticket verdict INCONCLUSIVE (stored: BLOCKED)");
  expect(rendered.text).toContain("Ticket verdict INCONCLUSIVE (stored: BLOCKED)");
  expect(rendered.jiraComment).toContain("**Ticket verdict INCONCLUSIVE (stored: BLOCKED)");

  await report(["inc-run"], "", root);
  expect(existsSync(join(root, ".dokimos/runs/inc-run/jira-comment.md"))).toBe(false);
  const finishedJson = JSON.parse(await report(["inc-run", "--finish", "--summary-only"], "", root));
  expect(finishedJson.jira_comment_path).toBe(".dokimos/runs/inc-run/jira-comment.md");
  expect(existsSync(join(root, ".dokimos/runs/inc-run/jira-comment.md"))).toBe(true);
});
