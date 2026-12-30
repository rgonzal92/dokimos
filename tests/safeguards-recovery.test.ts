import { spawnSync } from "node:child_process";
import { once } from "node:events";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { gzipSync } from "node:zlib";
import { expect, onTestFinished, test } from "vitest";
import { Approvals, type Preparation } from "../src/browser/approval.ts";
import { loadConfig } from "../src/core/config.ts";
import { isWorkspaceTrusted } from "../src/core/files.ts";
import { readbackCheck } from "../src/core/readback.ts";
import { connectLedger } from "../src/store/db.ts";
import { isOwnedRecord, markCleanedUp, ownedRecords, recordCreated } from "../src/store/records.ts";
import { prepareBatch, record, startRun } from "../src/store/report.ts";
import { runOp } from "../src/surface/ops.ts";
import { ticket } from "../src/surface/ticket.ts";

function setupWorkspace(configText: string) {
  const root = mkdtempSync(join(tmpdir(), "phase4-safe-"));
  mkdirSync(join(root, ".dokimos"), { mode: 0o700 });
  const cfgPath = join(root, ".dokimos/config.toml");
  writeFileSync(cfgPath, configText, { mode: 0o600 });
  const db = connectLedger(join(root, ".dokimos/ledger.db"));
  onTestFinished(() => {
    db.close();
    rmSync(root, { recursive: true, force: true });
  });
  return { root, cfgPath, db, configText };
}

function makePrep(overrides: Partial<Preparation> = {}): Preparation {
  return {
    batch: "b.0123456789ab.run1",
    case: "C1",
    build: "build-1",
    revision: "rev-1",
    record: "rec-9919",
    snapshot_id: "s1",
    row: "s1:e4",
    live: {
      route: "/tickets/new",
      account: ["#who", "Support"],
      agency: ["#scope", "Staging"],
      role: ["#role", "Agent"],
      ready: ["h1", "Tickets Staging"],
      identity: ["#item", "Ticket 9919"],
      state: ["#status", "Draft"],
      prepare: {
        designation: "user",
        record: "rec-9919",
        effects: ["create"],
        button: "Create Ticket",
        after: "Open",
        cleanup: "restore",
      },
    },
    ...overrides,
  };
}

test("readbackCheck enforces GET/HEAD, approved hosts, no redirects, gzip-bomb abort at 64 KiB, and secret masking", async () => {
  const bomb = gzipSync(Buffer.alloc(256 * 1024, "A"));
  const secretToken = ["Bearer ", "eyJ", "hbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig"].join("");
  const server = createServer((req, res) => {
    if (req.url === "/bomb") {
      res.writeHead(200, { "content-type": "text/plain", "content-encoding": "gzip" });
      res.end(bomb);
    } else if (req.url === "/redirect") {
      res.writeHead(302, { location: "https://outside.example.test/leak" });
      res.end();
    } else if (req.url === "/tickets/9919") {
      res.writeHead(200, { "content-type": "application/json" });
      res.end(JSON.stringify({ id: 9919, priority: "URGENT", auth: secretToken }));
    } else {
      res.writeHead(404);
      res.end();
    }
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  onTestFinished(() => void server.close());
  const addr = server.address();
  if (!addr || typeof addr === "string") throw new Error("Missing port");
  const base = `http://127.0.0.1:${addr.port}`;
  const { cfgPath } = setupWorkspace(`[app]\nbase_url="${base}"\nauth_hosts=["auth.example.test"]\n`);
  const { app } = loadConfig(cfgPath);

  const mutating = await readbackCheck(`${base}/tickets/9919`, app, {
    method: "DELETE" as unknown as "GET",
  });
  expect(mutating).toMatchObject({ ok: false, error: expect.stringMatching(/GET or HEAD/) });

  const external = await readbackCheck("https://elsewhere.example.test/api", app);
  expect(external).toMatchObject({ ok: false, error: expect.stringMatching(/outside approved/) });

  const authHost = await readbackCheck("https://auth.example.test/userinfo", app);
  expect(authHost).toMatchObject({ ok: false, error: expect.stringMatching(/outside approved/) });

  const redir = await readbackCheck(`${base}/redirect`, app);
  expect(redir).toMatchObject({ ok: false, error: expect.stringMatching(/failed or redirected/) });

  const exploded = await readbackCheck(`${base}/bomb`, app);
  expect(exploded).toMatchObject({ ok: false, truncated: true });
  expect(Buffer.byteLength(exploded.body)).toBeLessThanOrEqual(65_536);

  const ok = await readbackCheck(`${base}/tickets/9919`, app, { expectedContext: "URGENT" });
  expect(ok).toMatchObject({ ok: true, status: 200, truncated: false });
  expect(ok.body).toContain('"priority":"URGENT"');
  expect(ok.body).toContain("[masked]");
  expect(ok.body).not.toContain("hbGciOiJIUzI1NiJ9");

  const wrongCtx = await readbackCheck(`${base}/tickets/9919`, app, { expectedContext: "WrongTenant" });
  expect(wrongCtx).toMatchObject({ ok: false, error: expect.stringMatching(/expected account or scope/) });
});

test("created_records tracks ownership and leaves a second user's concurrent modification intact on cleanup", () => {
  const { db } = setupWorkspace('[app]\nbase_url="https://staging.example.test"\n');
  recordCreated(db, {
    run_id: "run1",
    record_id: "tickets/9919",
    endpoint: "/api/tickets/9919",
    version: "v7",
    operation: "op-create",
    created_ms: 1000,
  });
  expect(ownedRecords(db, "run1")).toMatchObject({ truncated: false });
  expect(ownedRecords(db, "run1").records).toHaveLength(1);
  expect(isOwnedRecord(db, "run1", "tickets/9919")?.version).toBe("v7");

  const unowned = markCleanedUp(db, { run_id: "run1", record_id: "tickets/1042", current_version: "v1" });
  expect(unowned).toMatchObject({ cleaned: false, conflict: true });

  const concurrent = markCleanedUp(db, {
    run_id: "run1",
    record_id: "tickets/9919",
    current_version: "v8",
    now: 2000,
  });
  expect(concurrent).toMatchObject({
    cleaned: false,
    conflict: true,
    reason: expect.stringMatching(/Concurrent modification.*version mismatch/),
  });
  expect(concurrent.reason).not.toContain("v8");
  expect(isOwnedRecord(db, "run1", "tickets/9919")?.conflict_note).toContain("Concurrent modification");

  const missingVersion = markCleanedUp(db, { run_id: "run1", record_id: "tickets/9919", now: 2100 });
  expect(missingVersion).toMatchObject({ cleaned: false, conflict: true });

  const matched = markCleanedUp(db, {
    run_id: "run1",
    record_id: "tickets/9919",
    current_version: "v7",
    now: 3000,
  });
  expect(matched).toEqual({ cleaned: true, conflict: false, reason: "" });
  expect(isOwnedRecord(db, "run1", "tickets/9919")).toBeUndefined();
});

test("workspace policy grants require a personal trust receipt, refuse non-owned deletes, and support generalized version-cas", async () => {
  const fakeHome = mkdtempSync(join(tmpdir(), "phase4-home-"));
  const priorHome = process.env.HOME;
  process.env.HOME = fakeHome;
  onTestFinished(() => {
    process.env.HOME = priorHome;
    rmSync(fakeHome, { recursive: true, force: true });
  });
  const cfgText = [
    "[app]",
    'base_url = "https://staging.example.test"',
    'known_startup_errors = ["Benign telemetry offline"]',
    "[jira]",
    'project_key = "QA"',
    'trusted_criteria_site = "https://jira.example.test"',
    'trusted_criteria = ["section"]',
    "allow_attachment_metadata = true",
    "[policy]",
    'allow_writes = ["create", "edit", "save", "cleanup_owned"]',
  ].join("\n");
  const { root, cfgPath, db, configText } = setupWorkspace(cfgText);
  const cfg = () => loadConfig(cfgPath);
  expect(cfg().app.known_startup_errors).toEqual(["Benign telemetry offline"]);
  expect(cfg().jira.allow_attachment_metadata).toBe(true);

  const untrusted = new Approvals(
    root,
    cfg,
    () => [],
    (run, id) => !!isOwnedRecord(db, run, id),
  );
  expect(isWorkspaceTrusted(root, configText)).toBe(false);
  expect(() => untrusted.authorize(makePrep())).toThrow(/Personal approval required/);

  const untrustedAttach = await ticket(
    ["QA-1", "--attachment", "42", "--site", "https://jira.example.test", "--question", "Check screenshot?"],
    "",
    { jira: cfg().jira, workspace: root },
  );
  expect(untrustedAttach).toContain("Attachment access disabled");

  expect(await runOp("trust", [], root)).toContain("Trusted workspace");
  expect(isWorkspaceTrusted(root, configText)).toBe(true);

  let calledJira = false;
  await ticket(
    ["QA-1", "--attachment", "42", "--site", "https://jira.example.test", "--question", "Check screenshot?"],
    "",
    {
      jira: cfg().jira,
      workspace: root,
      run: () => {
        calledJira = true;
        return "{}";
      },
    },
  );
  expect(calledJira).toBe(true);

  expect(
    await runOp("records", ["run1", "--add", "rec-cli", "--endpoint", "/api/x", "--version", "v1"], root),
  ).toContain("Recorded owned record");
  expect(await runOp("records", ["run1"], root)).toContain("rec-cli");
  expect(await runOp("fact", ["save", "--route", "/x", "--summary", "Verified"], root)).toContain(
    "Saved fact",
  );
  expect(await runOp("fact", ["list", "--route", "/x"], root)).toContain("Verified");
  const trusted = new Approvals(
    root,
    cfg,
    () => [],
    (run, id) => !!isOwnedRecord(db, run, id),
  );
  expect(trusted.authorize(makePrep()).create).toMatch(/^policy [0-9a-f]{64}$/);

  const nonOwnedDelete = makePrep();
  nonOwnedDelete.live.prepare.effects = ["delete"];
  expect(() => trusted.authorize(nonOwnedDelete)).toThrow(/Personal approval required/);

  recordCreated(db, {
    run_id: "run1",
    record_id: "rec-9919",
    endpoint: "/api/tickets/9919",
    version: "v1",
    operation: "create",
    created_ms: 10,
  });
  expect(trusted.authorize(nonOwnedDelete).delete).toMatch(/^policy [0-9a-f]{64}$/);

  const sendOp = makePrep();
  sendOp.live.prepare.effects = ["send"];
  expect(() => trusted.authorize(sendOp)).toThrow(/Personal approval required/);

  const versionCas = makePrep();
  versionCas.live.identity = ["#setting", "Offline threshold"];
  versionCas.live.state = ["#value", "15 min"];
  Object.assign(versionCas.live.prepare, {
    effects: ["save"],
    button: "Save threshold",
    after: "30 min",
    cleanup: "restore",
    shared: {
      protection: "version-cas",
      version: ["#ver", "v7"],
      receipt: ["#rcpt", "init"],
      operation: "set-30",
    },
  });
  expect(() => trusted.authorize(versionCas)).toThrow(/Personal approval required/);
  expect(trusted.markers(versionCas, false)).toEqual([
    ["#setting", "Offline threshold"],
    ["#value", "15 min"],
    ["#ver", "v7"],
    ["#rcpt", "init"],
  ]);
  expect(trusted.markers(versionCas, true)).toEqual([
    ["#setting", "Offline threshold"],
    ["#value", "30 min"],
    ["#ver", "v8"],
    ["#rcpt", "set-30"],
  ]);
});

test("three-state write interruption holds uncertain writes and reconciles committed records without duplication", async () => {
  const { root, db } = setupWorkspace('[app]\nbase_url="https://staging.example.test"\nrevision="r-400"\n');
  startRun(
    db,
    "int-run",
    {
      kind: "start",
      command: "test",
      ticket: "SAFE-4",
      criteria: ["Create isolated record"],
      pages: ["/tickets/new"],
      cases: [
        {
          id: "C1",
          intent: "CHECK BEHAVIOR",
          criteria: ["Create isolated record"],
          pages: ["/tickets/new"],
          prerequisites: ["Agent"],
        },
      ],
      selected: ["C1"],
    },
    root,
  );
  const append = (data: unknown) => record(db, "int-run", data, { workspace: root });

  expect(() =>
    append([
      {
        kind: "decision",
        case: "C1",
        attempt: 1,
        rule: "Current",
        note: "Pre-dispatch invalid attempt mismatch",
        expected: "Record created",
        source: "User this run",
        authorized: true,
        verified: true,
      },
      { kind: "batch", case: "C1", attempt: 2, revision: "r-400", record: "rec1" },
    ]),
  ).toThrow(/attempt/i);

  const batchId = append([
    {
      kind: "decision",
      case: "C1",
      attempt: 1,
      rule: "Current",
      note: "Dispatch create",
      expected: "Record created",
      source: "User this run",
      authorized: true,
      verified: true,
    },
    { kind: "batch", case: "C1", attempt: 1, revision: "r-400", record: "rec1" },
  ]).batch;
  const pending = prepareBatch(db, root, batchId);
  expect(pending.claim(["click"])).toBe(true);

  expect(() =>
    append([
      {
        kind: "decision",
        case: "C1",
        attempt: 2,
        rule: "Current",
        note: "Unsafe retry while attempt 1 outcome unknown",
        expected: "Record created",
        source: "User this run",
        authorized: true,
        verified: true,
      },
      { kind: "batch", case: "C1", attempt: 2, revision: "r-400", record: "rec1" },
    ]),
  ).toThrow(/locked/i);

  const serverCommitted = await readbackCheck(
    "https://staging.example.test/api/tickets/rec1",
    loadConfig(join(root, ".dokimos/config.toml")).app,
    {
      fetch: async () => new Response(JSON.stringify({ id: "rec1", version: "v1" }), { status: 200 }),
    },
  );
  expect(serverCommitted.ok).toBe(true);
  recordCreated(db, {
    run_id: "int-run",
    record_id: "rec1",
    endpoint: "/api/tickets/rec1",
    version: "v1",
    operation: "reconciled",
    created_ms: Date.now(),
  });
  expect(isOwnedRecord(db, "int-run", "rec1")?.operation).toBe("reconciled");
});

test("Guard requires confirmation on workspaces.trust edits", () => {
  const input = JSON.stringify({
    tool_name: "Write",
    tool_input: { file_path: "~/.local/share/dokimos/workspaces.trust", content: "bad" },
  });
  const proc = spawnSync(process.execPath, ["dist/guard.mjs"], { input, encoding: "utf8", timeout: 5000 });
  expect(proc.status).toBe(0);
  expect(JSON.parse(proc.stdout).hookSpecificOutput).toMatchObject({
    permissionDecision: "ask",
  });
});
