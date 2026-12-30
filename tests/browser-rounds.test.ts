import { once } from "node:events";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import * as v from "valibot";
import { afterAll, beforeAll, beforeEach, describe, expect, test } from "vitest";
import { Browser } from "../src/browser/hosts/index.ts";
import { loadConfig } from "../src/core/config.ts";
import { personalStorage } from "../src/core/files.ts";
import { act, snapshot } from "../src/core/models.ts";
import { readPng } from "../src/core/png.ts";
import { connectLedger, connectMap } from "../src/store/db.ts";
import { getLocator, pageId, pageWriter } from "../src/store/navigation.ts";
import { evaluateRun, finishRun, planBatch, readRun, record, startRun } from "../src/store/report.ts";
import { browserPath } from "./browser-path.ts";
import { profileId } from "./browser-profile.ts";

const fields = ["Town", "Colour", "Street", "House", "Item"];
const form = fields.map((name) => `<input data-testid="${name}" aria-label="${name}">`).join("");
const html = `<!doctype html><title>Items</title><link rel=icon href="data:,"><h1>Items</h1>
<button onclick="fetch('/add',{method:'POST'})">Add</button>
<button onclick="panel.hidden=false;old.remove()">Open</button><button id=old>Old</button>
<section id=panel hidden><button onclick="fetch('/save',{method:'POST'}).then(()=>{done.textContent='Saved'})">Save</button></section>
<p id=done role=status>Draft</p><i id=account>Sandbox</i><i id=agency>North</i><i id=role>Viewer</i>
<button onclick="setTimeout(()=>alert('late'),300)">Alert</button>
<button onclick="setTimeout(()=>fetch('/denied'),300)">Ping</button>
<button onclick="setTimeout(()=>{document.querySelector('h1').textContent='Other'},1500)">Rename</button>
<button onclick="if(confirm('Delete 3 orders?'))fetch('/delete',{method:'POST'}).then(()=>{done.textContent='Deleted'})">Delete</button>
<button onclick="window.open('/help')">Help</button><select id=pick><option>One</option></select><input id=late style="display:none">
<div style="position:relative;width:90px"><button id=shy>Shy</button><div id=veil hidden style="position:absolute;inset:0;background:#fff"></div></div>
<script>document.addEventListener("mousemove",(e)=>{if(e.target.id==="shy")veil.hidden=false})</script>
<button onclick="setInterval(()=>{if(confirm('Erase?'))fetch('/erase',{method:'POST'})},90)">Storm</button>
<button onmousedown="for(const t=Date.now();Date.now()-t<6000;);">Freeze</button>
<button onclick="setTimeout(()=>{if(confirm('Erase?'))fetch('/erase',{method:'POST'})},1500)">Later</button><div style="position:relative"><button>Covered</button>
<div style="position:absolute;inset:0;background:#fff"></div></div>${form}
<button onclick="done.textContent='Review'; message.hidden=false; document.querySelector('[data-testid=Town]').setAttribute('aria-invalid','true');this.disabled=true">Validate</button>
<button onclick="history.pushState(null,'','?item=private')">Next</button>
<button onclick="records.hidden=false">Show</button><ul id=records hidden><li><button onclick="this.textContent='Second'">First</button></li></ul>
<div role=alert id=message hidden>Required</div>
<button onclick="console.error('failed')">Fail</button>
<button onmousemove="this.textContent='Archive';fetch('/approach')" onclick="fetch('/wrong')">Review</button>
<button onclick="modal.showModal()">Inspect</button><dialog id=modal>Inspect item</dialog>`;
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
  pageWriter(map)("/items");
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
  const stale = await send(next, add);
  expect(stale.error).toMatch(/already ran.*report RUN.*Never replay/);
  expect(stale.error).not.toMatch(/trial|Nothing was sent or saved/);
  expect(saved.filter((e) => e.kind === "batch" && e.turn === next)).toMatchObject([
    { batch: clicked.batch },
  ]);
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
  expect(shown.dialogs?.[0]).toContain("between calls alert dismissed: late");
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

const erase = (dialog?: string): Act["steps"] => [{ op: "click", target: "role:button:Delete", dialog }];
const deleted = () => hits.filter((path) => path === "/delete").length;
async function confirmDeletion(next: string | undefined) {
  const gone = await send(
    next,
    [...erase("accept=delete 3"), { op: "check", target: "css:#done", value: "text=Deleted" }],
    { plan: [decision(2), batch(2)], screenshot: true },
  );
  expect(gone.ok, gone.error ?? "").toBe(true);
  expect(gone.dialogs?.[0]).toContain("confirm accepted: Delete 3 orders?");
  expect(deleted()).toBe(1);
  expect(readRun(db, "trial").at(-1)).toMatchObject({
    dialogs: gone.dialogs,
    counts: { dialog_expected: 1 },
  });
  record(
    db,
    "trial",
    {
      kind: "assessment",
      case: "C1",
      attempt: 2,
      batch: gone.batch,
      actual: "Deleted",
      conclusion: "match",
      decisive: true,
    },
    { workspace },
  );
  return evaluateRun(db, "trial", workspace);
}
test("only a matching step can accept a confirmation and support PASS", async () => {
  const { next } = await open();
  for (const rule of ["Prerequisite", "Suggestion"]) {
    const plan = [
      { ...decision(2), rule, conditions: "Viewer", checkpoint: "Items", revision: "abc" },
      batch(2),
    ];
    const refused = await send(next, [{ op: "goto", target: "/items", dialog: "accept" }], { plan });
    expect(refused.error, rule).toMatch(/allows no accepted dialog.*Nothing was sent or saved/);
  }
  const result = await confirmDeletion(next);
  expect(result.results[0]?.verdict).toBe("PASS");
  expect([...result.review.pending]).toEqual([]);
}, 30000);
test("an approved confirmation leaves an earlier unexpected dialog open", async () => {
  const { next } = await open();
  const plain = await send(next, erase());
  expect(plain).toMatchObject({ ok: true, evidence: { dialog: 1 } });
  expect(deleted()).toBe(0);
  const result = await confirmDeletion(idOf(plain.snapshot));
  expect(result.results[0]?.verdict).toBe("BLOCKED");
  expect([...result.review.pending]).toEqual([`dialog in ${plain.batch}`]);
}, 30000);
test("unexpected wording is dismissed and locks the record, and no answer is left for a later box", async () => {
  const { next } = await open();
  const wrong = await send(next, [
    { op: "click", target: "role:button:Delete", save_as: "remove", dialog: "accept=archive" },
  ]);
  const map = connectMap(join(workspace, ".dokimos/map.db"));
  try {
    expect(getLocator(map, pageId(map, "/items"), "remove")).toBeUndefined();
  } finally {
    map.close();
  }
  expect(wrong.error).toContain("did not contain the expected text");
  expect(readRun(db, "trial").at(-1)).toMatchObject({ error: "execution", counts: { dialog: 1 } });
  expect(deleted()).toBe(0);
  const id = idOf(wrong.snapshot);
  expect((await send(id, add, { plan: [decision(2), batch(2)] })).error).toContain("Record locked");
  const other = { ...batch(2), record: "item2" };
  const missed = await send(id, [{ op: "click", target: "role:button:Alert", dialog: "accept" }], {
    plan: [decision(2), other],
  });
  expect(missed.evidence).toMatchObject({ dialog_expected: 1 });
  const none = await send(
    idOf(missed.snapshot),
    [{ op: "click", target: "role:button:Add", dialog: "accept" }],
    { plan: other },
  );
  expect(none).toMatchObject({ ok: true, evidence: { dialog_missing: 1 } });
}, 40000);
test.each<[string, Act["steps"][number]]>([
  ["missing", { op: "click", target: "role:button:Missing", dialog: "accept" }],
  ["covered", { op: "click", target: "role:button:Covered", dialog: "accept" }],
  ["covered once the mouse arrives", { op: "click", target: "role:button:Shy", dialog: "accept" }],
  ["not shown", { op: "fill", target: "css:#late", value: "A", dialog: "accept" }],
  ["lacking its option", { op: "select", target: "css:#pick", value: "Two", dialog: "accept" }],
])(
  "a box from an earlier step is never accepted while the next control is %s",
  async (_, waiting) => {
    const { next } = await open();
    const halted = await send(next, [{ op: "click", target: "role:button:Later" }, waiting]);
    expect(halted).toMatchObject({ ok: false, steps_completed: 1, evidence: { dialog: 1 } });
    expect(halted.dialogs?.[0]).toContain("confirm dismissed: Erase?");
    expect(hits).not.toContain("/erase");
  },
  30000,
);
test("a list that never gets its option accepts none of many unrelated boxes", async () => {
  const { next } = await open();
  await send(next, [
    { op: "click", target: "role:button:Storm" },
    { op: "select", target: "css:#pick", value: "Two", dialog: "accept" },
  ]);
  const { counts } = readRun(db, "trial").at(-1) as { counts: Record<string, number> };
  expect(counts.dialog).toBeGreaterThan(10);
  expect(counts).not.toHaveProperty("dialog_expected");
  expect(hits).not.toContain("/erase");
}, 40000);
test("no dialog can be accepted outside a run", async () => {
  const { next } = await open();
  finishRun(db, "trial");
  const steps = erase("accept");
  const out = await client.execute(v.parse(act, { steps, snapshot_id: next }));
  expect(out.result?.error).toContain("needs a run and a Current decision");
  expect(deleted()).toBe(0);
}, 30000);
test("a tab the page opens leaves its picture and address, and the round continues", async () => {
  const { next } = await open();
  const helped = await send(next, [
    { op: "click", target: "role:button:Help" },
    { op: "check", target: "role:button:Add", value: "visible" },
  ]);
  expect(helped).toMatchObject({ ok: true, steps_completed: 2, evidence: { tab_closed: 1 } });
  const picture = helped.tabs?.[0]?.match(/tab \/help 200 (\.dokimos\/runs\/trial\/tab-[\w-]+\.png)/)?.[1];
  expect(readPng(join(workspace, picture ?? "")).length).toBeGreaterThan(100);
  expect(readRun(db, "trial").at(-1)).toMatchObject({ tabs: helped.tabs });
}, 30000);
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
  expect(covered).toMatchObject({ halted: "unsent", steps_completed: 0 });
  expect(covered.error).toContain("Another element covers this control. Step 1 was not sent.");
  const frozen = await send(idOf(covered.snapshot), [{ op: "click", target: "role:button:Freeze" }], {
    plan: batch(3),
  });
  expect(frozen.ok).toBe(false);
  expect(frozen.halted).toBeUndefined();
  expect(readRun(db, "trial").at(-1)).toMatchObject({ error: "execution" });
  const later = idOf((await client.execute(v.parse(snapshot, {}))).text);
  expect((await send(later, add, { plan: [decision(4), batch(4)] })).error).toContain("Record locked");
  expect(added()).toBe(1);
}, 40000);

test.each([false, true])(
  "a changed button after pointer movement preserves prior progress and locks replay (burst %s)",
  async (burst) => {
    const { next } = await open();
    const steps: Act["steps"] = [
      ...add,
      { op: "click", target: "role:button:Review", save_as: "review" },
      ...add,
    ];
    const stopped = await send(next, steps, { burst });
    expect(stopped).toMatchObject({ ok: false, steps_completed: 1, cache: [] });
    expect(stopped.halted).toBeUndefined();
    expect(stopped.error).toContain("Never replay");
    expect(hits).toContain("/approach");
    expect(hits).not.toContain("/wrong");
    const saved = readRun(db, "trial");
    expect(saved.slice(-3)).toMatchObject([
      { kind: "batch" },
      { kind: "began" },
      { kind: "observation", error: "execution", completed: 1 },
    ]);
    expect((await send(next, steps)).error).toContain("already ran");
    expect(readRun(db, "trial")).toEqual(saved);
    expect((await send(idOf(stopped.snapshot), add, { plan: [decision(2), batch(2)] })).error).toContain(
      "Record locked",
    );
    expect(added()).toBe(1);
  },
  30000,
);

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

describe("compact candidate", () => {
  beforeAll(() => {
    const previous = process.env.DOKIMOS_COMPACT;
    process.env.DOKIMOS_COMPACT = "1";
    return () => {
      if (previous === undefined) delete process.env.DOKIMOS_COMPACT;
      else process.env.DOKIMOS_COMPACT = previous;
    };
  });
  test("recorded replies retire old IDs and list only changed controls before Cursor retrieval", async () => {
    const { next, goto } = await open();
    const target = goto.snapshot?.match(/(e\d+) button Add/)?.[1];
    expect(target).toBeTruthy();
    const clicked = await send(next, [{ op: "click", target: "role:button:Open" }]);
    const text = clicked.snapshot ?? "";
    expect(text, clicked.error ?? "").toContain("Partial");
    expect(text).toContain("Removed: button Old");
    expect(text).toContain("button Save");
    expect(text).not.toContain("button Add");
    const id = idOf(text);
    expect(id).not.toBe(next);
    expect((await send(next, add)).error).toContain("already ran");
    expect((await send(id, [{ op: "click", target }])).error).toContain("Unlisted");
    const cursor = text.match(/next=(s\d+:0)/)?.[1];
    expect(cursor).toBeTruthy();
    const full = await client.execute(v.parse(snapshot, { cursor }));
    expect(idOf(full.text)).toBe(id);
    expect(full.text).toContain("button Add");
    const clickedAgain = await send(id, [{ op: "click", target }], { snapshot: true });
    expect(clickedAgain.snapshot).toContain("button Add");
    expect((await client.execute(v.parse(snapshot, { cursor }))).error).toContain("Invalid cursor");
    expect(added()).toBe(1);
  }, 30000);

  test.each(["batch", "refs", "names"])(
    "recorded form entry with %s",
    async (mode) => {
      let {
        goto: { snapshot: text },
      } = await open();
      if (mode === "names") {
        const saved = await send(
          idOf(text),
          fields.map((name) => ({ op: "wait", target: `testid:${name}`, save_as: name })),
        );
        expect(saved.ok, saved.error ?? "").toBe(true);
        text = saved.snapshot;
      }
      const pending: Act["steps"] = [];
      let calls = 0;
      for (const name of fields) {
        const target = mode === "names" ? name : text?.match(new RegExp(`(e\\d+) textbox ${name}`))?.[1];
        expect(target, text).toBeTruthy();
        pending.push({ op: "fill", target, value: "Synthetic" });
        if (mode === "batch" && pending.length < 5) continue;
        const result = await send(idOf(text), pending.splice(0));
        expect(result.ok, result.error ?? "").toBe(true);
        text = result.snapshot;
        expect(text).toContain("Partial");
        expect(text).not.toMatch(/Synthetic|textbox Item/);
        if (mode === "refs" && name !== fields.at(-1)) {
          const cursor = text?.match(/next=(s\d+:0)/)?.[1];
          expect(cursor).toBeTruthy();
          text = (await client.execute(v.parse(snapshot, { cursor }))).text;
          expect(text).not.toContain("Synthetic");
          calls++;
        }
      }
      expect(calls).toBe(mode === "refs" ? 4 : 0);
    },
    30000,
  );

  test.each(["Fail", "Delete"])(
    "an unexpected browser signal from %s returns the full view",
    async (name) => {
      const { next } = await open();
      const result = await send(next, [{ op: "click", target: `role:button:${name}` }]);
      if (name === "Fail") expect(result.errors_observed.length).toBeGreaterThan(0);
      else expect(result.dialogs).toHaveLength(1);
      expect(result.snapshot).toContain("button Add");
      expect(result.snapshot).not.toContain("Partial changes");
    },
    30000,
  );

  test("same-document navigation and changed record controls require a full view", async () => {
    const { next } = await open();
    const moved = await send(next, [{ op: "click", target: "role:button:Next" }]);
    expect(moved.snapshot).toContain("button Add");
    expect(moved.current_url).not.toContain("private");
    const shown = await send(idOf(moved.snapshot), [{ op: "click", target: "role:button:Show" }]);
    const target = shown.snapshot?.match(/(e\d+) button First/)?.[1];
    expect(target).toBeTruthy();
    const changed = await send(idOf(shown.snapshot), [{ op: "click", target }]);
    expect(changed.snapshot).toContain("button Second");
    expect(changed.snapshot).toContain("button Add");
  }, 30000);

  test("replies carry visible feedback and fall back to the full view when a dialog opens", async () => {
    const { next } = await open();
    const updated = await send(next, [{ op: "click", target: "role:button:Validate" }]);
    expect(updated.snapshot).toContain("Partial");
    expect(updated.snapshot).toContain("Required");
    expect(updated.snapshot).toContain("Review");
    expect(updated.snapshot).toContain("textbox Town [invalid=True]");
    expect(updated.snapshot).toContain("button Validate [disabled=True]");
    const modal = await send(idOf(updated.snapshot), [{ op: "click", target: "role:button:Inspect" }]);
    expect(modal.snapshot).toContain("Inspect item");
    expect(modal.snapshot).toContain("button Add");
  }, 30000);
});
