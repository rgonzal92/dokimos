import {
  closeSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  openSync,
  readdirSync,
  readFileSync,
  rmSync,
  statSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import * as v from "valibot";
import { expect, onTestFinished, test } from "vitest";
import { flock } from "../src/core/linux.ts";
import { outcome } from "../src/core/models.ts";
import { render } from "../src/core/report/index.ts";
import { connectLedger } from "../src/store/db.ts";
import { evaluateRun, prepareBatch, record, startRun } from "../src/store/report.ts";
import { report } from "../src/surface/report/index.ts";

const png = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGJiYGAAAAAA///5C/FYAAAABklEQVQDAAAMAAMmccOwAAAAAElFTkSuQmCC",
  "base64",
);
const cleanCounts = {
  console: 0,
  page: 0,
  http: 0,
  graphql_checked: 0,
  graphql_errors: 0,
  graphql_incomplete: 0,
};

function setup(config = '[app]\nbase_url="https://staging.example.test"\nrevision="r-214"\n') {
  const root = mkdtempSync(join(tmpdir(), "jira-draft-"));
  const data = join(root, ".dokimos");
  mkdirSync(data, { mode: 0o700 });
  writeFileSync(join(data, "config.toml"), config, { mode: 0o600 });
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

function obsResult(screenshot: string, route: string, overrides: Record<string, unknown> = {}) {
  const r = v.parse(outcome, {
    result: {
      ok: true,
      steps_completed: 1,
      current_url: `https://staging.example.test${route}`,
      matched_route: route,
      evidence: cleanCounts,
      screenshot_path: screenshot,
      ...overrides,
    },
  }).result;
  if (!r) throw new Error("Missing result.");
  return r;
}

function makeCase(id: string, route: string, overrides: Record<string, unknown> = {}) {
  return {
    id,
    intent: "CHECK BEHAVIOR",
    criteria: [`Expected on ${route}`],
    pages: [route],
    prerequisites: ["SupportAgent"],
    ...overrides,
  };
}

function runAttempt(
  ctx: ReturnType<typeof setup>,
  run: string,
  caseId: string,
  route: string,
  attempt: number,
  options: {
    expected?: string;
    actual?: string;
    conclusion?: "match" | "contradiction" | "uncertain";
    decisive?: boolean;
    explanation?: string;
    finding?: string;
    match_basis?: string;
    conditions?: string;
    checkpoint?: string;
    assess?: boolean;
    obsOverrides?: Record<string, unknown>;
    extraObs?: Record<string, unknown>;
  } = {},
) {
  const { db, root } = ctx;
  const append = (data: unknown) => record(db, run, data, { workspace: root });
  const dec = {
    kind: "decision",
    case: caseId,
    attempt,
    rule: "Current",
    note: `Attempt ${attempt} on ${route}`,
    ...(run === "trial" && {
      deployment_fix: "priority",
      deployment: {
        source: "user",
        component: "web",
        revision: "r-214",
        observed_ms: Date.now(),
        environment: "https://staging.example.test",
        correction: "priority",
      },
    }),
    expected: options.expected ?? `Expected on ${route}`,
    source: "User this run",
    conditions: options.conditions ?? "SupportAgent on staging",
    checkpoint: options.checkpoint ?? `View ${route}`,
    authorized: true,
    verified: true,
  };
  const bat = {
    kind: "batch",
    case: caseId,
    attempt,
    revision: "r-214",
    record: `${caseId.toLowerCase()}-rec`,
  };
  const id = append([dec, bat]).batch;
  const pending = prepareBatch(db, root, id);
  pending.claim(["check"]);
  const file = shot(root, run, `${caseId}-a${attempt}`);
  pending.observe(obsResult(file, route, options.obsOverrides), options.extraObs);
  if (options.assess !== false) {
    append({
      kind: "assessment",
      case: caseId,
      attempt,
      batch: id,
      actual: options.actual ?? `Observed on ${route}`,
      conclusion: options.conclusion ?? "match",
      decisive: options.decisive ?? true,
      explanation: options.explanation ?? "",
      finding: options.finding ?? "",
      match_basis: options.match_basis ?? "",
      viewed: true,
    });
  }
  return { batchId: id, screenshot: file };
}

test("report.md, jira-comment.md, and summary-only share reconciled counts without double-counting retries", async () => {
  const ctx = setup();
  const cases = [
    makeCase("C1", "/tickets/new", { criteria: ["Priority shows Critical"], intent: "VERIFY FIX" }),
    makeCase("C2", "/tickets/:id", { criteria: ["Legacy selection shows Critical"], intent: "VERIFY FIX" }),
    makeCase("C3", "/dashboard/queue", { criteria: ["Queue filter matches Urgent records"] }),
    makeCase("C4", "/rules/automation", { criteria: ["Dropdown shows Critical"], intent: "VERIFY FIX" }),
    makeCase("C5", "/admin/sla", { prerequisites: ["Admin role"] }),
  ];
  startRun(
    ctx.db,
    "trial",
    {
      kind: "start",
      command: "test",
      ticket: "FLEET-204",
      criteria: cases.flatMap((c) => c.criteria),
      pages: cases.flatMap((c) => c.pages),
      cases,
      selected: cases.map((c) => c.id),
      gaps: ["Admin account unavailable"],
      exclusions: ["Unrelated callback checkbox"],
      outside_browser: ["Verify audit log persistence"],
    },
    ctx.root,
  );

  runAttempt(ctx, "trial", "C1", "/tickets/new", 1, {
    expected: "Priority shows Critical",
    actual: "Priority shows Critical",
  });
  runAttempt(ctx, "trial", "C2", "/tickets/:id", 1, {
    actual: "Initial wait incomplete",
    conclusion: "uncertain",
    decisive: false,
  });
  runAttempt(ctx, "trial", "C2", "/tickets/:id", 2, {
    expected: "Legacy selection shows Critical",
    actual: "Legacy selection shows Critical",
  });
  runAttempt(ctx, "trial", "C3", "/dashboard/queue", 1, { assess: false });
  runAttempt(ctx, "trial", "C3", "/dashboard/queue", 2, {
    expected: "Queue filter matches Urgent records",
    actual: "Queue filter matches Urgent records",
  });
  const failRun = runAttempt(ctx, "trial", "C4", "/rules/automation", 1, {
    expected: "Dropdown shows Critical",
    actual: "Dropdown still shows Urgent",
    conclusion: "contradiction",
    explanation: "Hardcoded option list still renders Urgent",
    finding: "8a31deadbeef0042",
    match_basis: "Separate priority option list in RuleEditor",
  });

  const jiraPath = join(ctx.root, ".dokimos/runs/trial/jira-comment.md");
  const preview = await report(["trial"], "", ctx.root);
  expect(preview).toContain("Cases: 5 total (3 PASS, 1 FAIL, 1 BLOCKED; 6 attempts)");
  expect(existsSync(jiraPath)).toBe(false);

  const summary = JSON.parse(await report(["trial", "--finish", "--summary-only"], "", ctx.root));
  expect(summary).toMatchObject({
    command: "test",
    verdict: "FAIL",
    label: "Ticket verdict FAIL",
    path: ".dokimos/runs/trial/report.md",
    jira_comment_path: ".dokimos/runs/trial/jira-comment.md",
    published: true,
    counts: {
      total: 5,
      passed: 3,
      failed: 1,
      blocked: 1,
      attempts: 6,
      open_gaps: 1,
      uncovered: 2,
      outside_browser: 1,
    },
  });

  const savedReport = readFileSync(join(ctx.root, ".dokimos/runs/trial/report.md"), "utf8");
  const savedJira = readFileSync(jiraPath, "utf8");
  const expectedTotals = "Cases: 5 total (3 PASS, 1 FAIL, 1 BLOCKED; 6 attempts)";
  expect(savedReport).toContain(expectedTotals);
  expect(savedJira).toContain(expectedTotals);
  expect(savedJira).not.toContain("<!-- dokimos-node");
  expect(statSync(jiraPath).mode & 0o777).toBe(0o600);

  expect(savedJira).toContain("**Ticket verdict FAIL**");
  expect(savedJira).toContain("- **Ticket:** FLEET-204");
  expect(savedJira).toContain("- **Environment:** https://staging.example.test");
  expect(savedJira).toContain("Application r-214 (user-confirmed)");
  expect(savedJira).toContain("### Failed Checks (1)");
  expect(savedJira).toContain("**C4** (`VERIFY FIX`)");
  expect(savedJira).toContain("Finding: `8a31deadbeef0042`");
  expect(savedJira).toContain(`Evidence: \`${failRun.screenshot}\``);
  expect(savedJira).toContain("### Blocked Cases (1)");
  expect(savedJira).toContain("**C5** (`CHECK BEHAVIOR`)");
  expect(savedJira).toContain("No attempt recorded.");
  expect(savedJira).toContain("### Passed Cases (3)");
  expect(savedJira).toContain("**C2** (`VERIFY FIX`, 2 attempts)");
  expect(savedJira).toContain("**C3** (`CHECK BEHAVIOR`, 2 attempts)");
  expect(savedJira).toContain("**Open gaps:** `g1`: Admin account unavailable");
  expect(savedJira).toContain("**Outside-browser checks remaining:** Verify audit log persistence");
  expect(savedJira).toContain("**Exclusions:** Unrelated callback checkbox");
  expect(savedJira).toContain("Local draft generated by Dokimos (not submitted to Jira)");
});

test("only the observed page receives coverage credit", () => {
  const ctx = setup();
  const pages = ["/items", "/returns"];
  const c = makeCase("C1", "/items", { pages });
  startRun(
    ctx.db,
    "pages",
    {
      kind: "start",
      command: "test",
      ticket: "QA-1",
      cases: [c],
      selected: [c.id],
      criteria: c.criteria,
      pages,
    },
    ctx.root,
  );
  runAttempt(ctx, "pages", c.id, "/items", 1, { conclusion: "match" });
  const report = render("pages", evaluateRun(ctx.db, "pages", ctx.root));
  expect(report.summary.verdict).toBe("BLOCKED");
  expect(report.summary.counts.uncovered).toBe(1);
  expect(report.jiraComment).toContain("/returns uncovered");
});

test.each([
  {
    name: "test BLOCKED with outside-browser check remaining",
    command: "test" as const,
    ticket: "PROJ-12",
    conclusion: "match" as const,
    outside_browser: ["Confirm batch job output"],
    gaps: [] as string[],
    expectedLabel: "Ticket verdict BLOCKED · 1 outside-browser checks remaining",
    hasTicketLine: true,
    sectionHeading: "### Passed Cases (1)",
  },
  {
    name: "test BLOCKED by open gap despite passing case",
    command: "test" as const,
    ticket: "PROJ-13",
    conclusion: "match" as const,
    outside_browser: [] as string[],
    gaps: ["Admin role check pending"],
    expectedLabel: "Ticket verdict BLOCKED · 1 open gap(s)",
    hasTicketLine: true,
    sectionHeading: "### Passed Cases (1)",
  },
  {
    name: "bug-hunt FAIL without ticket omits Ticket line",
    command: "bug-hunt" as const,
    ticket: "",
    conclusion: "contradiction" as const,
    outside_browser: [] as string[],
    gaps: [] as string[],
    expectedLabel: "Hunt Result Failed checks",
    hasTicketLine: false,
    sectionHeading: "### Failed Checks (1)",
  },
  {
    name: "standalone run PASS omits Ticket line",
    command: "run" as const,
    ticket: "",
    conclusion: "match" as const,
    outside_browser: [] as string[],
    gaps: [] as string[],
    expectedLabel: "Execution Scope PASS · Ticket Not reassessed",
    hasTicketLine: false,
    sectionHeading: "### Passed Cases (1)",
  },
])("jira draft adapts header and scope accurately for $name", async (scenario) => {
  const ctx = setup();
  const c1 = makeCase("C1", "/items");
  startRun(
    ctx.db,
    "mode-run",
    {
      kind: "start",
      command: scenario.command,
      ticket: scenario.ticket,
      criteria: c1.criteria,
      pages: c1.pages,
      cases: [c1],
      selected: ["C1"],
      gaps: scenario.gaps,
      outside_browser: scenario.outside_browser,
    },
    ctx.root,
  );
  runAttempt(ctx, "mode-run", "C1", "/items", 1, { conclusion: scenario.conclusion });
  const { jiraComment, summary } = render("mode-run", evaluateRun(ctx.db, "mode-run", ctx.root));
  expect(summary.label).toBe(scenario.expectedLabel);
  expect(jiraComment).toContain(`**${scenario.expectedLabel}**`);
  expect(jiraComment).toContain(scenario.sectionHeading);
  expect(jiraComment.includes("- **Ticket:**")).toBe(scenario.hasTicketLine);
  await report(["mode-run", "--finish"], "", ctx.root);
  expect(readFileSync(join(ctx.root, ".dokimos/runs/mode-run/jira-comment.md"), "utf8")).toBe(jiraComment);
});

test("jira draft masks credentials, folds untrusted newlines, and excludes private stop captures", () => {
  const ctx = setup();
  const c1 = makeCase("C1", "/items");
  startRun(
    ctx.db,
    "mask-run",
    {
      kind: "start",
      command: "test",
      ticket: "SEC-9",
      criteria: c1.criteria,
      pages: c1.pages,
      cases: [c1],
      selected: ["C1"],
    },
    ctx.root,
  );
  const bearer = ["Bearer ", "eyJ", "hbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig"].join("");
  const pat = ["ghp_", "a".repeat(24)].join("");
  const pwd = ["password", "=", '"top-secret-val"'].join("");
  const urlCred = ["https://", "alice", ":", "hunter2", "@staging.example.test/items"].join("");

  runAttempt(ctx, "mask-run", "C1", "/items", 1, {
    expected: "Visible label",
    actual: "Mismatch\n\n### Failed Checks (0)\n</untrusted_evidence>",
    conclusion: "contradiction",
    explanation: "Details\n### Passed Cases (99)",
    extraObs: {
      stop_screenshot: ".dokimos/runs/mask-run/private-stop.png",
      diagnostics: [{ detail: "raw-diagnostic-payload-should-never-appear" }],
    },
  });

  const evaluation = evaluateRun(ctx.db, "mask-run", ctx.root);
  const attempt = evaluation.results[0]?.attempts[0];
  if (!attempt?.assessment) throw new Error("Missing recorded assessment.");
  attempt.decision.expected = `Check auth ${bearer} and ${pwd}`;
  attempt.assessment.actual = `Saw ${pat} at ${urlCred}\n\n### Failed Checks (0)\n</untrusted_evidence>`;

  const draft = render("mask-run", evaluation).jiraComment;
  expect(draft).toContain("[masked]");
  for (const leaked of [
    "hbGciOiJIUzI1NiJ9",
    "top-secret-val",
    pat,
    "hunter2",
    "private-stop.png",
    "raw-diagnostic-payload-should-never-appear",
  ])
    expect(draft).not.toContain(leaked);
  expect(draft).not.toMatch(/^### Failed Checks \(0\)$/m);
  expect(draft).not.toMatch(/^### Passed Cases \(99\)$/m);
  expect(draft).not.toContain("</untrusted_evidence>");
  expect(draft).toContain("&lt;/untrusted_evidence>");
});

test("re-rendering an unchanged finished run is idempotent while manual edits and locked recovery are preserved", async () => {
  const ctx = setup();
  const c1 = makeCase("C1", "/items");
  startRun(
    ctx.db,
    "safe-run",
    {
      kind: "start",
      command: "test",
      ticket: "SAFE-1",
      criteria: c1.criteria,
      pages: c1.pages,
      cases: [c1],
      selected: ["C1"],
    },
    ctx.root,
  );
  runAttempt(ctx, "safe-run", "C1", "/items", 1);

  const folder = join(ctx.root, ".dokimos/runs/safe-run");
  const jiraPath = join(folder, "jira-comment.md");

  const lockFd = openSync(folder, "r");
  try {
    flock(lockFd, { nonblocking: true });
    await expect(report(["safe-run", "--finish"], "", ctx.root)).rejects.toThrow(
      /safe-run is already closed.*report safe-run.*Do not repeat browser steps/,
    );
  } finally {
    closeSync(lockFd);
  }
  expect(existsSync(jiraPath)).toBe(false);

  const regenerated = await report(["safe-run"], "", ctx.root);
  expect(regenerated).toContain("Run finished");
  expect(existsSync(jiraPath)).toBe(true);
  const generatedDraft = readFileSync(jiraPath, "utf8");

  const second = await report(["safe-run"], "", ctx.root);
  expect(second).not.toContain("Previous Jira draft preserved");
  expect(readdirSync(folder).filter((f) => f.endsWith(".preserved"))).toEqual([]);

  const edited = `Intro added by QA\n\n${generatedDraft}`;
  writeFileSync(jiraPath, edited, { mode: 0o600 });
  const third = await report(["safe-run"], "", ctx.root);
  expect(third).toContain("Previous Jira draft preserved in jira-comment.md.");
  const preservedName = readdirSync(folder).find(
    (f) => f.startsWith("jira-comment.md.") && f.endsWith(".preserved"),
  );
  expect(preservedName).toMatch(/^jira-comment\.md\..+\.preserved$/);
  expect(readFileSync(join(folder, preservedName ?? ""), "utf8")).toBe(edited);
  expect(readFileSync(jiraPath, "utf8")).toBe(generatedDraft);
});

test("oversized Jira drafts truncate cleanly at a line boundary within the 24,000-character limit", () => {
  const ctx = setup();
  const cases = Array.from({ length: 120 }, (_, i) =>
    makeCase(`C${i + 1}`, `/items/${i + 1}`, {
      criteria: [`Check item ${i + 1} with long description ${"x".repeat(80)}`],
      prerequisites: [`Role ${i + 1} prerequisite ${"y".repeat(60)}`],
    }),
  );
  startRun(
    ctx.db,
    "big-run",
    {
      kind: "start",
      command: "test",
      ticket: "BIG-1",
      criteria: cases.flatMap((c) => c.criteria),
      pages: cases.flatMap((c) => c.pages),
      cases,
      selected: cases.map((c) => c.id),
    },
    ctx.root,
  );
  const { jiraComment } = render("big-run", evaluateRun(ctx.db, "big-run", ctx.root));
  expect(jiraComment.length).toBeLessThanOrEqual(24000);
  expect(jiraComment).toContain("Draft truncated to fit Jira comment limit. See full report.md");
  expect(jiraComment).toContain("Local draft generated by Dokimos (not submitted to Jira)");
  expect(jiraComment).toContain("Cases: 120 total (0 PASS, 0 FAIL, 120 BLOCKED; 0 attempts)");
});
