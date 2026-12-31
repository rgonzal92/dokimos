import { spawnSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { beforeEach, expect, test } from "vitest";
import { Approvals } from "../src/browser/approval.ts";
import { loadConfig } from "../src/core/config.ts";
import { canonicalPageRoute, matchesCasePage } from "../src/core/endpoints.ts";
import { confirm, seed, select, update } from "../src/core/plan/index.ts";
import { connectLedger } from "../src/store/db.ts";
import { saveFact } from "../src/store/facts.ts";
import { readPlan } from "../src/store/plans.ts";
import { discoveryCommand } from "./discovery-command.ts";

let cwd: string;
beforeEach(() => {
  cwd = mkdtempSync(join(tmpdir(), "request-test-"));
  expect(
    spawnSync("git", ["clone", "-q", "--no-checkout", "--shared", process.cwd(), "."], { cwd }).status,
  ).toBe(0);
  mkdirSync(join(cwd, ".dokimos"), { mode: 0o700 });
  const cfg = [
    "[app]",
    'base_url = "https://staging.example.test"',
    'allowed_hosts = ["module.example.test"]',
    "[jira]",
    'project_key = "DEMO"',
    "[[repos]]",
    'id = "ui"',
    'role = "frontend"',
    'root = "."',
    "[[map.frame_routes]]",
    'origin = "https://module.example.test"',
    'paths = ["/module/orders", "/module/unmapped"]',
    "[map.frame_routes.routes]",
    '"/area/orders" = "/module/orders"',
  ].join("\n");
  writeFileSync(join(cwd, ".dokimos/config.toml"), cfg, { mode: 0o600 });
  writeFileSync(
    join(cwd, "Orders.tsx"),
    [
      "export function OrdersList(){ return <input maxLength={10} />; }",
      'export const routes = [{ path: "/module/orders", component: OrdersList }, { path: "/orders", component: OrdersList }];',
    ].join("\n"),
  );
  const synced = discoveryCommand(cwd, ["map", "sync"], {});
  expect(synced.status, synced.stderr).toBe(0);
  return () => rmSync(cwd, { recursive: true, force: true });
});

const run = (args: string[]) => discoveryCommand(cwd, args, {});

test("request discovery labels cached facts without adding obligations", () => {
  const args = ["context", "--no-sync", "--request", "Check order sorting", "--seed"];
  const baseline = run([...args, "baseline-plan", "--page", "/orders"]);
  expect(baseline.status, baseline.stderr).toBe(0);
  const db = connectLedger(join(cwd, ".dokimos/ledger.db"));
  try {
    saveFact(db, {
      route_scope: "/orders",
      role: "",
      build: "",
      environment: "https://staging.example.test",
      source_ref: "ui:Orders.tsx:1",
      file_hash: "a".repeat(64),
      summary: "Orders once displayed a draft count",
      verified_ms: 1000,
    });
    const result = run([...args, "facts-plan", "--page", "/orders"]);
    expect(result.status, result.stderr).toBe(0);
    expect(result.stdout).toContain("[cached observation] Orders once displayed a draft count");
    const obligations = (id: string) => readPlan(db, id).obligations.map(({ text }) => text);
    expect(obligations("facts-plan")).toEqual(obligations("baseline-plan"));
  } finally {
    db.close();
  }
});

test("an explicit request can start from a live route without an indexed source", () => {
  rmSync(join(cwd, ".dokimos/map.db"));
  writeFileSync(join(cwd, ".dokimos/config.toml"), '[app]\nbase_url="https://staging.example.test"\n', {
    mode: 0o600,
  });
  const request = run([
    "context",
    "--request",
    "Check the stock count",
    "--page",
    "/stock/ord_124",
    "--seed",
    "stockroom",
  ]);
  expect(request.status, request.stderr).toBe(0);
  expect(request.stdout).not.toContain("No saved map");
  const db = connectLedger(join(cwd, ".dokimos/ledger.db"));
  try {
    expect(readPlan(db, "stockroom").obligations).toEqual([
      expect.objectContaining({ origin: "user", page: "/stock/ord_124", text: "Check the stock count" }),
    ]);
  } finally {
    db.close();
  }
});

test("a pasted ticket starts a case without a source map or discovery gaps", () => {
  rmSync(join(cwd, ".dokimos/map.db"));
  writeFileSync(
    join(cwd, ".dokimos/config.toml"),
    '[app]\nbase_url="https://staging.example.test"\n[jira]\nproject_key="DEMO"\n',
  );
  const page = "/stock/north/items/ord_124";
  writeFileSync(join(cwd, "ticket.txt"), `Check quantity on ${page}`);
  const seeded = run(["context", "DEMO-7", "--paste", "@ticket.txt", "--seed", "item"]);
  expect(seeded.status, seeded.stderr).toBe(0);
  expect(seeded.stdout).not.toContain("Gap:");
  const cases = [
    { id: "stock", pages: [page], steps: "Open the item", expected: "Quantity 12", source: "DEMO-7" },
  ];
  const saved = run(["plans", "save", "item", "--record", JSON.stringify(cases)]);
  expect(saved.status, saved.stderr).toBe(0);
  const started = run(["plans", "start", "item", "--command", "test", "--run", "count"]);
  expect(started.status, started.stderr).toBe(0);
  expect(started.stdout).toContain("stock");
});

test.each([
  [undefined, ["CHECK BEHAVIOR", "user request, no ticket"]],
  ["auto", ["CHECK BEHAVIOR", "user request, no ticket"]],
  ["CHECK BEHAVIOR", ["CHECK BEHAVIOR", "User command"]],
  ["REPRODUCE", ["REPRODUCE", "User command"]],
  ["VERIFY FIX", ["VERIFY FIX", "User command"]],
] as const)(
  "context --request with --goal=%s seeds a first-class user claim and runs --command test with zero Jira calls",
  (goal, expectedGoal) => {
    const req = "Check that the Orders list loads for Agency A";
    const seedArgs = [
      "context",
      "--no-sync",
      "--request",
      req,
      "--seed",
      "req-plan",
      "--page",
      "/orders",
      ...(goal ? ["--goal", goal] : []),
    ];
    const seeded = run(seedArgs);
    expect(seeded.status, seeded.stderr).toBe(0);
    expect(seeded.stdout).toContain("Seeded req-plan");
    expect(seeded.stdout).toContain("REQ1");

    const db = connectLedger(join(cwd, ".dokimos/ledger.db"));
    try {
      const saved = readPlan(db, "req-plan");
      expect(saved.ticket).toBe("");
      expect(saved.request).toBe(req);
      expect(saved.default_goal).toEqual(expectedGoal);
      expect(saved.obligations[0]).toMatchObject({
        id: "REQ1",
        origin: "user",
        text: req,
        page: "/orders",
        source: expect.stringMatching(/^User request \(\d{4}-\d{2}-\d{2}\)$/),
      });
    } finally {
      db.close();
    }

    const planSave = run([
      "plans",
      "save",
      "req-plan",
      "--record",
      JSON.stringify({
        cases: [
          {
            id: "C1",
            status: "PLANNED",
            intent: expectedGoal[0],
            priority: "P1",
            pages: ["/orders"],
            source: "User request",
            steps: "Open /orders and verify rows",
            expected: req,
          },
        ],
        final: true,
      }),
    ]);
    expect(planSave.status, planSave.stderr).toBe(0);

    const started = run(["plans", "start", "req-plan", "--run", "req-run", "--command", "test"]);
    expect(started.status, started.stderr).toBe(0);
    expect(started.stdout).toContain("C1");

    const finished = run(["report", "req-run", "--finish", "--summary-only"]);
    expect(finished.status, finished.stderr).toBe(0);
    const summary = JSON.parse(finished.stdout);
    expect(summary.jira_comment_path).toBeUndefined();
    expect(existsSync(join(cwd, ".dokimos/runs/req-run/jira-comment.md"))).toBe(false);
    const reportMd = readFileSync(join(cwd, ".dokimos/runs/req-run/report.md"), "utf8");
    expect(reportMd).toContain("Request (no ticket)");
    expect(reportMd).toContain(req);
    const calls = existsSync(join(cwd, "calls")) ? readFileSync(join(cwd, "calls"), "utf8") : "";
    expect(calls).not.toContain("acli");
  },
);

test("mixing --request with a ticket key is rejected without seeding", () => {
  const mixed = run(["context", "--no-sync", "DEMO-7", "--request", "Check orders", "--seed", "bad-mix"]);
  expect(mixed.status).toBe(1);
  expect(mixed.stderr).toContain("Use either a ticket/target or --request, not both.");
  expect(existsSync(join(cwd, ".dokimos/plans/bad-mix.md"))).toBe(false);
});

test("--request with no --page returns candidate Pages from the saved map and never seeds", () => {
  const prompt = run([
    "context",
    "--no-sync",
    "--request",
    "Check that the OrdersList loads",
    "--seed",
    "never-seeded",
  ]);
  expect(prompt.status, prompt.stderr).toBe(0);
  expect(prompt.stdout).toContain("No plan seeded.");
  expect(prompt.stdout).toContain("/area/orders");
  expect(prompt.stdout).toContain("--page <route>");
  expect(existsSync(join(cwd, ".dokimos/plans/never-seeded.md"))).toBe(false);
});

test("shell/module frame_routes normalize case pages, warn on unmapped modules, and allow child-route reads", () => {
  const cfg = loadConfig(join(cwd, ".dokimos/config.toml"));
  const routes = cfg.map.frame_routes;
  const other = {
    origin: "https://other.test",
    paths: ["/module/orders"],
    routes: { "/other": "/module/orders" },
  };
  const both = [...routes, other];
  expect(canonicalPageRoute("/module/orders", both).mapped).toBe(false);
  expect(canonicalPageRoute("/module/orders", both, other.origin).route).toBe("/other");
  expect(canonicalPageRoute("/module/orders", routes)).toEqual({
    route: "/area/orders",
    mapped: true,
    unmappedModule: false,
  });
  expect(canonicalPageRoute("/module/unmapped", routes)).toEqual({
    route: "/module/unmapped",
    mapped: false,
    unmappedModule: true,
  });
  expect(matchesCasePage("/module/orders", "/area/orders", false, routes)).toBe(true);
  expect(matchesCasePage("/orders", "/orders/:id/history", true, routes)).toBe(true);
  expect(matchesCasePage("/orders", "/orders/:id/history", false, routes)).toBe(false);
  expect(matchesCasePage("/orders", "/other/1", true, routes)).toBe(false);

  const seeded = run([
    "context",
    "--no-sync",
    "--request",
    "Check module orders",
    "--seed",
    "mod-plan",
    "--page",
    "/module/orders",
  ]);
  expect(seeded.status, seeded.stderr).toBe(0);
  const warnings: string[] = [];
  const basePlan = seed(
    "mod",
    "",
    {},
    { build: "dev", now: 1000, request: "Check module", requestPages: ["/area/orders"] },
  );
  const saved = update(
    basePlan,
    {
      cases: [
        {
          id: "C1",
          obligation_ids: ["REQ1"],
          status: "PLANNED",
          intent: "CHECK BEHAVIOR",
          priority: "P1",
          pages: ["/module/orders", "/module/unmapped"],
          source: "User request",
          steps: "Open orders",
          expected: "Check module",
        },
      ],
      final: true,
    },
    () => false,
    undefined,
    { frameRoutes: routes, warnings },
  );
  expect(saved.cases[0]?.pages).toEqual(["/area/orders", "/module/unmapped"]);
  expect(warnings).toEqual([
    "Warning: Page /module/unmapped is a module route in map.frame_routes with no shell route mapping.",
  ]);
});

test("Page-only edit on a final plan takes one confirm, keeps Obligation IDs, shows diff, and starts a fresh run", () => {
  const seeded = run([
    "context",
    "--no-sync",
    "--request",
    "Check Orders loads",
    "--seed",
    "page-fix",
    "--page",
    "/orders",
  ]);
  expect(seeded.status, seeded.stderr).toBe(0);
  const finalized = run([
    "plans",
    "save",
    "page-fix",
    "--record",
    JSON.stringify({
      cases: [
        {
          id: "C1",
          obligation_ids: ["REQ1"],
          status: "PLANNED",
          intent: "CHECK BEHAVIOR",
          priority: "P1",
          pages: ["/orders"],
          source: "User request",
          steps: "Open orders",
          expected: "Check Orders loads",
        },
      ],
      final: true,
    }),
  ]);
  expect(finalized.status, finalized.stderr).toBe(0);

  const confirmed = run([
    "plans",
    "confirm",
    "page-fix",
    "--record",
    JSON.stringify([{ id: "C1", pages: ["/area/orders"], source: "User corrected shell page" }]),
  ]);
  expect(confirmed.status, confirmed.stderr).toBe(0);
  expect(confirmed.stdout).toContain("Pages updated:");
  expect(confirmed.stdout).toContain("C1: /orders -> /area/orders");

  const db = connectLedger(join(cwd, ".dokimos/ledger.db"));
  try {
    const edited = readPlan(db, "page-fix");
    expect(edited.obligations.filter((o) => o.origin === "user").map((o) => o.id)).toEqual(["REQ1"]);
    expect(edited.obligations[0]).toMatchObject({ id: "REQ1", page: "/area/orders", disposition: "covered" });
    expect(edited.cases[0]).toMatchObject({ id: "C1", status: "PLANNED", pages: ["/area/orders"] });
    expect(select(edited, { command: "test" }).pages).toEqual(["/area/orders"]);
  } finally {
    db.close();
  }
  const freshStart = run(["plans", "start", "page-fix", "--run", "fresh-run", "--command", "test"]);
  expect(freshStart.status, freshStart.stderr).toBe(0);
  expect(freshStart.stdout).toContain("/area/orders");
});

test("a Live Effect from a --request plan is still held for approval", () => {
  const plan = seed(
    "req-live",
    "",
    {},
    { build: "dev", now: 1000, request: "Delete Order 100 on /orders", requestPages: ["/orders"] },
  );
  const ready = update(plan, {
    cases: [
      {
        id: "C1",
        obligation_ids: ["REQ1"],
        status: "PLANNED",
        intent: "CHECK BEHAVIOR",
        priority: "P0",
        pages: ["/orders"],
        source: "User request",
        steps: "Click Delete",
        expected: "Order deleted",
        protected: true,
      },
    ],
    final: true,
  });
  expect(select(ready, { command: "test" }).cases[0]?.protected).toBe(true);
  const approvals = new Approvals(
    cwd,
    () => loadConfig(join(cwd, ".dokimos/config.toml")),
    () => [],
  );
  expect(() =>
    approvals.authorize({
      batch: "b.0123456789ab.run1",
      case: "C1",
      build: "dev",
      revision: "rev1",
      record: "order-100",
      snapshot_id: "s1",
      row: "s1:e2",
      live: {
        route: "/orders",
        account: ["#who", "Agent"],
        role: ["#role", "Dispatcher"],
        ready: ["h1", "Orders"],
        identity: ["#id", "Order 100"],
        state: ["#st", "Open"],
        prepare: {
          designation: "user",
          record: "order-100",
          effects: ["delete"],
          button: "Delete",
          after: "Deleted",
          cleanup: "none",
        },
      },
    }),
  ).toThrow(/approval/i);
  const pageDiffs: { id: string; before: string[]; after: string[] }[] = [];
  const edited = confirm(
    ready,
    [{ id: "C1", pages: ["/area/orders"], source: "User corrected page" }],
    undefined,
    () => false,
    { pageDiffs },
  );
  expect(edited.cases[0]?.protected).toBe(true);
  expect(pageDiffs).toEqual([{ id: "C1", before: ["/orders"], after: ["/area/orders"] }]);
});
