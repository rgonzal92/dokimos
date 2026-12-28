import { once } from "node:events";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import * as v from "valibot";
import { afterAll, beforeAll, beforeEach, expect, test } from "vitest";
import { Browser, profileId } from "../src/browser/hosts/index.ts";
import { loadConfig } from "../src/core/config.ts";
import { personalStorage } from "../src/core/files.ts";
import { act, snapshot } from "../src/core/models.ts";
import { connectLedger, connectMap } from "../src/store/db.ts";
import { ensurePage } from "../src/store/navigation.ts";
import { evaluateRun, planBatch, readRun, record, startRun } from "../src/store/report.ts";
import { browserPath } from "./browser-path.ts";

const html = `<!doctype html><title>Items</title><link rel=icon href="data:,"><h1>Items</h1>
<button onclick="fetch('/add',{method:'POST'})">Add</button>
<button onclick="panel.hidden=false;old.remove()">Open</button><button id=old>Old</button>
<section id=panel hidden><button onclick="fetch('/save',{method:'POST'}).then(()=>{done.textContent='Saved'})">Save</button></section>
<p id=done role=status>Draft</p><i id=account>Sandbox</i><i id=agency>North</i><i id=role>Viewer</i>
<button onclick="setTimeout(()=>alert('late'),300)">Alert</button>
<button onclick="setTimeout(()=>fetch('/denied'),300)">Ping</button>
<button onclick="setTimeout(()=>{document.querySelector('h1').textContent='Other'},1500)">Rename</button><div style="position:relative"><button>Covered</button>
<div style="position:absolute;inset:0;background:#fff"></div></div>`;
let hits: string[] = [];
const app = createServer((req, res) => {
  hits.push(req.url ?? "");
  res
    .writeHead(req.url === "/denied" ? 401 : 200, { "content-type": "text/html" })
    .end(req.method === "POST" ? "{}" : html);
});
let base = "",
  workspace = "",
  client: Browser,
  db: ReturnType<typeof connectLedger>;
beforeAll(async () => {
  app.listen(0, "127.0.0.1");
  await once(app, "listening");
  const address = app.address();
  if (!address || typeof address === "string") throw new Error();
  base = `http://127.0.0.1:${address.port}`;
});
afterAll(() => {
  app.closeAllConnections();
  app.close();
});
const item = {
  id: "C1",
  intent: "CHECK BEHAVIOR",
  criteria: ["Saved"],
  pages: ["/items"],
  prerequisites: [],
};
beforeEach(async () => {
  hits = [];
  workspace = mkdtempSync(join(tmpdir(), "rounds-"));
  mkdirSync(join(workspace, ".dokimos"), { mode: 0o700 });
  const settings = join(workspace, ".dokimos/config.toml");
  writeFileSync(settings, `[app]\nbase_url="${base}"\n[browser]\nexecutable_path="${browserPath}"\n`, {
    mode: 0o600,
  });
  mkdirSync(join(personalStorage(true), "profiles", profileId(loadConfig(settings), workspace)), {
    recursive: true,
    mode: 0o700,
  });
  const map = connectMap(join(workspace, ".dokimos/map.db"));
  ensurePage(map, "/items");
  map.close();
  db = connectLedger(join(workspace, ".dokimos/ledger.db"));
  const { criteria, pages, id } = item;
  startRun(
    db,
    "trial",
    { kind: "start", command: "run", ticket: "", criteria, pages, cases: [item], selected: [id] },
    workspace,
  );
  client = new Browser(workspace);
  return async () => {
    await client.close();
    db.close();
    rmSync(workspace, { recursive: true, force: true });
  };
});
const batch = (attempt = 1) => ({ kind: "batch", case: "C1", attempt, revision: "abc", record: "item1" });
const decision = (attempt = 1) => ({
  kind: "decision",
  case: "C1",
  attempt,
  rule: "Current",
  note: "Viewer verified",
  expected: "Saved",
  source: "User this run",
  authorized: true,
  verified: true,
});
type Act = v.InferInput<typeof act>;
async function send(snapshot_id: string | undefined, steps: Act["steps"], more: Partial<Act> = {}) {
  const out = await client.execute(
    v.parse(act, { run_id: "trial", plan: batch(), snapshot_id, steps, ...more }),
  );
  if (!out.result) throw new Error(out.error);
  return out.result;
}
const idOf = (text = "") => text.match(/snapshot=(s\d+)/)?.[1];
async function open() {
  const reset = await client.execute({ reload_auth: true });
  const first = idOf(reset.text);
  expect(client.info()).toContain(`page=blank snapshot=${first}`);
  const goto = await send(first, [{ op: "goto", target: "/items" }], { plan: [decision(), batch()] });
  expect(goto.ok, goto.error ?? "").toBe(true);
  return { first, next: idOf(goto.snapshot), goto };
}
const add: Act["steps"] = [{ op: "click", target: "role:button:Add" }];
const added = () => hits.filter((path) => path === "/add").length;

test("one call plans and acts, and resending it never repeats the click, even after a restart", async () => {
  const { first, next } = await open();
  expect(readRun(db, "trial").map((e) => e.kind)).toEqual([
    "start",
    "decision",
    "batch",
    "began",
    "observation",
  ]);
  const clicked = await send(next, add, { snapshot: false });
  expect(clicked).toMatchObject({ ok: true, batch: expect.stringMatching(/^b\.[0-9a-f]{12}\.trial$/) });
  expect(clicked.snapshot).toBeUndefined();
  const saved = readRun(db, "trial");
  expect((await send(next, add)).error).toContain(`already ran ${clicked.batch}`);
  expect((await send(first, add)).error).toContain("already ran");
  await client.close();
  client = new Browser(workspace);
  await client.execute({ reload_auth: true });
  expect((await send(next, add)).error).toContain("already ran");
  expect((await send(undefined, add)).error).toContain("snapshot_id");
  expect(readRun(db, "trial")).toEqual(saved);
  expect(added()).toBe(1);
}, 30000);

test("a call that stopped after Began locks its record for every later snapshot_id", async () => {
  const { next } = await open();
  const plan = { data: batch(), turn: next ?? "" };
  expect(planBatch(db, workspace, "trial", plan).claim(["click"])).toBe(true);
  expect((await send(next, add)).error).toContain("already ran");
  const fresh = idOf((await client.execute(v.parse(snapshot, {}))).text);
  expect((await send(fresh, add)).error).toContain("Record locked");
  expect((await send(fresh, add, { plan: [decision(2), batch(2)] })).error).toContain("Record locked");
  expect(added()).toBe(0);
}, 30000);

test("checks leave a snapshot_id usable, and one changing call retires every ID issued before it", async () => {
  const { next } = await open();
  const visible: Act["steps"] = [{ op: "check", target: "role:button:Add", value: "visible" }];
  expect((await send(next, visible, { snapshot: false })).ok).toBe(true);
  const newer = idOf((await send(next, visible)).snapshot);
  expect(newer).not.toBe(next);
  const clicked = await send(newer, add);
  expect(clicked.ok, clicked.error ?? "").toBe(true);
  expect((await send(next, add)).error).toContain("newest reply");
  expect((await send("s1", add)).error).toContain("newest reply");
  expect(added()).toBe(1);
}, 30000);

test("a refusal before the first step saves nothing, and the corrected call reuses the same snapshot_id", async () => {
  const { next, goto } = await open();
  const saved = readRun(db, "trial");
  const ref = goto.snapshot?.match(/(e\d+) button Add/)?.[1];
  for (const [steps, reason] of [
    [[{ op: "click", target: "role:button:Missing" }], "Control not found"],
    [[{ op: "goto", target: "https://example.org/" }], "Navigation blocked"],
    [[{ op: "click", target: "e999" }], "Unlisted token"],
  ] as [Act["steps"], string][]) {
    const refused = await send(next, steps);
    expect(refused.error).toContain(reason);
    expect(refused.error).toContain("Nothing was sent or saved");
    expect(refused).toMatchObject({ ok: false, steps_completed: 0 });
  }
  expect((await send(next, add, { plan: batch(7) })).error).toContain("Match the active case and attempt");
  expect(readRun(db, "trial")).toEqual(saved);
  const corrected = await send(next, [{ op: "click", target: ref }]);
  expect(corrected.ok, corrected.error ?? "").toBe(true);
  expect(added()).toBe(1);
}, 40000);

const pause = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));
test("a refused call keeps activity that happened before it for the next batch", async () => {
  const { next } = await open();
  const clicked = await send(next, [{ op: "click", target: "role:button:Alert" }]);
  await pause(600);
  const id = idOf(clicked.snapshot);
  expect((await send(id, [{ op: "click", target: "role:button:Missing" }])).error).toContain("not found");
  const shown = await send(id, [{ op: "check", target: "role:button:Add", value: "visible" }]);
  expect(shown.ok, shown.error ?? "").toBe(true);
  expect(readRun(db, "trial").at(-1)).toMatchObject({ counts: { unassigned_dialog: 1 } });
}, 30000);

test("a refusal after a harmless 401 or inside a scope gives usable advice and keeps the snapshot_id", async () => {
  const { next } = await open();
  const clicked = await send(next, [{ op: "click", target: "role:button:Ping" }]);
  await pause(600);
  const id = idOf(clicked.snapshot);
  const refused = await send(id, add);
  expect(refused.error).toMatch(/HTTP 401.*Nothing was sent or saved/);
  expect(refused.error).not.toContain("Never replay");
  const saved = await send(id, add);
  expect(saved.ok, saved.error ?? "").toBe(true);
  const scope = saved.snapshot?.match(/(e\d+) region|(e\d+) generic/)?.[0].split(" ")[0];
  const scoped = await send(idOf(saved.snapshot), [{ op: "click", scope, target: "role:button:Missing" }]);
  expect(scoped.error).toMatch(/^Control .*Nothing was sent or saved/);
  expect(added()).toBe(1);
}, 40000);

test("an unsent final click on a protected page returns a Snapshot even after the page changed", async () => {
  const { next } = await open();
  const renamed = await send(next, [{ op: "click", target: "role:button:Rename" }]);
  const id = idOf(renamed.snapshot);
  const live = {
    route: "/items",
    account: ["#account", "Sandbox"],
    agency: ["#agency", "North"],
    role: ["#role", "Viewer"],
    ready: ["h1", "Items"],
  };
  const halted = await send(
    id,
    [
      { op: "check", target: "role:button:Add", value: "visible" },
      { op: "click", target: "role:button:Missing" },
    ],
    {
      plan: [
        { ...decision(2), live },
        { ...batch(2), snapshot_id: id },
      ],
      snapshot: false,
    },
  );
  expect(halted).toMatchObject({ halted: "unsent", steps_completed: 1 });
  expect(halted.error).toContain("Step 2 was not sent");
  expect(halted.snapshot).toContain("heading Other");
}, 40000);

test("a step stopped before it was sent returns a new snapshot_id and the same Attempt can still pass", async () => {
  const { next, goto } = await open();
  const old = goto.snapshot?.match(/(e\d+) button Old/)?.[1];
  const steps: Act["steps"] = [
    { op: "click", target: "role:button:Open" },
    { op: "click", target: "role:button:Save" },
    { op: "click", target: old },
    { op: "click", target: "role:button:Add" },
  ];
  // The third control is still listed when the call starts. The first click removes it.
  const halted = await send(next, steps, { snapshot: false });
  expect(halted).toMatchObject({ ok: false, halted: "unsent", steps_completed: 2 });
  expect(halted.error).toContain("Step 3 was not sent");
  const fresh = idOf(halted.snapshot);
  expect(fresh).not.toBe(next);
  expect(readRun(db, "trial").at(-1)).toMatchObject({ kind: "observation", error: "halted", completed: 2 });
  expect((await send(next, add)).error).toContain("already ran");
  const final = await send(fresh, [{ op: "check", target: "role:status:Saved", value: "visible" }]);
  expect(final.error).toContain("UI check");
  const shown = await send(
    idOf(final.snapshot),
    [{ op: "check", target: "css:#done", value: "text=Saved" }],
    {
      plan: [decision(2), batch(2)],
      screenshot: true,
    },
  );
  expect(shown.ok, shown.error ?? "").toBe(true);
  expect(hits.filter((path) => path === "/save")).toHaveLength(1);
  expect(added()).toBe(0);
}, 40000);

test("a sent step that fails keeps the record locked, while an unfinished wait only asks for a read", async () => {
  const { next } = await open();
  const waited = await send(next, [
    { op: "click", target: "role:button:Add" },
    { op: "wait", target: "role:button:Never" },
  ]);
  expect(waited).toMatchObject({ halted: "read", steps_completed: 1 });
  expect(readRun(db, "trial").at(-1)).toMatchObject({ error: "wait_timeout" });
  const id = idOf(waited.snapshot);
  expect((await send(id, add)).error).toContain("Use a new attempt");
  expect((await send(id, add, { plan: [decision(2), batch(2)] })).error).toContain("read-only attempt");
  const read = await send(id, [{ op: "check", target: "role:button:Covered", value: "visible" }], {
    plan: [decision(2), batch(2)],
  });
  expect(read.ok, read.error ?? "").toBe(true);
  const covered = await send(idOf(read.snapshot), [{ op: "click", target: "role:button:Covered" }], {
    plan: [decision(3), batch(3)],
  });
  expect(covered.ok).toBe(false);
  expect(covered.halted).toBeUndefined();
  expect(readRun(db, "trial").at(-1)).toMatchObject({ error: "execution" });
  expect((await send(idOf(covered.snapshot), add, { plan: [decision(4), batch(4)] })).error).toContain(
    "Record locked",
  );
  expect(added()).toBe(1);
}, 40000);

test("a halted round counts toward PASS only when a later round completes the case", async () => {
  const { next, goto } = await open();
  const old = goto.snapshot?.match(/(e\d+) button Old/)?.[1];
  const halted = await send(next, [
    { op: "click", target: "role:button:Open" },
    { op: "click", target: old },
  ]);
  expect(halted.halted).toBe("unsent");
  const saved = await send(
    idOf(halted.snapshot),
    [
      { op: "click", target: "role:button:Save" },
      { op: "check", target: "css:#done", value: "text=Saved" },
    ],
    { screenshot: true },
  );
  expect(saved.ok, saved.error ?? "").toBe(true);
  const assess = (id = "") =>
    record(
      db,
      "trial",
      {
        kind: "assessment",
        case: "C1",
        attempt: 1,
        batch: id,
        actual: "Saved",
        conclusion: "match",
        decisive: true,
      },
      { workspace },
    );
  expect(() => assess(halted.batch)).toThrow(/latest observation/);
  assess(saved.batch);
  expect(evaluateRun(db, "trial", workspace).results[0]?.verdict).toBe("PASS");
}, 40000);
