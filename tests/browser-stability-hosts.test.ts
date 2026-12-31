import { once } from "node:events";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { createServer, type ServerResponse } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import * as v from "valibot";
import { expect, onTestFinished, test } from "vitest";
import { Browser, control } from "../src/browser/hosts/index.ts";
import { loadConfig } from "../src/core/config.ts";
import { personalStorage, trustWorkspace } from "../src/core/files.ts";
import { act, snapshot } from "../src/core/models.ts";
import { stabilityResult } from "../src/core/stability.ts";
import { connectLedger } from "../src/store/db.ts";
import { evaluateRun, finishRun, prepareBatch, readRun, record, startRun } from "../src/store/report.ts";
import { browserPath } from "./browser-path.ts";
import { profileId } from "./browser-profile.ts";

const html = `<!doctype html><link rel=icon href="data:,">
<style>
body { margin:0; height:230vh; overflow-anchor:none }
button,input { position:fixed; top:10px; z-index:1 }
main { position:relative; height:70vh; margin-top:120px; background:navy; color:white }
</style>
<input style="left: 200px;" aria-label="Note" value="fixture-private"><button>Ready</button><button style="left:100px">Inspect</button>
<main id="customer1942" role="region">Private client details</main>
<script>
(()=>{
 const input=document.querySelector("input");
 input.focus();scrollTo(0,50);
 let listeners=0,baseline;
 for(const [method,delta] of [["addEventListener",1],["removeEventListener",-1]]){
   const fn=window[method];
   window[method]=function(...args){ listeners+=delta;return fn.apply(this,args); };
 }
 window.addEventListener("resize",()=>{});
 const observer=window.PerformanceObserver;
 const keys=()=>Object.getOwnPropertyNames(window).sort().join(" ");
 let moved=false;
 Object.defineProperty(document.querySelector("button"),"innerText",{get(){
   if(!moved){
     moved=true;
     requestAnimationFrame(()=>{
       document.styleSheets[0].insertRule("main {top:30vh}");
       const deadline=performance.now()+640;
       while(performance.now()<deadline){}
     });
   }
   return "Ready";
 }});
 window.inspectState=()=>Object.entries({
   focus:document.activeElement===input,
   privateField:input.value==="fixture-private",
   scroll:scrollX===0 && scrollY===50,
   globals:keys()===names && window.PerformanceObserver===observer,
   listeners:listeners===(baseline??=listeners),
   dom:document.documentElement.outerHTML===dom,
   offline:performance.getEntriesByType("resource").length===0
 }).filter(([,ok])=>!ok).map(([field])=>field);
 Object.defineProperty(document.querySelectorAll("button")[1],"innerText",{get(){
   return window.inspectState().join(" ") || "Unchanged";
 }});
 const names=keys(),dom=document.documentElement.outerHTML;
})();
</script>`;

async function serve(body: string, pressed?: (response: ServerResponse) => void) {
  const requests: string[] = [];
  const server = createServer((req, res) => {
    requests.push(req.url ?? "");
    if (req.url === "/pressed" && pressed) return pressed(res);
    res.writeHead(200, { "content-type": "text/html" }).end(body);
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const address = server.address();
  if (!address || typeof address === "string") throw new Error();
  return { server, requests, app: `http://127.0.0.1:${address.port}` };
}
async function prepare(client: Browser) {
  const reset = await client.execute({ reload_auth: true });
  expect(reset.error).toBe("");
  const goto = await client.execute(v.parse(act, { steps: [{ op: "goto", target: "/items" }] }));
  expect(goto.result?.ok, goto.error).toBe(true);
  const warm = await client.execute(v.parse(snapshot, {}));
  expect(warm.text).toContain("button Ready");
}
async function ready(client: Browser) {
  const result = await client.execute(v.parse(snapshot, {}));
  const snapshot_id = result.text.match(/^snapshot=(s\d+)/)?.[1];
  const target = result.text.match(/(e\d+) button Ready/)?.[1];
  if (!snapshot_id || !target) throw new Error("Missing Snapshot Ref");
  return { snapshot_id, target };
}
async function assertUnchanged(client: Browser) {
  const result = await client.execute(v.parse(snapshot, {}));
  const snapshot_id = result.text.match(/^snapshot=(s\d+)/)?.[1];
  const target = result.text.match(/(e\d+) button Inspect/)?.[1];
  if (!snapshot_id || !target) throw new Error("Missing fixture probe");
  const out = await client.execute(
    v.parse(act, { snapshot_id, steps: [{ op: "check", target, value: "text=Unchanged" }] }),
  );
  expect(out.result?.ok, JSON.stringify(out)).toBe(true);
}
function journal(workspace: string, expected: string) {
  const db = connectLedger(join(workspace, ".dokimos/ledger.db"));
  const criteria = [expected],
    pages = ["/items"];
  const cases = [{ id: "C1", intent: "CHECK BEHAVIOR", criteria, pages, prerequisites: [] }];
  startRun(
    db,
    "trial",
    { kind: "start", command: "test", ticket: "APP-1", criteria, pages, cases, selected: ["C1"] },
    workspace,
  );
  const key = { case: "C1", attempt: 1 };
  record(
    db,
    "trial",
    {
      ...key,
      source: "User this run",
      kind: "decision",
      expected,
      rule: "Current",
      note: "Viewer confirmed",
      verified: true,
      authorized: true,
    },
    { workspace },
  );
  const issue = (stability: boolean) =>
    record(
      db,
      "trial",
      { ...key, kind: "batch", record: "item", revision: "abc", ...(stability ? { stability: true } : {}) },
      { workspace },
    ).batch;
  function assess(batch: string) {
    record(
      db,
      "trial",
      {
        ...key,
        kind: "assessment",
        batch,
        actual: "Ready",
        conclusion: "match",
        decisive: true,
      },
      { workspace },
    );
    return evaluateRun(db, "trial", workspace).results[0]?.verdict;
  }
  return { db, issue, assess };
}
type Samples = { ms: number; reply: number; evidence: number };
function summarize(samples: Samples[]) {
  const percentiles = (name: keyof Samples) => {
    const values = samples.map((s) => s[name]).sort((a, b) => a - b);
    return [0.5, 0.95].map((q) => Number(values[Math.ceil(q * values.length) - 1]?.toFixed(2)));
  };
  return {
    samples: samples.length,
    ms: percentiles("ms"),
    reply: percentiles("reply"),
    evidence: percentiles("evidence"),
  };
}
async function benchmark(shared: boolean, check: (value: string, on: boolean) => Promise<Samples>) {
  const baseline = [],
    enabled = [];
  for (let i = 0; i < 12; i++) {
    baseline.push(await check("visible", false));
    enabled.push(await check("visible", true));
  }
  console.log(JSON.stringify({ shared, baseline: summarize(baseline), stability: summarize(enabled) }));
}

async function trial(
  shared: boolean,
  expected: "Render" | "Interact",
  body: string,
  pressed?: (response: ServerResponse) => void,
) {
  const workspace = mkdtempSync(join(tmpdir(), "qa-"));
  const { server, requests, app } = await serve(body, pressed);
  const client = new Browser(workspace);
  onTestFinished(async () => {
    await client.close();
    if (shared) await control("release", workspace);
    server.close();
    rmSync(workspace, { recursive: true, force: true });
  });
  mkdirSync(join(workspace, ".dokimos"), { mode: 0o700 });
  writeFileSync(
    join(workspace, ".dokimos/config.toml"),
    `[policy]\nenvironment="isolated"\n[app]\nbase_url="${app}"\nrevision="abc"\n[browser]\nheadless=false\nshared=${shared}\nexecutable_path="${browserPath}"\n`,
    { mode: 0o600 },
  );
  trustWorkspace(workspace);
  const config = loadConfig(join(workspace, ".dokimos/config.toml"));
  mkdirSync(join(personalStorage(true), "profiles", profileId(config, workspace)), {
    recursive: true,
    mode: 0o700,
  });
  await prepare(client);
  if (expected === "Render") await assertUnchanged(client);
  const run = journal(workspace, expected);
  onTestFinished(() => {
    run.db.close();
  });
  return { client, workspace, requests, ...run };
}

function interactionPage(children: number) {
  return `<!doctype html><link rel=icon href="data:,">
    <button onclick="fetch('/pressed')">Ready</button>
    ${'<iframe hidden srcdoc="Frame"></iframe>'.repeat(children)}`;
}

test("Interact checks and waits still run with a measurement Gap when the reader is unavailable", async () => {
  const { client, requests, db, issue } = await trial(false, "Interact", interactionPage(64));
  const { snapshot_id, target } = await ready(client);
  for (const step of [
    { op: "check", target, value: "visible" },
    { op: "wait", target },
  ]) {
    const command = v.parse(act, { run_id: issue(true), snapshot_id, snapshot: false, steps: [step] });
    const { result } = await client.execute(command);
    expect(result).toMatchObject({ ok: true, steps_completed: 1 });
    expect(readRun(db, "trial").at(-1)).toMatchObject({
      kind: "observation",
      completed: 1,
      error: null,
      stability: { gap: "unavailable" },
    });
  }
  expect(requests).toEqual(["/items"]);
  finishRun(db, "trial");
}, 30000);

test.each([
  [false, 0],
  [false, 64],
  [true, 0],
  [true, 64],
] as const)(
  "a measured click needs a reader and a used batch cannot replay it (shared %s, child frames %i)",
  async (shared, children) => {
    const { client, requests, db, issue, assess } = await trial(
      shared,
      "Interact",
      interactionPage(children),
    );
    const first = await ready(client);
    const command = v.parse(act, {
      run_id: issue(true),
      snapshot_id: first.snapshot_id,
      snapshot: false,
      steps: [{ op: "click", target: first.target }],
    });
    const { result } = await client.execute(command);
    const history = readRun(db, "trial");
    const blocked = children === 64;
    expect(requests).toEqual(blocked ? ["/items"] : ["/items", "/pressed"]);
    expect(result).toMatchObject({ ok: !blocked, steps_completed: blocked ? 0 : 1 });
    if (blocked)
      expect(result).toMatchObject({
        halted: "unsent",
        error: expect.stringMatching(/stability.*not sent/i),
      });
    expect(history.at(-1)).toMatchObject({
      kind: "observation",
      completed: blocked ? 0 : 1,
      error: blocked ? "halted" : null,
      stability: { gap: blocked ? "unavailable" : "" },
    });
    expect((await client.execute(command)).result?.ok).toBe(false);
    expect(readRun(db, "trial")).toEqual(history);
    const last = await ready(client);
    const run_id = issue(false);
    const final = await client.execute(
      v.parse(act, {
        run_id,
        snapshot_id: last.snapshot_id,
        screenshot: true,
        steps: [{ op: "check", target: last.target, value: "visible" }],
      }),
    );
    expect(final.result?.ok, JSON.stringify(final)).toBe(true);
    expect(assess(run_id)).toBe("PASS");
    expect(requests).toEqual(blocked ? ["/items"] : ["/items", "/pressed"]);
    finishRun(db, "trial");
  },
  30000,
);

test.each([false, true])(
  "a disconnect after a measured click records an uncertain effect and refuses replay (shared %s)",
  async (shared) => {
    const pressed = Promise.withResolvers<ServerResponse>();
    const { client, workspace, requests, db, issue } = await trial(
      shared,
      "Interact",
      interactionPage(0),
      pressed.resolve,
    );
    const { snapshot_id, target } = await ready(client);
    const run_id = issue(true);
    const command = v.parse(act, { run_id, snapshot_id, snapshot: false, steps: [{ op: "click", target }] });
    const pending = client.execute(command);
    const response = await Promise.race([pressed.promise, pending.then(() => undefined)]);
    if (!response) throw new Error("Click did not reach the application");
    try {
      expect(readRun(db, "trial").at(-1)).toMatchObject({
        kind: "began",
        binding: { batch: run_id, stability: true },
      });
      expect(() => prepareBatch(db, workspace, run_id)).toThrow(/Never replay/);
    } finally {
      const closing = client.close();
      response.end();
      await closing;
    }
    const interrupted = await pending;
    if (shared) expect(interrupted.error).toContain("Never replay");
    else {
      expect(interrupted.result).toMatchObject({ ok: false, error: expect.stringMatching(/disconnected/) });
      expect(interrupted.result?.halted).toBeUndefined();
    }
    await expect
      .poll(() => readRun(db, "trial").at(-1), { timeout: 8000 })
      .toMatchObject({
        kind: "observation",
        error: "execution",
        began: { binding: { batch: run_id, stability: true }, ops: ["click"] },
      });
    expect(() => prepareBatch(db, workspace, run_id)).toThrow(/Never replay/);
    expect(requests).toEqual(["/items", "/pressed"]);
    finishRun(db, "trial");
  },
  30000,
);

test.each([false, true])(
  "a stable Snapshot Ref survives a layout jump and a frozen UI in a recorded check (shared %s)",
  async (shared) => {
    const { client, requests, db, issue, assess } = await trial(shared, "Render", html);
    const { snapshot_id, target } = await ready(client);
    const check = async (value: string, on: boolean) => {
      const action = v.parse(act, {
        run_id: issue(on),
        screenshot: value === "text=Ready",
        snapshot: false,
        snapshot_id,
        steps: [{ op: "check", target, value }],
      });
      const start = performance.now();
      const out = await client.execute(action);
      const ms = performance.now() - start;
      expect(out.result?.ok, JSON.stringify(out)).toBe(true);
      const row = readRun(db, "trial").at(-1);
      if (row?.kind !== "observation") throw new Error("Missing observation");
      const { stability, ...rest } = row;
      if (on) {
        expect(row).not.toHaveProperty("journey");
        expect(JSON.stringify(row)).not.toMatch(
          /text=Ready|fixture-private|Private client details|customer1942/,
        );
        expect(v.parse(stabilityResult, stability).gap).toBe("");
      } else expect(stability).toBeUndefined();
      return {
        ms,
        reply: Buffer.byteLength(JSON.stringify(out)),
        evidence: Buffer.byteLength(JSON.stringify(row)) - Buffer.byteLength(JSON.stringify(rest)),
      };
    };
    await check("text=Ready", true);
    const sample = v.parse(stabilityResult, readRun(db, "trial").at(-1)?.stability);
    expect(sample.gap).toBe("");
    expect(sample.cls_score).toBeGreaterThan(0.1);
    expect(sample.shift_count).toBeGreaterThan(0);
    expect(sample.roles).toContain("region");
    expect(sample.max_blocking_ms).toBeGreaterThan(500);
    expect(sample.freeze_count).toBeGreaterThan(0);
    await check("visible", false);
    if (process.env.DOKIMOS_BENCHMARK === "1") await benchmark(shared, check);
    const run_id = issue(false);
    const final = await client.execute(
      v.parse(act, {
        run_id,
        snapshot_id,
        screenshot: true,
        steps: [{ op: "check", target, value: "visible" }],
      }),
    );
    expect(final.result?.ok, JSON.stringify(final)).toBe(true);
    expect(assess(run_id)).toBe("PASS");
    finishRun(db, "trial");
    await assertUnchanged(client);
    expect(requests).toEqual(["/items"]);
  },
  30000,
);
