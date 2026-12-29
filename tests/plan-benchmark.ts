import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { loadConfig } from "../src/core/config.ts";
import { checked, type Plan, render, seed, select, update } from "../src/core/plan/index.ts";
import { publishText } from "../src/core/private.ts";
import { fetchVersions } from "../src/gitlab/client.ts";
import { connectLedger, write } from "../src/store/db.ts";
import { linkPlan, readPlan, savePlan } from "../src/store/plans.ts";
import { readRun, startRun } from "../src/store/report.ts";
import { paths, refresh } from "../src/surface/map-cli.ts";
import { contextReaders, readInventories } from "../src/surface/map-lookup.ts";

const targets = Array.from({ length: 20 }, (_, i) => `/page${i}`);
const overlap = targets.map((_, i) => `InputGroup${i}`);
function setup() {
  mkdirSync(".dokimos", { mode: 0o700 });
  writeFileSync(
    ".dokimos/config.toml",
    `[app]
base_url="https://app.test"
[[repos]]
id="ui"
role="frontend"
root="."
[[gitlab.components]]
host="gitlab.example.test"
project="team/web"
environment="staging"
id="web"
`,
  );
  writeFileSync(
    "Shared.tsx",
    overlap.map((name, i) => `function ${name}(){return <input name="field${i}" required/>}`).join("\n") +
      `\nfunction Shared(){return <>${overlap.map((name) => `<${name}/>`).join("")}</>}\nconst shared=<Route path="/shared" element={<Shared/>}/>`,
  );
  writeFileSync(
    "Pages.tsx",
    targets
      .map((_, i) => `export function P${i}(){return <input required maxLength={${i + 1}}/>}`)
      .join("\n") +
      "\nexport const routes=[" +
      targets.map((route, i) => `{path:"${route}",component:P${i}}`).join(",") +
      "];",
  );
}
const samples = new Map<string, number[]>();
function record(key: string, start: number) {
  const series = samples.get(key) ?? [];
  series.push(performance.now() - start);
  samples.set(key, series);
}
async function maps(width: number, items: string[]) {
  const start = performance.now();
  const jobs = contextReaders(paths(), items, true, true);
  const data = width === 1 ? jobs.map((job) => job.sync()) : await readInventories(jobs);
  record(`lookup${width}.${items === overlap ? "overlap" : "disjoint"}`, start);
  const generation = new Set<string>();
  for (const [i, a] of data.entries()) {
    assert.equal(a.outcome, "ok", a.text);
    const d = a.data as { generation: string; pages: { route: string }[] };
    assert(
      d.pages.some((page) => page.route === (items === overlap ? "/shared" : targets[i])),
      a.text,
    );
    assert(d.generation);
    generation.add(d.generation);
  }
  assert.equal(generation.size, 1);
  return data;
}
function fixture() {
  const base = seed("sample", "QA-1", {}, { now: 1, build: "seed", ticket: "QA-1" });
  return update(base, {
    obligations: targets.map((page, i) => ({ id: `o${i}`, text: `Inspect ${page}`, origin: "jira", page })),
    cases: targets.map((page, i) => ({
      id: `C${i}`,
      obligation_ids: [`o${i}`],
      status: "PLANNED",
      intent: "CHECK BEHAVIOR",
      priority: "P0",
      source: "User",
      expected: `Inspect ${page}`,
      pages: [page],
      steps: "Read",
    })),
    gaps: [{ text: "Synthetic gap" }],
  });
}
type Ledger = ReturnType<typeof connectLedger>;
function saveMetadata(db: Ledger, next: Plan, prior: Plan) {
  const rows = (p: Plan) => [p.cases, p.obligations, p.gaps];
  const raw = JSON.stringify(checked(next));
  assert.equal(JSON.stringify(rows(next)), JSON.stringify(rows(prior)));
  const result = db
    .prepare("UPDATE plans SET details=? WHERE plan_id=? AND details=?")
    .run(raw, next.plan_id, JSON.stringify(prior));
  assert.equal(result.changes, 1);
}
function planRun(round: number, skip: boolean) {
  const kind = skip ? "metadata" : "full";
  const dir = `${kind}-${round}`;
  mkdirSync(dir, { mode: 0o700 });
  const file = join(dir, "sample.md");
  const path = join(dir, "ledger.db");
  const db = connectLedger(path);
  const copies = [];
  try {
    let p = fixture();
    savePlan(db, p);
    for (const phase of ["draft", "final", "start"]) {
      const link = "a".repeat(32);
      const next =
        phase === "start"
          ? { ...p, run_ids: ["run"], run_links: [link] }
          : update(p, { notes: [phase], final: phase === "final" });
      const start = performance.now();
      write(db, () => {
        if (phase === "start") {
          const opened = select(p, { command: "test", link });
          linkPlan(db, p, "run", link, opened.selected);
          startRun(db, "run", opened, process.cwd(), () => 1234);
        }
        if (skip) saveMetadata(db, next, p);
        else savePlan(db, next, p);
      });
      record(`${phase}.${kind}`, start);
      const exportAt = performance.now();
      publishText(file, render(next));
      record(`${phase}.export.${kind}`, exportAt);
      const other = connectLedger(path);
      try {
        p = readPlan(other, "sample");
        assert.deepEqual(p, JSON.parse(JSON.stringify(next)));
        if (phase === "start") assert.equal(readRun(other, "run")[0]?.kind, "start");
        const text = readFileSync(file, "utf8");
        assert(text.startsWith(render(p)));
        copies.push(text);
      } finally {
        other.close();
      }
    }
    const details = ["plan_cases", "plan_obligations", "plan_gaps", "plan_runs"].map((table) =>
      db.prepare(`SELECT * FROM ${table} ORDER BY 2`).all(),
    );
    return { copies, details };
  } finally {
    db.close();
  }
}

function deploy(round: number, reuse: boolean) {
  const cfg = loadConfig();
  const evidence = [];
  for (const purpose of ["goal", "start"]) {
    const sha = (purpose === "start" && round % 2 ? "b" : "a").repeat(40);
    const now = purpose === "goal" ? 1 : 2;
    let calls = 0;
    const run = (args: string[]) => {
      calls++;
      return JSON.stringify(
        args[3]?.includes("merge_requests")
          ? []
          : [{ id: 1, sha, ref: "main", status: "success", environment: { name: "staging" } }],
      );
    };
    const read = () => fetchVersions(cfg, { run, now: () => now });
    const start = performance.now();
    const first = read();
    const second = reuse ? first : read();
    record(purpose + (reuse ? ".shared" : ".independent"), start);
    assert.equal(calls, reuse ? 2 : 4);
    assert.equal(first.components[0]?.revision, sha);
    assert.equal(first.components[0]?.observed_ms, now);
    assert.deepEqual(first, second);
    evidence.push(first);
  }
  return evidence;
}

assert.equal(process.versions.node.split(".")[0], "24");
const rounds = Number(process.argv[2] ?? 5);
assert(Number.isSafeInteger(rounds) && rounds >= 5);
const cwd = process.cwd();
const root = mkdtempSync(join(tmpdir(), "plan-cost-"));
try {
  process.chdir(root);
  process.env.HOME = root;
  setup();
  await refresh();
  writeFileSync(
    "memory.cjs",
    'process.on("exit",()=>require("node:fs").appendFileSync("samples",process.resourceUsage().maxRSS+"\\n"))',
  );
  process.env.NODE_OPTIONS = "--require=./memory.cjs";
  for (const items of [targets, overlap]) {
    for (const width of [1, 2]) {
      writeFileSync("samples", "");
      const records = await maps(width, items);
      const rss = readFileSync("samples", "utf8").trim().split("\n").map(Number);
      assert.equal(rss.length, 20);
      const peaks = rss.map((value, i) => value + (width === 2 && i % 2 === 1 ? (rss[i + 1] ?? 0) : 0));
      console.log(
        items === overlap ? "overlap" : "disjoint",
        width,
        "peak child KiB",
        Math.max(...peaks),
        "reply bytes",
        records.reduce((n, r) => n + Buffer.byteLength(JSON.stringify(r)), 0),
      );
    }
  }
  delete process.env.NODE_OPTIONS;
  samples.clear();
  for (let i = 0; i < rounds; i++) {
    const order = i % 2 ? [2, 1] : [1, 2];
    assert.deepEqual(deploy(i, order[0] === 2), deploy(i, order[1] === 2));
    assert.deepEqual(planRun(i, order[0] === 2), planRun(i, order[1] === 2));
    for (const items of [targets, overlap]) {
      const a = await maps(order[0] ?? 1, items);
      const b = await maps(order[1] ?? 2, items);
      assert.deepEqual(a, b);
    }
  }
  for (const [key, series] of samples) {
    series.sort((a, b) => a - b);
    console.log(key, rounds, series[Math.ceil(rounds / 2) - 1], series[Math.ceil(rounds * 0.95) - 1]);
  }
} finally {
  process.chdir(cwd);
  rmSync(root, { recursive: true, force: true });
}
