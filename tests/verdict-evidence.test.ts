import { existsSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import * as v from "valibot";
import { expect, onTestFinished, test } from "vitest";
import { outcome } from "../src/core/models.ts";
import { confirm, seed, select, update } from "../src/core/plan/index.ts";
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

test("final plans preserve uncovered requirements and still need reasons for exclusions", () => {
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

  expect(update(withTicket, { final: true }).obligations).toContainEqual(
    expect.objectContaining({ id: "ticket:1", disposition: "uncovered" }),
  );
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
    persistence_target: "priority",
    persistence_value: "Critical",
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
  p3a.claim(["select"]);
  p3a.observe(obs(shot(root, "persist-run", "saved3"), "/tickets/1"), {
    field: { key: "a".repeat(64), phase: "changed" },
    journey: [{ op: "select", route: "/tickets/1", intent: "priority" }],
  });
  const b3b = append({ kind: "batch", case: "C1", attempt: 3, revision: "r-300", record: "rec1" }).batch;
  const p3b = prepareBatch(db, root, b3b);
  p3b.claim(["reload"]);
  p3b.observe(obs(shot(root, "persist-run", "reloaded3"), "/tickets/1"));
  const b3c = append({ kind: "batch", case: "C1", attempt: 3, revision: "r-300", record: "rec1" }).batch;
  const p3c = prepareBatch(db, root, b3c);
  p3c.claim(["check"]);
  p3c.observe(obs(shot(root, "persist-run", "verified3"), "/tickets/1"), {
    field: { key: "a".repeat(64), phase: "match" },
    journey: [{ op: "check", route: "/tickets/1", intent: "priority", value: "text=Critical" }],
  });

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
      expected: c1.criteria[0],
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
      expected: c1.criteria[0],
      source: "User this run",
      authorized: true,
      verified: true,
    },
    { kind: "batch", case: "C1", attempt: 2, revision: "r-300", record: "sla1" },
  ]).batch;
  const p2 = prepareBatch(db, root, b2);
  p2.claim(["goto"]);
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

test("plans propagate persistence and expected_http fields and reject wrong-field persistence checks", () => {
  const plan = seed("p1-prop", "PROJ-35", { pages: [] }, { build: "release", now: 100, ticket: "PROJ-35" });
  const updated = update(plan, {
    obligations: [
      { id: "o1", text: "Priority persists", page: "/tickets/:id", origin: "jira" },
      { id: "o2", text: "Admin denied", page: "/admin/sla", origin: "jira" },
    ],
    cases: [
      {
        id: "C1",
        obligation_ids: ["o1"],
        status: "PLANNED",
        intent: "CHECK BEHAVIOR",
        priority: "P0",
        pages: ["/tickets/:id"],
        source: "Jira AC1",
        steps: "Save and reload",
        expected: "Priority persists as Critical",
        persistence: true,
        persistence_target: "priority",
        persistence_value: "Critical",
      },
      {
        id: "C2",
        obligation_ids: ["o2"],
        status: "PLANNED",
        intent: "CHECK BEHAVIOR",
        priority: "P0",
        pages: ["/admin/sla"],
        source: "Jira AC2",
        steps: "Open admin page",
        expected: "Denied with 403",
        expected_http: 403,
        expected_http_path: "/api/admin/sla",
      },
    ],
    final: true,
  });
  const started = select(
    confirm(updated, [
      {
        id: "C1",
        expected: "Priority persists as Critical",
        source: "User this run",
      },
    ]),
  );
  expect(started.cases[0]).toMatchObject({
    id: "C1",
    persistence: true,
    persistence_target: "priority",
    persistence_value: "Critical",
  });
  expect(started.cases[1]).toMatchObject({
    id: "C2",
    expected_http: 403,
    expected_http_path: "/api/admin/sla",
  });

  const { root, db } = setup();
  startRun(db, "persist-target", { ...started, selected: ["C1"] }, root);
  const append = (data: unknown) => record(db, "persist-target", data, { workspace: root });
  const runPersistenceAttempt = (
    attempt: number,
    checkIntent: string,
    checkValue: string,
    op = "select",
    matches = true,
  ) => {
    const b1 = append([
      {
        kind: "decision",
        case: "C1",
        attempt,
        rule: "Current",
        note: "Save, reload, check field",
        expected: "Priority persists as Critical",
        source: "User this run",
        authorized: true,
        verified: true,
      },
      { kind: "batch", case: "C1", attempt, revision: "r-300", record: "rec1" },
    ]).batch;
    const p1 = prepareBatch(db, root, b1);
    p1.claim([op]);
    p1.observe(obs(shot(root, "persist-target", `s-${attempt}`), "/tickets/:id"), {
      field: attempt === 6 ? undefined : { key: "a".repeat(64), phase: "changed" },
      record_match: true,
      journey: [{ op, intent: "priority", route: "/tickets/:id" }],
    });
    const b2 = append({ kind: "batch", case: "C1", attempt, revision: "r-300", record: "rec1" }).batch;
    const p2 = prepareBatch(db, root, b2);
    p2.claim(["reload"]);
    p2.observe(obs(shot(root, "persist-target", `r-${attempt}`), "/tickets/:id"));
    const b3 = append({ kind: "batch", case: "C1", attempt, revision: "r-300", record: "rec1" }).batch;
    const p3 = prepareBatch(db, root, b3);
    p3.claim(["check"]);
    p3.observe(obs(shot(root, "persist-target", `c-${attempt}`), "/tickets/:id"), {
      field: {
        key: (checkIntent === "priority" ? "a" : "b").repeat(64),
        phase: checkValue === "text=Critical" ? "match" : "different",
      },
      record_match: matches,
      journey: [{ op: "check", route: "/tickets/:id", intent: checkIntent, value: checkValue }],
    });
    append({
      kind: "assessment",
      case: "C1",
      attempt,
      batch: b3,
      actual: "Checked field after reload",
      conclusion: "match",
      decisive: true,
      viewed: true,
    });
  };

  runPersistenceAttempt(1, "footer_banner", "text=Copyright");
  expect(evaluateRun(db, "persist-target", root).results[0]?.verdict).toBe("BLOCKED");
  runPersistenceAttempt(2, "priority_select", "text=Critical");
  expect(evaluateRun(db, "persist-target", root).results[0]?.verdict).toBe("BLOCKED");
  runPersistenceAttempt(3, "priority", "text=Critical extra");
  expect(evaluateRun(db, "persist-target", root).results[0]?.verdict).toBe("BLOCKED");
  runPersistenceAttempt(4, "priority", "text=Critical", "hover");
  expect(evaluateRun(db, "persist-target", root).results[0]?.verdict).toBe("BLOCKED");
  runPersistenceAttempt(5, "priority", "text=Critical", "select", false);
  expect(evaluateRun(db, "persist-target", root).results[0]?.verdict).toBe("BLOCKED");
  runPersistenceAttempt(6, "priority", "text=Critical");
  expect(evaluateRun(db, "persist-target", root).results[0]?.verdict).toBe("BLOCKED");
  runPersistenceAttempt(7, "priority", "text=Critical");
  expect(evaluateRun(db, "persist-target", root).results[0]?.verdict).toBe("PASS");
});

test("autoCarry fills active case, attempt, revision, record, and batch on follow-up records", () => {
  const { root, db } = setup();
  const c1 = {
    id: "C1",
    intent: "CHECK BEHAVIOR",
    criteria: ["Order total updates"],
    pages: ["/orders/1"],
    prerequisites: [],
  };
  startRun(
    db,
    "carry-run",
    {
      kind: "start",
      command: "test",
      ticket: "PROJ-40",
      criteria: c1.criteria,
      pages: c1.pages,
      cases: [c1],
      selected: ["C1"],
    },
    root,
  );
  const append = (data: unknown) => record(db, "carry-run", data, { workspace: root });
  const b1 = append([
    {
      kind: "decision",
      case: "C1",
      attempt: 1,
      rule: "Current",
      note: "Verify total",
      expected: "Order total updates",
      source: "User this run",
      authorized: true,
      verified: true,
    },
    { kind: "batch", record: "ord-40" },
  ]).batch;
  const p1 = prepareBatch(db, root, b1);
  p1.claim(["check"]);
  p1.observe(obs(shot(root, "carry-run", "s1"), "/orders/1"));

  const b2 = append({ kind: "batch" }).batch;
  const p2 = prepareBatch(db, root, b2);
  p2.claim(["check"]);
  p2.observe(obs(shot(root, "carry-run", "s2"), "/orders/1"));

  append({
    kind: "assessment",
    actual: "Total updated cleanly",
    conclusion: "match",
    decisive: true,
    viewed: true,
  });

  const graded = evaluateRun(db, "carry-run", root);
  expect(graded.results[0]?.verdict).toBe("PASS");
  expect(() =>
    append([
      {
        kind: "decision",
        case: "C1",
        attempt: 2,
        rule: "Current",
        note: "Recheck",
        expected: "Order total updates",
        source: "User this run",
        authorized: true,
        verified: true,
      },
      { kind: "batch" },
    ]),
  ).toThrow(/required fields/i);
});

const altPng = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4//8/AAX+Av4N70a4AAAAAElFTkSuQmCC",
  "base64",
);

test("transition evidence reports pixel changes without overriding the observed result", () => {
  const { root, db } = setup();
  const c1 = {
    id: "C1",
    intent: "CHECK BEHAVIOR",
    criteria: ["Cancel modal keeps form unchanged"],
    pages: ["/settings"],
    prerequisites: [],
    transition: true,
  };
  startRun(
    db,
    "retain-run",
    {
      kind: "start",
      command: "test",
      ticket: "PROJ-41",
      criteria: c1.criteria,
      pages: c1.pages,
      cases: [c1],
      selected: ["C1"],
    },
    root,
  );
  const append = (data: unknown) => record(db, "retain-run", data, { workspace: root });
  const writeShot = (name: string, data: Buffer) => {
    const rel = `.dokimos/runs/retain-run/${name}.png`;
    mkdirSync(join(root, ".dokimos/runs/retain-run"), { recursive: true, mode: 0o700 });
    writeFileSync(join(root, rel), data, { mode: 0o600 });
    return rel;
  };
  const runCase = (attempt: number, afterBuf: Buffer) => {
    const b1 = append([
      {
        kind: "decision",
        case: "C1",
        attempt,
        rule: "Current",
        note: "Cancel keeps state",
        expected: "Cancel modal keeps form unchanged",
        source: "User this run",
        authorized: true,
        verified: true,
      },
      { kind: "batch", case: "C1", attempt, revision: "r-300", record: "cfg-1" },
    ]).batch;
    const p1 = prepareBatch(db, root, b1);
    p1.claim(["check"]);
    p1.observe(obs(writeShot(`before-${attempt}`, png), "/settings"));
    const b2 = append({ kind: "batch", case: "C1", attempt, revision: "r-300", record: "cfg-1" }).batch;
    const p2 = prepareBatch(db, root, b2);
    p2.claim(["click"]);
    p2.observe(obs(writeShot(`after-${attempt}`, afterBuf), "/settings"));
    append({
      kind: "assessment",
      case: "C1",
      attempt,
      batch: b2,
      actual: "Form unchanged after cancel",
      conclusion: "match",
      decisive: true,
      viewed: true,
    });
  };

  runCase(1, altPng);
  const result = evaluateRun(db, "retain-run", root).results[0];
  expect(result?.attempts[0]?.proof.at(-1)?.changed_pixels).toBe(1);
  expect(result?.verdict).toBe("PASS");
  runCase(2, png);
  expect(evaluateRun(db, "retain-run", root).results[0]?.verdict).toBe("PASS");
});

test("reopened map suggestions do not block final plan save and inconclusive attempts keep INCONCLUSIVE label beside 0-attempt blocks", () => {
  const plan = seed(
    "p4-reopen",
    "PROJ-42",
    {
      pages: [
        {
          route: "/items",
          obligations: [
            {
              id: "map:reopen1",
              kind: "rule",
              text: "Optional helper check",
              digest: "d1",
              also: [],
              seeds: [],
            },
          ],
        },
      ],
    },
    { build: "release", now: 42, ticket: "PROJ-42" },
  );
  const withReq = update(plan, {
    obligations: [{ id: "ticket:req1", text: "Primary flow", page: "/items", origin: "jira" }],
  });
  const firstObligation = withReq.obligations[0];
  if (firstObligation) {
    firstObligation.disposition = "unknown";
    firstObligation.reason = "Source changed";
  }
  const finalized = update(withReq, {
    cases: [
      {
        id: "C1",
        obligation_ids: ["ticket:req1"],
        status: "PLANNED",
        intent: "CHECK BEHAVIOR",
        priority: "P0",
        pages: ["/items"],
        source: "Jira",
        steps: "Check",
        expected: "Works",
      },
    ],
    final: true,
  });
  expect(finalized.obligations.find((o) => o.id === "map:reopen1")?.disposition).toBe("uncovered");

  const { root, db } = setup();
  const c1 = {
    id: "C1",
    intent: "CHECK BEHAVIOR",
    criteria: ["Primary flow"],
    pages: ["/items"],
    prerequisites: [],
  };
  const c2 = {
    id: "C2",
    intent: "CHECK BEHAVIOR",
    criteria: ["Admin flow"],
    pages: ["/admin"],
    prerequisites: [],
  };
  startRun(
    db,
    "inc-run",
    {
      kind: "start",
      command: "test",
      ticket: "PROJ-42",
      criteria: ["Primary flow", "Admin flow"],
      pages: ["/items", "/admin"],
      cases: [c1, c2],
      selected: ["C1", "C2"],
    },
    root,
  );
  const b1 = record(
    db,
    "inc-run",
    [
      {
        kind: "decision",
        case: "C1",
        attempt: 1,
        rule: "Current",
        note: "Attempted check",
        expected: "Primary flow",
        source: "User this run",
        authorized: true,
        verified: true,
      },
      { kind: "batch", case: "C1", attempt: 1, revision: "r-300", record: "item-1" },
    ],
    { workspace: root },
  ).batch;
  const p1 = prepareBatch(db, root, b1);
  p1.claim(["check"]);
  p1.observe(obs(shot(root, "inc-run", "s1"), "/items"));
  record(
    db,
    "inc-run",
    {
      kind: "assessment",
      case: "C1",
      attempt: 1,
      batch: b1,
      actual: "Ambiguous UI state",
      conclusion: "uncertain",
      decisive: false,
      viewed: true,
    },
    { workspace: root },
  );
  const rendered = render("inc-run", evaluateRun(db, "inc-run", root));
  expect(rendered.summary.verdict).toBe("BLOCKED");
  expect(rendered.summary.label).toContain("INCONCLUSIVE");
  expect(rendered.text).toContain("INCONCLUSIVE");
});
