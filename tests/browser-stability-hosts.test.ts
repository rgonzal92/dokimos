import { once } from "node:events";
import { mkdirSync, mkdtempSync, rmSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import * as v from "valibot";
import { expect, test } from "vitest";
import { Browser, control, profileId } from "../src/browser/hosts/index.ts";
import { loadConfig } from "../src/core/config.ts";
import { personalStorage } from "../src/core/files.ts";
import { act, snapshot } from "../src/core/models.ts";
import { stabilityResult } from "../src/core/stability.ts";
import { connectLedger } from "../src/store/db.ts";
import { evaluateRun, finishRun, readRun, record, startRun } from "../src/store/report.ts";
import { browserPath } from "./browser-path.ts";
import { reviewGeneral } from "./general-qa.ts";

const html = `<!doctype html><link rel=icon href="data:,">
<style>
body { margin:0; height:230vh; overflow-anchor:none }
button,input { position:fixed; top:10px; z-index:1 }
main { position:relative; height:70vh; margin-top:120px; background:navy; color:white }
</style>
<input style="left: 200px;" aria-label="Note" value="fixture-private"><button>Ready</button>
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
 const names=keys(),dom=document.documentElement.outerHTML;
})();
</script>`;

async function serve() {
  const requests: string[] = [];
  const server = createServer((req, res) => {
    requests.push(req.url ?? "");
    res.writeHead(200, { "content-type": "text/html" }).end(html);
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
  await assertUnchanged(client);
  const result = await client.execute(v.parse(snapshot, {}));
  const snapshot_id = result.text.match(/^snapshot=(s\d+)/)?.[1];
  const target = result.text.match(/(e\d+) button Ready/)?.[1];
  if (!snapshot_id || !target) throw new Error("Missing Snapshot Ref");
  return { snapshot_id, target };
}
async function assertUnchanged(client: Browser) {
  const outcome = await client.execute(
    v.parse(act, { steps: [{ op: "eval", value: "window.inspectState()" }] }),
  );
  expect(outcome.result?.ok, JSON.stringify(outcome)).toBe(true);
  expect(outcome.result?.eval_results[0]).toContain("[]");
}
function journal(workspace: string, proof: ReturnType<typeof reviewGeneral>) {
  const db = connectLedger(join(workspace, ".dokimos/ledger.db"));
  const criteria = ["Render"],
    pages = ["/items"];
  const cases = [
    { id: "C1", intent: "CHECK BEHAVIOR", criteria, pages, prerequisites: proof.general.prerequisites },
  ];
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
      ...proof,
      kind: "decision",
      expected: "Render",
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
        general: proof.general,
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

test.each([false, true])(
  "a stable Snapshot Ref survives a layout jump and a frozen UI in a recorded check (shared %s)",
  async (shared) => {
    const workspace = mkdtempSync(join(tmpdir(), "qa-"));
    const { server, requests, app } = await serve();
    const client = new Browser(workspace);
    try {
      const proof = reviewGeneral(workspace, "Render", {
        app,
        browser: `headless=false\nshared=${shared}\nexecutable_path="${browserPath}"`,
      });
      const config = loadConfig(join(workspace, ".dokimos/config.toml"));
      mkdirSync(join(personalStorage(true), "profiles", profileId(config, workspace)), {
        recursive: true,
        mode: 0o700,
      });
      const { snapshot_id, target } = await prepare(client);
      const { db, issue, assess } = journal(workspace, proof);
      try {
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
        expect(assess(run_id)).toBe("FAIL");
        finishRun(db, "trial");
      } finally {
        db.close();
      }
      await assertUnchanged(client);
      expect(requests).toEqual(["/items"]);
    } finally {
      await client.close();
      if (shared) await control("release", workspace);
      server.close();
      rmSync(workspace, { recursive: true, force: true });
    }
  },
  30000,
);
