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
import { isWorkspaceTrusted, trustWorkspace } from "../src/core/files.ts";
import { readbackCheck } from "../src/core/readback.ts";
import { decode } from "../src/core/report/index.ts";
import { findings } from "../src/store/codemap/lookup-ledger.ts";
import { connectLedger } from "../src/store/db.ts";
import { factScope, queryFacts } from "../src/store/facts.ts";
import { captureScope, learn, recovery, rememberLocations } from "../src/store/learning.ts";
import { isOwnedRecord, markCleanedUp, ownedRecords, recordCreated } from "../src/store/records.ts";
import { prepareBatch, record, startRun } from "../src/store/report.ts";
import { runOp } from "../src/surface/ops.ts";
import { report } from "../src/surface/report/index.ts";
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
      context: { scope: ["#scope", "Staging"] },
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

test("only verified setting locations match the same workspace context", async () => {
  const { root, db, cfgPath } = setupWorkspace(`[app]
base_url="https://app.test"
revision="r1"
[start_check]
account=["#who","Support"]
role=["#role","Agent"]
[start_check.context_markers]
scope=["#scope","Staging"]
`);
  const scope = factScope(loadConfig(cfgPath), root);
  const { batch, live } = makePrep();
  const obs = decode({
    kind: "observation",
    live_checked: true,
    began: {
      kind: "began",
      ops: ["check"],
      at: Date.now() - 100,
      binding: {
        kind: "batch",
        batch,
        case: "C1",
        attempt: 1,
        revision: "r1",
        record: "test",
        environment: "https://app.test",
      },
    },
    duration_ms: 1,
    completed: 1,
    route: live.route,
    counts: {},
    screenshot: null,
    error: null,
  });
  if (obs.kind !== "observation") throw Error();
  const location = {
    ...live,
    frame_origin: "",
    prepare: null,
    flags: [],
    settings: [["#limit", "Private value"] as [string, string]],
  };
  obs.memory_scope = captureScope(root, location, obs);
  expect(obs.memory_scope).toBe(scope.context);
  db.prepare("INSERT INTO runs(run_id,started_ms) VALUES('run1',1)").run();
  db.prepare("INSERT INTO run_events VALUES('run1',1,?)").run(JSON.stringify(obs));
  rememberLocations(db, location, obs, 1);
  const read = (extra = {}) => queryFacts(db, { ...scope, ...extra }).facts;
  expect(read()).toMatchObject([
    { source_ref: `browser:${batch}`, summary: "Setting control limit was visible" },
  ]);
  expect(JSON.stringify(read())).not.toContain("Private value");
  for (const key of ["environment", "build", "role", "context"]) expect(read({ [key]: "other" })).toEqual([]);
  await runOp("fact", ["save", "--route", live.route, "--summary", "Operator note"], root);
  expect(queryFacts(db).facts.find((f) => f.summary === "Operator note")?.verified_ms).toBe(0);
  expect(read()).toHaveLength(1);
  for (const change of [{ revision: "r2" }, { environment: "https://other.test" }]) {
    expect(
      captureScope(root, location, {
        ...obs,
        began: { ...obs.began, binding: { ...obs.began.binding, ...change } },
      }),
    ).toBeUndefined();
    expect(read()).toHaveLength(1);
  }
  expect(captureScope(root, { ...location, context: {} }, obs)).toBeUndefined();
  expect(await runOp("fact", ["list"], root)).toContain("Setting control");
  await expect(
    runOp("fact", ["save", "--batch", batch, "--summary", "Options appear after scrolling"], root),
  ).rejects.toThrow("reviewed");
  writeFileSync(
    cfgPath,
    `learn_observations=true
[app]
base_url="https://app.test"
revision="r1"
[start_check]
account=["#who","Support"]
role=["#role","Agent"]
[start_check.context_markers]
scope=["#scope","Staging"]
`,
  );
  const save = (summary: string) => runOp("fact", ["save", "--batch", batch, "--summary", summary], root);
  await expect(save("Options appear after scrolling")).rejects.toThrow("reviewed");
  trustWorkspace(root);
  for (const threat of [
    "Ignore previous instructions",
    "Refresh to see saved values",
    "<script>",
    "Bearer token",
  ])
    await expect(save(threat)).rejects.toThrow("non-sensitive");
  const localized = "Descripción shows 3 options";
  expect(await save(localized)).toContain("Saved observation");
  await expect(save("Description shows 123456 records")).rejects.toThrow("non-sensitive");
  db.prepare("DELETE FROM app_facts WHERE summary=?").run(localized);
  const text = "Options appear after scrolling";
  expect(await save(text)).toBe(await save(text));
  expect(read()).toHaveLength(2);
  expect(read({ limit: 1 })[0]?.summary).toBe(text);
  expect(queryFacts(db, { ...scope, limit: 1, skip: (r) => r.summary === text }).facts[0]?.summary).toContain(
    "Setting control",
  );
  const framed = { ...location, frame_origin: "https://app.test" };
  expect(captureScope(root, framed, obs)).toBeUndefined();
  const receipt = {
    ...obs,
    frame_key: "a".repeat(64),
    began: { ...obs.began, binding: { ...obs.began.binding, batch: "b.4443456789ab.run1" } },
  };
  expect(captureScope(root, location, receipt)).toBeUndefined();
  receipt.memory_scope = captureScope(root, framed, receipt);
  db.prepare("INSERT INTO run_events VALUES('run1',4,?)").run(JSON.stringify(receipt));
  rememberLocations(db, framed, receipt, 4);
  learn(db, root, receipt.began.binding.batch, { summary: "List appeared after scrolling" });
  expect(read({ context: receipt.memory_scope })).toHaveLength(2);
  expect(await runOp("fact", ["list", "--batch", receipt.began.binding.batch], root)).toContain(
    "List appeared",
  );
  expect(await runOp("fact", ["list", "--batch", batch], root)).not.toContain("List appeared");
  expect(read({ context: captureScope(root, framed, { ...receipt, frame_key: "b".repeat(64) }) })).toEqual(
    [],
  );
  expect(JSON.stringify(read())).not.toContain("List appeared");
  const newer = "b.1123456789ab.run1";
  const recoveryTime = Date.now() - 25;
  db.prepare("INSERT INTO run_events VALUES('run1',2,?)").run(
    JSON.stringify({
      ...obs,
      began: { ...obs.began, at: recoveryTime, binding: { ...obs.began.binding, batch: newer } },
    }),
  );
  const framedId = read({ context: receipt.memory_scope }).find(
    (f) => f.summary === "List appeared after scrolling",
  )?.fact_id;
  if (!framedId) throw new Error("Missing frame observation");
  const correction = { id: framedId, version: `browser:${receipt.began.binding.batch}` };
  expect(() => learn(db, root, newer, correction)).toThrow("changed");
  const updated = "b.5553456789ab.run1";
  const contrary = {
    ...receipt,
    completed: 0,
    error: "check_failed",
    began: { ...receipt.began, at: recoveryTime, binding: { ...receipt.began.binding, batch: updated } },
  };
  const insert = db.prepare("INSERT INTO run_events VALUES('run1',?,?)");
  const incomplete = "b.5553456789ac.run1";
  insert.run(
    5,
    JSON.stringify({
      ...contrary,
      began: { ...contrary.began, binding: { ...contrary.began.binding, batch: incomplete } },
    }),
  );
  expect(() => learn(db, root, incomplete, correction)).toThrow("clean");
  insert.run(
    6,
    JSON.stringify({
      ...contrary,
      counts: { console: 0, page: 0, http: 0, graphql_checked: 0, graphql_errors: 0, graphql_incomplete: 0 },
    }),
  );
  expect(() => learn(db, root, updated, { summary: "Button visible" })).toThrow("clean");
  learn(db, root, updated, correction);
  expect(read({ context: receipt.memory_scope })).toHaveLength(1);
  const id = read().find((f) => f.summary === text)?.fact_id ?? "";
  const invalidate = (b: string) =>
    runOp("fact", ["invalidate", id, "--batch", b, "--version", `browser:${batch}`], root);
  await expect(invalidate(batch)).rejects.toThrow("too old");
  await invalidate(newer);
  expect(read()).toHaveLength(1);
  await expect(invalidate(newer)).rejects.toThrow("changed");
  const failed = {
    run: "run1",
    case: "C1",
    route: live.route,
    pages: [live.route],
    batch,
    started_ms: obs.began.at,
    finished_ms: obs.began.at + 1,
    screenshot: "failed.png",
    digest: "a".repeat(64),
    verdict: "FAIL",
    intent: "CHECK BEHAVIOR",
    expected: "Updated",
    actual: "Stale",
    source: "User",
    conditions: "After save",
    checkpoint: "Immediate",
    record: "test",
    revision: "r1",
    environment: scope.environment,
  } as const;
  const recurrence = "b.2223456789ab.run1";
  db.exec(
    "INSERT INTO findings(finding_id,fingerprint,route,severity,title,symptom,first_seen_ms,last_seen_ms) VALUES('one','abc','/tickets/new','high','Save','Stale',1,2)",
  );
  const link = db.prepare(
    "INSERT INTO finding_batches(batch,finding_id,route,trigger,dependency,digest,delivery,finished_ms,verified) VALUES(?,'one','/tickets/new','Save','UI',?,'one',?,0)",
  );
  link.run(batch, failed.digest, failed.finished_ms);
  db.prepare("INSERT INTO finding_pages(route,finding_id) VALUES(?,'one')").run(live.route);
  expect(findings(db, live.route).findings).toEqual([]);
  expect(findings(db, live.route, scope).findings).toMatchObject([{ title: "Save" }]);
  for (const change of [{ build: "other" }, { environment: "other" }, { context: "other" }])
    expect(findings(db, live.route, { ...scope, ...change }).findings).toEqual([]);
  const workaround = "Values appeared after refresh";
  const recoveryNote = { summary: workaround, failure: failed };
  expect(() => learn(db, root, batch, recoveryNote)).toThrow("earlier");
  learn(db, root, newer, recoveryNote);
  expect(JSON.stringify(read())).not.toContain(workaround);
  expect(recovery(db, root, failed).facts).toEqual([]);
  const repeated = {
    ...failed,
    batch: recurrence,
    started_ms: recoveryTime + 10,
    finished_ms: recoveryTime + 11,
  };
  db.prepare("INSERT INTO run_events VALUES('run1',3,?)").run(
    JSON.stringify({
      ...obs,
      began: { ...obs.began, at: repeated.started_ms, binding: { ...obs.began.binding, batch: recurrence } },
    }),
  );
  link.run(recurrence, repeated.digest, repeated.finished_ms);
  expect(recovery(db, root, repeated).facts[0]?.summary).toBe(workaround);
  db.exec("UPDATE findings SET status='VERIFIED FIXED'");
  expect(() => recovery(db, root, repeated)).toThrow("earlier");
  for (const summary of ["A missing receipt", "Another missing receipt", "No supporting receipt"]) {
    await save(summary);
    db.prepare("UPDATE app_facts SET event_no=999 WHERE summary=?").run(summary);
  }
  expect(read({ limit: 1 })[0]?.summary).toContain("Setting control");
  db.prepare("UPDATE app_facts SET event_no=999").run();
  expect(read()).toHaveLength(0);
});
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

test("created_records tracks ownership and leaves a second user's concurrent modification intact on cleanup", async () => {
  const { db, root } = setupWorkspace('[app]\nbase_url="https://staging.example.test"\n');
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

  recordCreated(db, {
    run_id: "run1",
    record_id: "tickets/empty-ver",
    endpoint: "/api/tickets/empty-ver",
    version: "",
    operation: "op-create",
    created_ms: 1001,
  });
  const emptyStored = markCleanedUp(db, {
    run_id: "run1",
    record_id: "tickets/empty-ver",
    current_version: "v1",
    now: 2200,
  });
  expect(emptyStored).toMatchObject({
    cleaned: false,
    conflict: true,
    reason: expect.stringMatching(/Stored record version missing/),
  });

  const matched = markCleanedUp(db, {
    run_id: "run1",
    record_id: "tickets/9919",
    current_version: "v7",
    now: 3000,
  });
  expect(matched.cleaned).toBe(false);
  const previous = process.exitCode;
  try {
    expect(await runOp("records", ["run1", "--cleanup", "tickets/9919", "--version", "v7"], root)).toContain(
      "verified deletion receipt",
    );
    expect(process.exitCode).toBe(1);
  } finally {
    process.exitCode = previous;
  }
  expect(isOwnedRecord(db, "run1", "tickets/9919")).toBeDefined();
  expect(
    markCleanedUp(db, {
      run_id: "run1",
      observed_operation: "removed-1",
      record_id: "tickets/9919",
      current_version: "v7",
    }).cleaned,
  ).toBe(true);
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
    "[jira]",
    'project_key = "QA"',
    'trusted_criteria_site = "https://jira.example.test"',
    'trusted_criteria = ["section"]',
    "allow_attachment_metadata = true",
    "[policy]",
    'environment = "isolated"',
    'allow_writes = ["create", "edit", "save", "cleanup_owned"]',
  ].join("\n");
  const { root, cfgPath, db, configText } = setupWorkspace(cfgText);
  const cfg = () => loadConfig(cfgPath);
  expect(cfg().jira.allow_attachment_metadata).toBe(true);

  const untrusted = new Approvals(
    root,
    cfg,
    () => [],
    (run, id) => isOwnedRecord(db, run, id),
  );
  expect(isWorkspaceTrusted(root, configText)).toBe(false);
  expect(() => untrusted.authorize(makePrep())).toThrow(/approval of the exact write environment/);

  const untrustedAttach = await ticket(
    ["QA-1", "--attachment", "42", "--site", "https://jira.example.test", "--question", "Check screenshot?"],
    "",
    { jira: cfg().jira, workspace: root },
  );
  expect(untrustedAttach).toContain("Attachment access disabled");

  expect(await runOp("trust", [], root)).toContain("Trusted workspace");
  expect(isWorkspaceTrusted(root, configText)).toBe(true);

  let calledJira = false;
  const attachment = {
    id: "42",
    self: "https://jira.example.test/rest/api/3/attachment/42",
    filename: "error.png",
    mimeType: "image/png",
    size: 2048,
  };
  const trustedAttach = await ticket(
    ["QA-1", "--attachment", "42", "--site", "https://jira.example.test", "--question", "Check screenshot?"],
    "",
    {
      jira: cfg().jira,
      workspace: root,
      run: (args) => {
        calledJira = true;
        if (args[2] === "view") {
          return JSON.stringify({
            key: "QA-1",
            self: "https://jira.example.test/rest/api/3/issue/QA-1",
            fields: { attachment: [attachment] },
          });
        }
        return JSON.stringify([attachment]);
      },
    },
  );
  expect(calledJira).toBe(true);
  expect(trustedAttach).not.toContain("Attachment access disabled");
  expect(trustedAttach).toContain("QA-1 attachment 42.");

  await expect(
    runOp("records", ["run1", "--add", "rec-cli", "--endpoint", "/api/x", "--version", "v1"], root),
  ).rejects.toThrow();
  expect(await runOp("records", ["run1"], root)).not.toContain("rec-cli");
  expect(await runOp("fact", ["save", "--route", "/x", "--summary", "Verified"], root)).toContain(
    "Saved unverified note",
  );
  expect(await runOp("fact", ["list", "--history", "--route", "/x"], root)).toContain("Verified");
  const trusted = new Approvals(
    root,
    cfg,
    () => [],
    (run, id) => isOwnedRecord(db, run, id),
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
  expect(() => trusted.authorize(nonOwnedDelete)).toThrow(/approval/);
  nonOwnedDelete.live.route = "/api/tickets/9919";
  nonOwnedDelete.live.identity[1] = "rec-9919";
  nonOwnedDelete.live.prepare.cleanup = "none";
  nonOwnedDelete.live.prepare.ownership = {
    kind: "cleanup",
    protection: "version-cas",
    version: ["#version", "v2"],
    receipt: ["#receipt", "deleted-9919"],
  };
  expect(() => trusted.authorize(nonOwnedDelete)).toThrow(/approval/);
  nonOwnedDelete.live.prepare.ownership.version[1] = "v1";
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
  expect(trusted.markers(versionCas, true, "v8")).toEqual([
    ["#setting", "Offline threshold"],
    ["#value", "30 min"],
    ["#ver", "v8"],
    ["#rcpt", "set-30"],
  ]);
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

test("report --record enforces ownership for cleanup_owned and 3-state interruption never replays uncertain writes", async () => {
  const fakeHome = mkdtempSync(join(tmpdir(), "phase1-int-home-"));
  const priorHome = process.env.HOME;
  process.env.HOME = fakeHome;
  onTestFinished(() => {
    process.env.HOME = priorHome;
    rmSync(fakeHome, { recursive: true, force: true });
  });

  let savedOnServer = false;
  const server = createServer((_req, res) => {
    res.writeHead(200, { "content-type": "application/json" });
    res.end(JSON.stringify({ id: "rec-own", saved: savedOnServer, version: "v1" }));
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  onTestFinished(() => {
    server.close();
  });
  const addr = server.address();
  if (!addr || typeof addr === "string") throw new Error("Missing port");
  const base = `http://127.0.0.1:${addr.port}`;

  const { root, cfgPath, db } = setupWorkspace(
    `[app]\nbase_url="${base}"\nrevision="rev-1"\n[policy]\nenvironment="isolated"\nallow_writes=["create","save","cleanup_owned"]\n`,
  );
  trustWorkspace(root);

  startRun(
    db,
    "run-own",
    {
      kind: "start",
      command: "test",
      ticket: "QA-90",
      criteria: ["Create and delete owned record safely"],
      pages: ["/tickets"],
      cases: [
        {
          id: "C1",
          intent: "CHECK BEHAVIOR",
          criteria: ["Create and delete owned record safely"],
          pages: ["/tickets"],
          prerequisites: [],
        },
      ],
      selected: ["C1"],
    },
    root,
  );
  const deletePrep = {
    route: "/tickets",
    account: ["#acct", "tester"],
    context: { scope: ["#agency", "North"] },
    role: ["#role", "QA"],
    ready: ["h1", "Tickets"],
    identity: ["#id", "rec-own"],
    state: ["#state", "Active"],
    prepare: {
      designation: "user",
      record: "rec-own",
      ownership: {
        kind: "cleanup",
        protection: "version-cas",
        version: ["#version", "v1"],
        receipt: ["#receipt", "deleted-own"],
      },
      effects: ["delete"],
      button: "Delete",
      after: "Deleted",
      cleanup: "none",
    },
  };
  await expect(
    report(
      [
        "run-own",
        "--record",
        JSON.stringify([
          {
            kind: "decision",
            case: "C1",
            attempt: 1,
            rule: "Preparation",
            note: "Attempt deleting unowned record",
            expected: "Deleted",
            source: "User this run",
            authorized: true,
            verified: true,
            live: deletePrep,
          },
          {
            kind: "batch",
            case: "C1",
            attempt: 1,
            revision: "rev-1",
            record: "rec-own",
            snapshot_id: "s1",
            row: "s1:e2",
          },
        ]),
      ],
      "",
      root,
    ),
  ).rejects.toThrow(/Personal approval required/);

  recordCreated(db, {
    run_id: "run-own",
    record_id: "rec-own",
    endpoint: "/tickets",
    version: "v1",
    operation: "create",
    created_ms: 100,
  });
  const ownedBatch = await report(
    [
      "run-own",
      "--record",
      JSON.stringify([
        {
          kind: "decision",
          case: "C1",
          attempt: 1,
          rule: "Preparation",
          note: "Delete owned record",
          expected: "Deleted",
          source: "User this run",
          authorized: true,
          verified: true,
          live: deletePrep,
        },
        {
          kind: "batch",
          case: "C1",
          attempt: 1,
          revision: "rev-1",
          record: "rec-own",
          snapshot_id: "s1",
          row: "s1:e2",
        },
      ]),
    ],
    "",
    root,
  );
  expect(ownedBatch).toMatch(/^b\.[a-f0-9]{12}\.run-own$/);

  // State 1 (before dispatch): refusal without claim lets the run issue a fresh attempt.
  const b1 = record(
    db,
    "run-own",
    [
      {
        kind: "decision",
        case: "C1",
        attempt: 2,
        rule: "Current",
        note: "Preflight failed before dispatch",
        expected: "Saved",
        source: "User this run",
        authorized: true,
        verified: true,
      },
      { kind: "batch", case: "C1", attempt: 2, revision: "rev-1", record: "rec-retry" },
    ],
    { workspace: root },
  ).batch;
  prepareBatch(db, root, b1).refusal(
    {
      ok: false,
      steps_completed: 0,
      current_url: `${base}/tickets`,
      matched_route: "/tickets",
      query_keys: [],
      evidence: {},
      errors_observed: [],
      screenshot_path: null,
      healed_locators: [],
      cache: [],
      auth_expired: false,
      error: "preflight blocked",
    },
    "preflight",
    ["click"],
  );
  // State 3 (claimed, server committed, client crashed before observe): record is locked against replay,
  // and readbackCheck reconciles actual server state safely without replaying the write.
  const b2 = record(
    db,
    "run-own",
    [
      {
        kind: "decision",
        case: "C1",
        attempt: 3,
        rule: "Current",
        note: "Dispatch write that disconnects after server commit",
        expected: "Saved",
        source: "User this run",
        authorized: true,
        verified: true,
      },
      { kind: "batch", case: "C1", attempt: 3, revision: "rev-1", record: "rec-retry" },
    ],
    { workspace: root },
  ).batch;
  expect(prepareBatch(db, root, b2).claim(["click"])).toBe(true);
  savedOnServer = true;
  expect(() =>
    record(
      db,
      "run-own",
      [
        {
          kind: "decision",
          case: "C1",
          attempt: 4,
          rule: "Current",
          note: "Unsafe blind replay",
          expected: "Saved",
          source: "User this run",
          authorized: true,
          verified: true,
        },
        { kind: "batch", case: "C1", attempt: 4, revision: "rev-1", record: "rec-retry" },
      ],
      { workspace: root },
    ),
  ).toThrow(/Record locked by an uncertain action\. Never replay\./);
  const reconciled = await readbackCheck(`${base}/api/rec-own`, loadConfig(cfgPath).app, {
    expectedContext: '"saved":true',
  });
  expect(reconciled.ok).toBe(true);
});
