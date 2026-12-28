import { existsSync, mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import * as v from "valibot";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { outcome } from "../src/core/models.ts";
import { connectLedger, connectMap } from "../src/store/db.ts";
import { finishRun, prepareBatch, record, startRun } from "../src/store/report.ts";
import { readUsage, recordUsage } from "../src/store/usage.ts";
import { audit, debrief } from "../src/surface/audit.ts";

let root: string, folder: string;
beforeEach(() => {
  root = mkdtempSync(join(tmpdir(), "dokimos-telemetry-"));
  vi.stubEnv("HOME", join(root, "home"));
  folder = join(root, ".dokimos");
});
afterEach(() => {
  vi.unstubAllEnvs();
  rmSync(root, { recursive: true, force: true });
});

test("audit does not create a workspace and reports unsafe links without following them", async () => {
  await expect(audit([], root)).rejects.toThrow(/status=missing/);
  expect(JSON.parse(await audit(["--detail"], root))).toMatchObject({
    latest_run: { status: "none" },
    database: { status: "missing" },
    workspace: { status: "missing" },
    usage: "unrecorded",
  });
  expect(existsSync(folder)).toBe(false);
  mkdirSync(folder, { mode: 0o700 });
  symlinkSync(join(root, "hidden"), join(folder, "map.db"));
  expect(JSON.parse(await audit(["--detail", "--run", "r1"], root))).toMatchObject({
    database: { status: "unsafe" },
    latest_run: { status: "missing" },
  });
  await expect(audit(["--run", "r1"], root)).rejects.toThrow(/--detail/);
  await expect(audit(["--detail", "--run", "../hidden"], root)).rejects.toThrow(/^Invalid run/);
});

test("audit reports only stable counts even with sensitive names and labels", async () => {
  mkdirSync(folder, { mode: 0o700 });
  const map = join(folder, "map.db");
  const db = connectMap(map);
  db.prepare("INSERT INTO meta VALUES(?,?)").run(
    "source:aliases",
    JSON.stringify([
      ["private", "private", "private"],
      ["secret", "secret", "target excluded"],
    ]),
  );
  db.close();
  writeFileSync(
    join(folder, "config.toml"),
    '[app]\nbase_url="https://private.invalid"\n[[repos]]\nid="private"\nrole="frontend"\nroot="."\n',
    { mode: 0o600 },
  );
  const ledger = connectLedger(join(folder, "ledger.db"));
  ledger.prepare("INSERT INTO runs VALUES (?,?,NULL)").run("private-123", 1);
  ledger
    .prepare("INSERT INTO run_events VALUES (?,?,?)")
    .run("private-123", 1, JSON.stringify({ kind: "start", subject: "private" }));
  ledger.close();
  recordUsage(map, "cli", "trace", "ok", 10, 10);
  expect(await audit([], root)).toMatch(/status=readable files=0 pages=0 controls=0 hits=0 repairs=0$/);
  const output = await audit(["--detail"], root);
  expect(output).not.toMatch(/private|secret|\n/);
  expect(JSON.parse(output)).toMatchObject({
    database: {
      status: "readable",
      counts: { declared_pages: 0 },
      warnings: { alias: { other: 1, "target excluded": 1 } },
    },
    workspace: { status: "readable", repo_roles: { frontend: 1 } },
    latest_run: { status: "invalid" },
    usage: { run: { "cli/trace/ok": { count: 1 } } },
  });
});

test("debrief recognizes public source, release identifiers and known field citations", () => {
  const release = `Dokimos 0.1.8 build=${"a".repeat(64)}`;
  expect(
    debrief(
      [
        release,
        "Review jira.allow and knowledge.allow.",
        "See src/store/db.ts:12-13, skills/run/SKILL.md:4.",
        "Provide separate fault.independent_evidence or use category unknown.",
        "Invalid decision.case. Supply a string.",
        "Copy start.cases[0].criteria and plan.cases[].id.",
        '12: export const ACTIVE_RUN_PREFIX = ".active-";',
      ].join("\n"),
    ),
  ).toMatch(/manual review/);
});

test.each([
  ["review.item@host", "address"],
  ["batch.build", "address"],
  ["Use review.item, password=hunter2", "secret"],
  ["fault.independent_evidence.example.test", "address, identifier"],
  ["/home/hidden/.dokimos/config.toml", "address, path"],
  ["Review jira.allow and fern@mist.invalid", "address"],
  [".dokimos/config.toml /home/hidden", "path"],
  [`build=${"a".repeat(64)}`, "identifier"],
  ["review.item:8080", "address"],
  ["1".repeat(8), "identifier"],
])("debrief flags private text but never repeats it (%s)", (line, kinds) => {
  expect(() => debrief(`Safe line\n${line}`)).toThrow(
    new Error(`Review line 2 for private details. Found ${kinds}.`),
  );
});

test("debrief refuses empty and oversized text without echo", () => {
  for (const draft of [" ", "1".repeat(65537)]) expect(() => debrief(draft)).toThrow(/^Review a draft/);
});

test("audit counts validated observations, groups unrecognized diagnostics and credits just the active run", async () => {
  mkdirSync(folder, { mode: 0o700 });
  writeFileSync(join(folder, "config.toml"), '[app]\nbase_url="https://private.invalid"\nrevision="v1"\n', {
    mode: 0o600,
  });
  const ledger = connectLedger(join(folder, "ledger.db"));
  const map = join(folder, "map.db");
  const scope = { criteria: ["private title"], pages: ["/private"] };
  const [id, run] = ["C1", "private-run"];
  const start = {
    kind: "start",
    command: "test",
    ticket: "PRIVATE-1",
    ...scope,
    selected: [id],
    cases: [{ id, ...scope, intent: "CHECK BEHAVIOR", prerequisites: ["Viewer"] }],
  };
  const key = { case: id, attempt: 1 };
  try {
    startRun(ledger, run, start, root, () => 10);
    const batch = record(
      ledger,
      run,
      [
        {
          kind: "decision",
          ...key,
          rule: "Current",
          verified: true,
          authorized: true,
          note: "Private evidence",
          expected: "private title",
          source: "User",
        },
        { kind: "batch", ...key, revision: "v1", record: "private-item" },
      ],
      { workspace: root },
    );
    const live = prepareBatch(ledger, root, batch.batch);
    expect(live.claim(["check"])).toBe(true);
    const result = v.parse(outcome, {
      result: {
        ok: true,
        steps_completed: 1,
        current_url: "",
        matched_route: "/private",
        screenshot_path: "private.png",
        evidence: {
          console: 1,
          page: 0,
          http: 0,
          graphql_checked: 0,
          graphql_errors: 0,
          graphql_incomplete: 0,
        },
      },
    }).result;
    if (!result) throw Error("No test observation.");
    live.observe(result, {
      dropped: 1,
      diagnostics: [
        { kind: "console", phase: "step 1" },
        { kind: "private", phase: "private", reason: "private" },
      ],
    });
    recordUsage(map, "mcp", "find", "ok", 10, 2);
    startRun(ledger, "parallel", start, root, () => 20);
    recordUsage(map, "mcp", "find", "ok", 10, 2);
    finishRun(ledger, run);
    recordUsage(map, "mcp", "find", "ok", 10, 2);
  } finally {
    ledger.close();
  }
  const detail = await audit(["--detail", "--run", run], root);
  expect(detail).not.toMatch(/private/i);
  expect(JSON.parse(detail)).toMatchObject({
    latest_run: {
      status: "readable",
      observations: { ok: 1 },
      steps_sent: 1,
      steps_completed: 1,
      diagnostics_dropped: 1,
      checks: { "ui/ok": 1 },
      diagnostics: { "console/none/step": 1, "other/other/other": 1 },
    },
    usage: { run: { "mcp/find/ok": { count: 1 } }, workspace: { "mcp/find/ok": { count: 3 } } },
  });
  expect(JSON.parse(await audit(["--detail"], root)).usage.run).toMatchObject({
    "mcp/find/ok": { count: 1 },
  });
  expect(debrief(detail)).toMatch(/manual review/);
});

test("an empty ledger journal is never credited, even with an old active marker", () => {
  mkdirSync(join(folder, "runs"), { mode: 0o700, recursive: true });
  writeFileSync(join(folder, "runs", ".active-empty"), "", { mode: 0o600 });
  const db = connectLedger(join(folder, "ledger.db"));
  db.prepare("INSERT INTO runs VALUES (?,?,NULL)").run("empty", 1);
  db.close();
  recordUsage(join(folder, "map.db"), "cli", "impact", "ok", 30, 5);
  expect(readUsage(join(folder, "usage.json"), "empty")).toMatchObject({
    workspace: { "cli/impact/ok": { count: 1 } },
    run: "unrecorded",
  });
});
