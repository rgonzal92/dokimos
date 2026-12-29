import { renameSync } from "node:fs";
import { join } from "node:path";
import { chromium } from "playwright-core";
import { parse } from "valibot";
import { expect, test } from "vitest";
import { execute } from "../src/browser/recorded.ts";
import { LivePage } from "../src/browser/session.ts";
import { loadConfig } from "../src/core/config.ts";
import { act } from "../src/core/models.ts";
import { connectMap } from "../src/store/db.ts";
import { prepareBatch, readRun, record } from "../src/store/report.ts";
import { browserPath } from "./browser-path.ts";
import { observeItems } from "./plan-observation.ts";
import { type Input, idOf, recordedRun } from "./run-client.ts";

const pages = ["/items"];
const goto: Input["steps"] = [{ op: "goto", target: "/items" }];
const blocked: Input["steps"] = [{ op: "goto", target: "https://elsewhere.example.test/items" }];
const evidence = { conditions: "Viewer", checkpoint: "Items", revision: "abc" };
function hunt(start = {}) {
  return recordedRun(
    (_, res) => void res.writeHead(200, { "content-type": "text/html" }).end("<h1>Items</h1>"),
    { pages, start: { command: "bug-hunt", ...start } },
  );
}

test("a saved Suggestion refuses a write before looking for its control and still accepts a read", async () => {
  const { db, workspace, decision, batch, reset, send, hits } = await hunt();
  const id = await reset();
  const plan = [decision(1, { ...evidence, rule: "Suggestion" }), batch()];
  const { batch: run_id } = record(db, "trial", plan, { workspace });
  const saved = readRun(db, "trial");
  const refused = await send(id, [{ op: "click", target: "role:button:Save" }], undefined, { run_id });
  expect(refused.error).toMatch(/Read-only.*No test step/);
  expect(refused.error).not.toContain("Nothing was sent or saved");
  const denied = await send(id, blocked, undefined, { run_id });
  expect(denied.error).toMatch(/Navigation blocked.*No test step.*saved/);
  expect(denied.error).not.toContain("Nothing was sent or saved");
  expect(hits).toEqual([]);
  expect(readRun(db, "trial")).toEqual(saved);
  const read = await send(id, goto, undefined, { run_id });
  expect(read).toMatchObject({ ok: true, batch: run_id });
  expect(hits).toEqual(pages);
  expect(
    readRun(db, "trial")
      .slice(saved.length)
      .map((e) => e.kind),
  ).toEqual(["began", "observation"]);
}, 30000);

const item = { id: "C1", intent: "CHECK BEHAVIOR", criteria: ["Shown"], pages, prerequisites: [] };
test("withdrawn proof returns the automation stop at the final claim and leaves the saved batch intact", async () => {
  const selected = ["A", "B", "proof", "C", "C1"];
  const { db, workspace, decision, batch, reset, send, hits } = await hunt({
    selected,
    cases: selected.map((id) => ({ ...item, id })),
  });
  const append = (data: unknown) => record(db, "trial", data, { workspace });
  const plan = (id: string) => [decision(1, { ...evidence, case: id }), { ...batch(), case: id, record: id }];
  function fault(id: string) {
    append(decision(1, { ...evidence, case: id }));
    append({
      kind: "fault",
      case: id,
      attempt: 1,
      category: "automation",
      cause: "renderer",
      basis: "Browser stopped",
      independent_evidence: "Browser log",
    });
  }
  fault("A");
  fault("B");
  const proof = append(plan("proof")).batch;
  const pending = prepareBatch(db, workspace, proof);
  expect(pending.claim(["check"])).toBe(true);
  observeItems(pending, workspace, "trial");
  append({
    kind: "assessment",
    case: "proof",
    attempt: 1,
    batch: proof,
    actual: "Shown",
    decisive: true,
    conclusion: "match",
  });
  fault("C");
  const { batch: run_id } = append(plan("C1"));
  const saved = readRun(db, "trial");
  const path = join(workspace, ".dokimos/runs/trial/proof.png");
  renameSync(path, `${path}.held`);
  const id = await reset();
  for (const refused of [await send(id, goto, undefined, { run_id }), await send(id, goto, plan("C1"))]) {
    expect(refused.error).toMatch(/automation faults.*Page.*report RUN/);
    expect(refused.error).not.toMatch(/send it again|Nothing was sent or saved/);
  }
  expect(hits).toEqual([]);
  expect(readRun(db, "trial")).toEqual(saved);
}, 30000);

test("a held hunt goal requires a confirmed intent, and a used snapshot never invites a replay", async () => {
  const { decision, batch, reset, send, hits, kinds, db } = await hunt({
    cases: [{ ...item, intent: "UNCONFIRMED" }],
  });
  const id = await reset();
  const plan = (extra = {}) => [decision(1, { ...evidence, ...extra }), batch()];
  const held = await send(id, goto, plan());
  expect(held.error).toMatch(/Case Intent.*confirmed_intent.*Nothing was sent or saved/);
  const confirmed = { confirmed_intent: "CHECK BEHAVIOR" };
  const malformed = await send(id, goto, plan({ ...confirmed, conditions: "pending" }));
  expect(malformed.error).toMatch(/conditions and checkpoint.*Nothing was sent or saved/);
  expect(kinds()).toEqual(["start"]);
  expect(hits).toEqual([]);
  const accepted = await send(id, goto, plan(confirmed));
  expect(accepted.ok, accepted.error ?? "").toBe(true);
  const saved = readRun(db, "trial");
  const stale = await send(id, goto, plan(confirmed));
  expect(stale.error).toContain(`already ran ${accepted.batch}`);
  expect(stale.error).toContain("Never replay");
  expect(stale.error).not.toMatch(/Nothing was sent or saved|send it again/);
  expect(readRun(db, "trial")).toEqual(saved);
  expect(hits).toEqual(pages);
}, 30000);

test("a refusal after a matching Start Check acknowledges the saved session without spending the plan", async () => {
  const { decision, batch, send, reset, hits, kinds } = await recordedRun(
    (_, res) => void res.writeHead(200, { "content-type": "text/html" }).end("<b id=role>Viewer</b>"),
    {
      pages,
      settings: '[start_check]\npath="/home"\nrole=["#role","Viewer"]\n',
      start: { command: "bug-hunt" },
    },
  );
  const id = await reset();
  const plan = [decision(1, evidence), batch()];
  const refused = await send(id, blocked, plan);
  expect(refused.start_check).toBe("matches");
  expect(refused.error).toMatch(/Navigation blocked.*No test step.*plan was not saved/);
  expect(refused.error).not.toContain("Nothing was sent or saved");
  expect(kinds()).toEqual(["start", "session"]);
  const accepted = await send(id, goto, plan);
  expect(accepted.ok, accepted.error ?? "").toBe(true);
  expect(hits).toEqual(["/home", "/items"]);
  expect(kinds()).toEqual(["start", "session", "decision", "batch", "began", "observation"]);
}, 30000);

const markers = {
  account: ["#who", "Tester"],
  agency: ["#agency", "North"],
  role: ["#role", "Viewer"],
  ready: ["h1", "Items"],
  identity: ["#identity", "Sample"],
  state: ["#state", "Ready"],
  release: ["#build", "abc"],
  route: "/items",
};
async function group(saved: boolean, partial: boolean) {
  const criteria = ["Status shown", "Details shown"];
  const cases = criteria.map((expected, index) => ({
    ...item,
    id: `C${index + 1}`,
    protected: true,
    criteria: [expected],
    prerequisites: ["Viewer"],
  }));
  const page = `<h1>Items</h1><b id=who>Tester</b><b id=agency>North</b><b id=role>Viewer</b><b id=build>abc</b>
    <table><tr><td id=identity>Sample</td><td id=state>Ready</td><td id=detail>Details</td></tr></table>`;
  const { decision, batch, reset, send, db, workspace } = await recordedRun(
    (_, res) => void res.writeHead(200, { "content-type": "text/html" }).end(page),
    { pages, start: { command: "bug-hunt", cases, criteria, selected: ["C1", "C2"] } },
  );
  const opened = await send(await reset(), goto, [decision(1, { rule: "Prerequisite" }), batch()]);
  const snapshot_id = idOf(opened.snapshot);
  const row = `${snapshot_id}:${opened.snapshot?.match(/(e\d+) row\b/)?.[1]}`;
  expect(row, opened.snapshot).toMatch(/^s\d+:e\d+$/);
  const append = (data: unknown) => record(db, "trial", data, { workspace });
  append(decision(2, { ...evidence, expected: criteria[0], checkpoint: criteria[0], live: markers }));
  const items = cases.map((c, i) => ({
    case: c.id,
    attempt: i ? 1 : 2,
    expected: c.criteria[0],
    authorized: true,
    independent: true,
    target: i ? (partial ? "css:td" : "css:#detail") : "css:#state",
    value: "visible",
  }));
  const plan = {
    kind: "checks",
    batch: { case: "C1", attempt: 2, record: "item1", revision: "abc", row, snapshot_id },
    items,
  };
  const run_id = saved ? append(plan).batch : "trial";
  const steps = items.map(({ target, value }) => ({ op: "check" as const, target, value, scope: row }));
  const act = (steps: Input["steps"]) =>
    send(snapshot_id, steps, saved ? undefined : plan, { run_id, screenshot: true });
  return { act, steps, journal: () => readRun(db, "trial") };
}

test.each([
  { saved: true, partial: false },
  { saved: false, partial: false },
  { saved: false, partial: true },
])(
  "a group checks the last binding before the first read and preserves receipts (saved $saved, partial $partial)",
  async ({ saved, partial }) => {
    const { act, steps, journal } = await group(saved, partial);
    const before = journal();
    const invalid = steps.map((s, i) => (i ? { ...s, value: "hidden" } : s));
    const denied = await act(invalid);
    expect(denied.error).toContain("Match each authorized check exactly");
    expect(denied.error).toContain(saved ? "batch remains saved" : "Nothing was sent or saved");
    expect(journal()).toEqual(before);
    const result = await act(steps);
    const receipts = journal()
      .slice(before.length)
      .filter((e) => e.kind === "observation");
    expect(receipts, result.error ?? "").toMatchObject([
      { began: { binding: { case: "C1" }, ops: ["check"] }, completed: 1, error: null },
      {
        began: { binding: { case: "C2" }, ops: ["check"] },
        completed: partial ? 0 : 1,
        error: partial ? "preflight" : null,
      },
    ]);
    expect(result.ok).toBe(!partial);
    if (partial) {
      expect(result.error).toMatch(/several elements.*Never replay/);
      expect(result.error).not.toContain("Nothing was sent or saved");
      const saved = journal();
      const repeated = await act(steps);
      expect(repeated.error).toMatch(/Never replay/);
      expect(repeated.error).not.toContain("Nothing was sent or saved");
      expect(journal()).toEqual(saved);
    }
  },
  30000,
);

test.each(["disconnect", "exception"])(
  "an unexpected %s before the claim locks the record instead of inviting replay",
  async (failure) => {
    const { decision, batch, workspace, db, hits } = await hunt();
    const browser = await chromium.launch({ executablePath: browserPath, headless: false });
    const map = connectMap(join(workspace, ".dokimos/map.db"));
    const cfg = loadConfig(join(workspace, ".dokimos/config.toml"));
    const live = new LivePage(await browser.newPage(), cfg, map, () => 1, workspace, {
      active() {
        if (failure === "disconnect") return false;
        throw new Error("private details");
      },
    });
    try {
      live.boot();
      const plan = [decision(1, evidence), batch()];
      const cmd = parse(act, { run_id: "trial", snapshot_id: live.newest, steps: goto, plan });
      const { result } = await execute(live, cmd, workspace);
      expect(result?.error).toContain("Never replay");
      expect(result?.error).not.toMatch(/private|Nothing was sent or saved/);
      expect(hits).toEqual([]);
      expect(readRun(db, "trial").slice(-2)).toMatchObject([
        { kind: "began" },
        { kind: "observation", error: "execution", completed: 0 },
      ]);
      expect(() => record(db, "trial", [decision(2, evidence), batch(2)], { workspace })).toThrow(
        /Record locked/,
      );
    } finally {
      await live.close();
      await browser.close();
      map.close();
    }
  },
  30000,
);
