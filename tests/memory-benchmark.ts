import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, statSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { chromium } from "playwright-core";
import { workspaceConfig } from "../src/core/config.ts";
import { trustWorkspace } from "../src/core/files.ts";
import { connectLedger } from "../src/store/db.ts";
import { factScope, saveFact } from "../src/store/facts.ts";
import { learn } from "../src/store/learning.ts";
import { browserPath } from "./browser-path.ts";
import { savings, workflow } from "./memory-workflow.ts";

const browser =
  process.argv[3] === "--browser"
    ? await chromium.launch({ executablePath: browserPath, headless: true })
    : undefined;
const baseline = process.argv[2];
assert(baseline, "Pass the path to an installed baseline checkout.");
const summary = "Options appear after scrolling";
const root = mkdtempSync(join(tmpdir(), "memory-cost-"));
process.env.HOME = root;
const arms = ["current", "empty", "verified", browser ? "outdated" : "missing-proof"];
const lessons = new Map<string, string>();
function fixture(name: string) {
  const cwd = join(root, name);
  mkdirSync(join(cwd, ".dokimos"), { recursive: true, mode: 0o700 });
  writeFileSync(
    join(cwd, ".dokimos/config.toml"),
    (browser && name !== "current" ? "learn_observations=true\n" : "") +
      '[app]\nbase_url="https://app.test"\nrevision="r1"\n[start_check]\naccount=["#who","Support"]\nrole=["#role","Agent"]\n',
    { mode: 0o600 },
  );
  if (name === "current") return;
  const db = connectLedger(join(cwd, ".dokimos/ledger.db"));
  try {
    if (name === "empty") return;
    const { context, role, environment, build } = factScope(workspaceConfig(cwd), cwd);
    const at = Date.now(),
      batch = "b.0123456789ab.run1";
    const binding = {
      kind: "batch",
      batch,
      revision: build,
      environment,
      case: "C1",
      attempt: 1,
      record: "test",
    };
    const began = { kind: "began", ops: ["check"], at, binding };
    const event = {
      kind: "observation",
      memory_scope: context,
      live_checked: true,
      route: "/orders",
      counts: {},
      began,
      duration_ms: 1,
      completed: 1,
      screenshot: null,
      error: null,
    };
    db.exec("INSERT INTO runs(run_id,started_ms) VALUES('run1',1)");
    db.prepare("INSERT INTO run_events VALUES('run1',1,?)").run(JSON.stringify(event));
    const lesson = lessons.get(name);
    if (lesson) {
      trustWorkspace(cwd);
      learn(db, cwd, batch, { summary: lesson });
      return;
    }
    saveFact(db, {
      route_scope: "/orders",
      role: role ?? "",
      build,
      environment,
      source_ref: `browser:${batch}`,
      file_hash: "",
      summary,
      verified_ms: at,
      scope_key: context,
      event_no: name === "missing-proof" ? 99 : 1,
    });
  } finally {
    db.close();
  }
}
async function measure(name: string, i: number, simple: boolean) {
  const cwd = join(root, name);
  const cli = resolve(name === "current" ? (baseline ?? "") : process.cwd(), "src/surface/cli.ts");
  const args = [
    "context",
    "--request",
    simple
      ? "Check orders heading"
      : browser
        ? "Check delivery settings and persistence"
        : "Check order sorting",
    "--page",
    "/orders",
    "--seed",
    `bench${i + 1}`,
  ];
  const before = performance.now();
  const r = spawnSync(process.execPath, [cli, ...args], {
    cwd,
    env: { HOME: root, PATH: process.env.PATH },
    encoding: "utf8",
  });
  const elapsed = performance.now() - before;
  assert.equal(r.status, 0, name + r.stderr);
  if (!browser) assert.equal(r.stdout.includes(summary), name === "verified", r.stdout);
  const hint = r.stdout.match(/Delivery settings under ([A-Za-z]+)/)?.[1];
  if (browser) assert.equal(hint, lessons.get(name)?.split(" ").at(-1));
  const work = browser ? await workflow(browser, simple, hint) : undefined;
  return {
    name,
    elapsed: performance.now() - before,
    cli: elapsed,
    work,
    bytes: Buffer.byteLength(r.stdout),
  };
}
try {
  for (const name of arms) {
    const start = performance.now();
    if (browser && (name === "verified" || name === "outdated")) {
      const result = await workflow(browser, false, "", name === "verified" ? "Routing" : "Billing");
      lessons.set(name, `Delivery settings under ${result.tab}`);
    }
    fixture(name);
    if (lessons.has(name)) console.log({ name, teachingMs: performance.now() - start });
  }
  for (const simple of browser ? [false, true] : [false]) {
    console.log({ simple });
    const rows: Awaited<ReturnType<typeof measure>>[] = [];
    for (let i = -1; i < 30; i++) {
      for (const name of i % 2 ? arms.toReversed() : arms) {
        const row = await measure(name, i + (simple ? 31 : 0), simple);
        if (i >= 0) rows.push(row);
      }
    }
    for (const name of arms) {
      const a = rows.filter((r) => r.name === name).sort((x, y) => x.elapsed - y.elapsed);
      const lo = a[14],
        hi = a[15],
        tail = a[28];
      assert(lo && hi && tail);
      console.log({
        name,
        count: a.length,
        cliMs: hi.cli,
        work: hi.work,
        medianMs: (lo.elapsed + hi.elapsed) / 2,
        p95Ms: tail.elapsed,
        replyBytes: hi.bytes,
        ledgerBytes: statSync(join(root, name, ".dokimos/ledger.db")).size,
      });
    }
    const times = (name: string) => rows.filter((r) => r.name === name).map((r) => r.elapsed);
    for (const [a, b] of [
      ["current", "verified"],
      ["empty", "verified"],
      ["current", "empty"],
      ["current", arms[3]],
    ] as const) {
      assert(b);
      console.log(a, b, savings(times(a), times(b)));
    }
  }
} finally {
  await browser?.close();
  rmSync(root, { recursive: true, force: true });
}
