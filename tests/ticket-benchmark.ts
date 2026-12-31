import assert from "node:assert/strict";
import { once } from "node:events";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { loadConfig } from "../src/core/config.ts";
import { personalStorage, trustWorkspace } from "../src/core/files.ts";
import { connectLedger } from "../src/store/db.ts";
import { readPlan } from "../src/store/plans.ts";
import { readRun } from "../src/store/report.ts";
import { browserPath } from "./browser-path.ts";
import { profileId } from "./browser-profile.ts";
import { instruments, summarize } from "./ticket-driver.ts";

const journeys = ["read", "form", "defect", "blocked", "interrupted"] as const;
type Journey = (typeof journeys)[number];
const claims = {
  read: "Catalog",
  form: "Saved",
  defect: "Catalog",
  blocked: "Review inventory behavior",
  interrupted: "Saved",
};
const fields = ["Name", "Town", "Colour", "House", "Item"];
const source =
  'export function Catalog(){return <h1>Catalog</h1>}\nexport const routes = [{path:"/items",component: Catalog}]';
const page = "/items";
const sourceName = "User this run";
function plan(kind: Journey) {
  const expected = claims[kind];
  const blocked = kind === "blocked";
  return {
    obligations: [{ id: "AC1", origin: "jira", source: "DEMO-7 description", text: expected, page }],
    cases: [
      {
        id: "C1",
        priority: "P1",
        intent: "CHECK BEHAVIOR",
        pages: [page],
        obligation_ids: blocked ? ["AC1"] : ["AC1", "REQ1"],
        source: blocked ? "Suggestion" : sourceName,
        status: blocked ? "UNCONFIRMED" : "PLANNED",
        expected: blocked ? "A proposed quantity" : expected,
        steps: "Inspect inventory",
        reason: blocked ? "Missing rule" : "",
      },
    ],
    final: true,
  };
}
function checkHistory(root: string, kind: Journey) {
  const db = connectLedger(join(root, ".dokimos/ledger.db"));
  try {
    const events = readRun(db, "trial");
    const first = events[0];
    assert(first?.kind === "start");
    assert.deepEqual(first.selected, ["C1"]);
    if (kind === "blocked") {
      assert.equal(readPlan(db, "demo").cases[0]?.status, "UNCONFIRMED");
      assert(Array.isArray(first.questions) && first.questions.length === 1);
    }
    assert.deepEqual(first.criteria, [claims[kind]]);
    assert.equal(events.filter((e) => e.kind === "finish").length, kind === "interrupted" ? 0 : 1);
    const began = events.filter((e) => e.kind === "began");
    const seen = events.filter((e) => e.kind === "observation");
    assert.equal(began.length, kind === "blocked" ? 0 : 1);
    assert.equal(seen.length, kind === "blocked" || kind === "interrupted" ? 0 : 1);
    if (kind === "interrupted") assert.equal(events.at(-1)?.kind, "began");
  } finally {
    db.close();
  }
}
const batch = { kind: "batch", case: "C1", attempt: 1, record: "item1", revision: "abc" };
function setup(root: string, base: string, kind: Journey) {
  const config = join(root, ".dokimos/config.toml");
  mkdirSync(join(root, ".dokimos"), { mode: 0o700 });
  writeFileSync(
    config,
    `[policy]\nenvironment="isolated"\n[app]
base_url="${base}"
revision="abc"
[browser]
headless=true
executable_path="${browserPath}"
[[repos]]
id="web"
role="frontend"
root="."
`,
    { mode: 0o600 },
  );
  trustWorkspace(root);
  mkdirSync(join(personalStorage(true), "profiles", profileId(loadConfig(config), root)), {
    recursive: true,
    mode: 0o700,
  });
  writeFileSync(join(root, "Catalog.tsx"), source);
  writeFileSync(join(root, "issue.txt"), `Inspect /items\n${claims[kind]}`);
}
async function exercise(kind: Journey, { cli, tool }: ReturnType<typeof instruments>, hits: string[]) {
  const reset = await tool("browser_reset", { reload_auth: true });
  const snapshot_id = reset.match(/snapshot=(s\d+)/)?.[1];
  assert(snapshot_id);
  const expected = claims[kind];
  const decision = {
    kind: "decision",
    case: "C1",
    attempt: 1,
    rule: "Current",
    expected,
    source: sourceName,
    authorized: true,
    verified: true,
    note: "Viewer verified",
    conditions: "Viewer",
    checkpoint: "Heading",
  };
  const steps: object[] = [{ op: "goto", target: page }];
  if (kind === "form" || kind === "interrupted")
    steps.push(...fields.map((name) => ({ op: "fill", target: `role:textbox:${name}`, value: "Sample" })), {
      op: "click",
      target: "role:button:Save",
    });
  steps.push({ op: "check", target: "css:h1", value: `text=${expected}` });
  const request = { steps, snapshot_id, run_id: "trial", plan: [decision, batch], screenshot: true };
  const reply = await tool("browser_act", request, kind === "defect" || kind === "interrupted");
  if (kind === "interrupted") {
    assert.deepEqual(hits, ["/submit"]);
    const refused = await tool("browser_act", request, true);
    assert.match(refused, /already ran|locked/i);
  } else {
    const response = JSON.parse(reply);
    assert.equal(response.ok, kind !== "defect", response.error);
    const id = response.batch;
    assert(id);
    cli(
      "assess",
      "report",
      "trial",
      "--record",
      JSON.stringify({
        kind: "assessment",
        case: "C1",
        attempt: 1,
        batch: id,
        actual: kind === "defect" ? "Empty" : expected,
        conclusion: kind === "defect" ? "contradiction" : "match",
        decisive: true,
        viewed: true,
      }),
    );
    if (kind === "defect") {
      const args = [
        "finding",
        "add",
        "--route",
        page,
        "--title",
        "Heading",
        "--symptom",
        "Empty",
        "--batch",
        id,
        "--trigger",
        "Load",
      ];
      const key = cli("finding", ...args);
      assert.match(key, /^[a-f0-9]{16}$/);
      assert.equal(cli("retry", ...args), key);
    }
  }
}
async function journey(kind: Journey, mode: string) {
  const single = mode !== "preview";
  const hits: string[] = [];
  const body = `<!doctype html><title>Catalog</title><link rel=icon href="data:,"><h1>${kind === "defect" ? "Empty" : "Catalog"}</h1>
 ${fields.map((name) => `<input aria-label="${name}">`).join("")}
 <button onclick="fetch(Array.from(document.querySelectorAll('input')).every(e=>e.value==='Sample')?'/submit':'/wrong',{method:'POST'}).then(()=>document.querySelector('h1').textContent='Saved')">Save</button>`;
  const app = createServer((req, res) => {
    if (req.method === "POST") hits.push(req.url ?? "");
    res.writeHead(200, { "content-type": "text/html" }).end(req.method === "POST" ? "ok" : body);
  });
  app.listen(0, "127.0.0.1");
  await once(app, "listening");
  const address = app.address();
  assert(address && typeof address !== "string");
  const base = mkdtempSync(join(tmpdir(), "ticket-"));
  const root = join(base, "project");
  const previous = process.env.HOME;
  process.env.HOME = base;
  mkdirSync(root);
  const driver = instruments(root, kind === "interrupted");
  const { cli, tool } = driver;
  try {
    setup(root, `http://127.0.0.1:${address.port}`, kind);
    const start = performance.now();
    cli(
      "context",
      "context",
      "DEMO-7",
      "--paste",
      "@issue.txt",
      "--seed",
      "demo",
      "--goal=auto",
      ...(kind === "blocked" ? [] : ["--request", claims[kind]]),
    );
    cli("save", "plans", "save", "demo", "--record", JSON.stringify(plan(kind)));
    if (kind !== "blocked") await tool("browser_snapshot", { info_only: true });
    cli("start", "plans", "start", "demo", "--run", "trial", "--command", "test");
    if (kind !== "blocked") {
      await exercise(kind, driver, hits);
    }
    if (kind !== "interrupted") {
      if (!single) cli("preview", "report", "trial");
      if (kind !== "blocked") await tool("browser_reset", { reload_auth: true });
      const final = cli(
        "finish",
        "report",
        "trial",
        "--finish",
        ...(mode === "summary" ? ["--summary-only"] : []),
      );
      const verdict = kind === "defect" ? "FAIL" : kind === "blocked" ? "BLOCKED" : "PASS";
      if (mode === "summary") {
        const output = JSON.parse(final);
        assert.equal(output.verdict, verdict);
        assert.equal(output.published, true);
        assert.equal(output.path, ".dokimos/runs/trial/report.md");
      }
      assert(final.includes(`Ticket verdict ${verdict}`), final);
    }
    const ms = performance.now() - start;
    checkHistory(root, kind);
    assert.deepEqual(hits, kind === "form" || kind === "interrupted" ? ["/submit"] : []);
    const stats: Record<string, number> = await driver.complete(ms);
    const reports = kind === "interrupted" ? 0 : single ? 1 : 2;
    assert.equal(stats.reportRenames, reports);
    assert.equal(stats.reportImageReads, kind === "blocked" ? 0 : reports);
    return stats;
  } finally {
    app.closeAllConnections();
    app.close();
    try {
      await driver.close();
    } finally {
      if (previous === undefined) delete process.env.HOME;
      else process.env.HOME = previous;
      rmSync(base, { recursive: true, force: true });
    }
  }
}
assert(Number(process.versions.node.split(".")[0]) >= 24);
const rounds = Number(process.argv[2] ?? 5);
assert(Number.isSafeInteger(rounds) && rounds >= 5);
assert(["preview", "single", "summary"].includes(process.argv[3] ?? "preview"));
assert(!process.argv[4] || journeys.some((k) => k === process.argv[4]));
for (const kind of journeys) {
  if (process.argv[4] && kind !== process.argv[4]) continue;
  const results = [];
  for (let i = 0; i < rounds; i++) results.push(await journey(kind, process.argv[3] ?? "preview"));
  console.log(JSON.stringify({ kind, rounds, mode: process.argv[3] ?? "preview", ...summarize(results) }));
}
