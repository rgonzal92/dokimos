import { renameSync } from "node:fs";
import { join } from "node:path";
import { chromium } from "playwright-core";
import { parse } from "valibot";
import { expect, onTestFinished, test } from "vitest";
import { execute } from "../src/browser/recorded.ts";
import { LivePage } from "../src/browser/session.ts";
import { loadConfig } from "../src/core/config.ts";
import { act, snapshot } from "../src/core/models.ts";
import { connectMap } from "../src/store/db.ts";
import { nextCheck, prepareBatch, readRun, record } from "../src/store/report.ts";
import { Server } from "../src/surface/mcp.ts";
import { browserPath } from "./browser-path.ts";
import { itemsResult, observeItems } from "./plan-observation.ts";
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
  const missing = await send(id, goto, plan({ confirmed_intent: "VERIFY FIX" }));
  expect(missing.error).toMatch(/VERIFY FIX.*Deployment Evidence.*Nothing was sent or saved/);
  const confirmed = { confirmed_intent: "CHECK BEHAVIOR" };
  const malformed = await send(id, goto, plan({ ...confirmed, conditions: "pending" }));
  expect(malformed.error).toMatch(/conditions and checkpoint.*Nothing was sent or saved/);
  expect(kinds()).toEqual(["start"]);
  expect(hits).toEqual([]);
  const accepted = await send(id, goto, plan(confirmed));
  expect(accepted.ok, accepted.error ?? "").toBe(true);
  const saved = readRun(db, "trial");
  const stale = await send(id, goto, plan(confirmed));
  expect(stale.error).toMatch(/already ran.*report RUN.*Never replay/);
  expect(stale.error).not.toMatch(/trial|Nothing was sent or saved|send it again/);
  expect(saved.filter((e) => e.kind === "batch")).toMatchObject([{ batch: accepted.batch, turn: id }]);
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
  context: { scope: ["#agency", "North"] },
  role: ["#role", "Viewer"],
  ready: ["h1", "Items"],
  identity: ["#identity", "Sample"],
  state: ["#state", "Ready"],
  release: ["#build", "abc"],
  route: "/items",
};
const page = `<h1>Items</h1><b id=who>Tester</b><b id=agency>North</b><b id=role>Viewer</b><b id=build>abc</b>
  <b id=cycle>2</b><table><tr><td id=identity>Sample</td><td id=state>Ready</td><td id=detail>Details</td></tr></table>`;
function rowTrial(start: object) {
  return recordedRun((_, res) => void res.writeHead(200, { "content-type": "text/html" }).end(page), {
    pages,
    start: { command: "bug-hunt", ...start },
  });
}
type Scenario = "deadline" | "activity" | "safety" | "mismatch" | "threshold";
async function group(saved: boolean, partial: boolean, stop?: Scenario) {
  const criteria = ["Status shown", "Details shown"];
  const cases = criteria.map((expected, index) => ({
    ...item,
    id: `C${index + 1}`,
    protected: true,
    criteria: [expected],
    prerequisites: ["Viewer"],
  }));
  const { decision, batch, reset, send, db, workspace } = await rowTrial({
    cases,
    criteria,
    selected: ["C1", "C2"],
  });
  const compact = stop ? await compactTrial(workspace, stop) : undefined;
  const opened =
    compact ?? (await send(await reset(), goto, [decision(1, { rule: "Prerequisite" }), batch()]));
  const attempt = compact ? 1 : 2;
  const snapshot_id = idOf(opened.snapshot);
  const row = `${snapshot_id}:${opened.snapshot?.match(/(e\d+) row\b/)?.[1]}`;
  expect(row, opened.snapshot).toMatch(/^s\d+:e\d+$/);
  const append = (data: unknown) => record(db, "trial", data, { workspace });
  append(decision(attempt, { ...evidence, expected: criteria[0], checkpoint: criteria[0], live: markers }));
  const items = cases.map((c, i) => ({
    case: c.id,
    attempt: i ? 1 : attempt,
    expected: c.criteria[0],
    authorized: true,
    independent: true,
    target: i ? (partial ? "css:td" : "css:#detail") : "css:#state",
    value: stop === "mismatch" && !i ? "hidden" : "visible",
  }));
  const plan = {
    kind: "checks",
    batch: { case: "C1", attempt, record: "item1", revision: "abc", row, snapshot_id },
    items,
  };
  const run_id = saved ? append(plan).batch : "trial";
  const steps = items.map(({ target, value }) => ({ op: "check" as const, target, value, scope: row }));
  const act = (steps: Input["steps"]) =>
    send(snapshot_id, steps, saved ? undefined : plan, { run_id, screenshot: true });
  const input = {
    run_id,
    steps,
    plan: saved ? undefined : plan,
    snapshot_id,
    screenshot: true,
    snapshot: false,
  };
  return { act, steps, journal: () => readRun(db, "trial"), compact, input };
}

async function compactTrial(workspace: string, stop: Scenario) {
  const browser = await chromium.launch({ executablePath: browserPath, headless: false });
  const map = connectMap(join(workspace, ".dokimos/map.db"));
  const cfg = loadConfig(join(workspace, ".dokimos/config.toml"));
  const tab = await browser.newPage();
  await tab.goto(new URL("/items", cfg.app.base_url).href);
  let id = 0,
    time = 100;
  const live = new LivePage(tab, cfg, map, () => ++id, workspace);
  const server = new Server(workspace, {
    browser: {
      execute(cmd) {
        if (!("steps" in cmd)) throw new Error("Expected browser_act");
        return execute(live, cmd, workspace, () => {
          if (stop === "deadline") time += 30000;
          return time;
        });
      },
      info: () => "",
      close: () => live.close(),
    },
  });
  onTestFinished(async () => {
    await server.close();
    await browser.close();
    map.close();
  });
  const opened = await live.execute(parse(snapshot, {}));
  if (stop === "activity") await tab.evaluate(() => console.error("background error"));
  if (stop === "safety") await tab.goto(new URL("/login", cfg.app.base_url).href);
  async function call(input: Input) {
    const params = { name: "browser_act", arguments: input };
    const reply = await server.reply(JSON.stringify({ jsonrpc: "2.0", id: 1, method: "tools/call", params }));
    const result = reply?.result as { isError: boolean; content: [{ text: string }] };
    return { failed: result.isError, body: JSON.parse(result.content[0].text) };
  }
  return { snapshot: opened.text, call };
}

test.each([
  { saved: true, stop: "deadline" },
  { saved: false, stop: "deadline" },
  { saved: false, stop: "activity" },
  { saved: true, stop: "safety" },
  { saved: false, stop: "safety" },
] as const)(
  "the compact reply shows a partial group after $stop (saved $saved)",
  async ({ saved, stop }) => {
    const { compact, input, journal } = await group(saved, false, stop);
    if (!compact) throw new Error("Missing browser");
    const before = journal();
    const { failed, body } = await compact.call(input);
    expect(failed, JSON.stringify(body)).toBe(true);
    expect(body.unattempted).toEqual(["C2"]);
    expect(body.error).toMatch(/Never replay/);
    const outcome = stop === "safety" ? { completed: 0, error: "safety" } : { completed: 1, error: null };
    expect(body.checks).toMatchObject([{ case: "C1", batch: body.batch, ...outcome }]);
    const changes = journal().slice(before.length);
    expect(changes.filter((e) => e.kind === "observation")).toMatchObject([
      { began: { binding: { batch: body.batch } }, ...outcome },
    ]);
    if (stop === "safety") {
      expect(changes.at(-1)).toMatchObject({ kind: "fault", category: "safety" });
      expect(body.auth_expired).toBe(true);
    } else expect(changes.at(-1)?.kind).toBe("observation");
    const stopped = journal();
    const repeated = await compact.call(input);
    expect(repeated.body.error).toMatch(/Never replay/);
    if (saved) expect(repeated.body.error).toContain("No active batch");
    expect(repeated.body.error).not.toMatch(/Nothing was sent or saved|No test step was sent/);
    expect(journal()).toEqual(stopped);
  },
  30000,
);

test("the compact reply retains a first mismatch followed by a successful independent check", async () => {
  const { compact, input } = await group(false, false, "mismatch");
  if (!compact) throw new Error("Missing browser");
  const { failed, body } = await compact.call(input);
  expect(body.checks).toMatchObject([
    { case: "C1", completed: 0, error: "check_failed" },
    { case: "C2", completed: 1, error: null, batch: body.batch },
  ]);
  expect(body.unattempted).toBeUndefined();
  expect(failed).toBe(false);
}, 30000);

test.each(["threshold", "mismatch", "deadline"] as const)(
  "intermittent samples distinguish a %s stop from a skipped check",
  async (stop) => {
    const { db, workspace, decision, batch } = await rowTrial({ cases: [{ ...item, intent: "REPRODUCE" }] });
    const compact = await compactTrial(workspace, stop);
    const snapshot_id = idOf(compact.snapshot);
    const live = { ...markers, state: undefined, identity: undefined };
    const target = "css:#state",
      value = stop === "mismatch" ? "hidden" : "visible";
    const intermittent = {
      frequency: "1/2",
      trigger: "Refresh",
      impact: "Wrong status",
      independence: "New item",
      threshold: 2,
      rationale: "Two samples",
      generation: ["#cycle", stop === "threshold" ? "1" : "2"],
      revision: "#build",
      target,
      value,
    };
    const plan = [decision(1, { ...evidence, live, intermittent }), { ...batch(), snapshot_id }];
    const run_id = record(db, "trial", plan, { workspace }).batch;
    const cmd = parse(act, {
      run_id,
      steps: [{ op: "check", target, value }],
      snapshot_id,
      screenshot: true,
    });
    if (stop === "threshold") {
      const prior = prepareBatch(db, workspace, run_id);
      expect(prior.claim(["check"], cmd)).toBe(true);
      prior.observe(itemsResult("first.png", "/items"), { generation: 1, live_checked: true });
      const next = nextCheck(db, workspace, run_id);
      if (!next) throw new Error("Missing sample");
      cmd.run_id = next.batch.batch;
    }
    const before = readRun(db, "trial");
    const denied = await compact.call({ ...cmd, steps: [{ op: "check", target: "css:#detail", value }] });
    expect(denied.body.error).toMatch(/exact independent check.*batch remains saved/);
    expect(readRun(db, "trial")).toEqual(before);
    const { failed, body } = await compact.call(cmd);
    expect(body.checks).toMatchObject([
      { batch: cmd.run_id, error: stop === "mismatch" ? "check_failed" : null },
    ]);
    expect(body.unattempted).toEqual(stop === "deadline" ? ["Attempt 2"] : undefined);
    expect(failed).toBe(stop !== "threshold");
    if (stop === "mismatch") expect(body.check_failed).toBe(true);
  },
  30000,
);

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
    expect(result.unattempted).toBeUndefined();
    expect(result.checks).toMatchObject([
      { case: "C1", completed: 1, error: null },
      { case: "C2", completed: partial ? 0 : 1, error: partial ? "preflight" : null, batch: result.batch },
    ]);
    if (partial) {
      expect(result.error).toMatch(/several elements.*Never replay/);
      expect(result.error).not.toContain("Nothing was sent or saved");
    }
    const prior = journal();
    const repeated = await act(steps);
    expect(repeated.error).toMatch(/Never replay/);
    expect(repeated.error).not.toContain("Nothing was sent or saved");
    expect(journal()).toEqual(prior);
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
