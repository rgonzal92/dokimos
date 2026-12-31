import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { createInterface } from "node:readline";
import { control } from "../src/browser/hosts/index.ts";
import { loadConfig } from "../src/core/config.ts";
import { personalStorage, trustWorkspace } from "../src/core/files.ts";
import { browserPath } from "./browser-path.ts";
import { profileId } from "./browser-profile.ts";
import { stress } from "./mapper-refresh.ts";

import { checkout, checkoutPage, task, tasks } from "./mapper-tasks.ts";

const compare = process.argv[3] === "checkout";
const workflows = process.argv[3] === "tasks";
const concurrent = process.argv[3] === "stress";
const steps = (target: string, save_as?: string) => [{ op: "click", target, save_as }];
function fixture(path: string) {
  const extra =
    path === "/large"
      ? '<dialog><button>Confirm</button></dialog><iframe srcdoc="<button>Inner</button>"></iframe><table>'
      : "";
  const rows = extra
    ? `${Array.from(
        { length: 100 },
        (_, i) => `<tr>${Array.from({ length: 15 }, (_, j) => `<td>Cell ${i} ${j}</td>`).join("")}</tr>`,
      ).join("")}</table>`
    : "";
  return `<!doctype html><title>Benchmark</title><link rel=icon href="data:,">
 <button data-testid="apply" onclick="fetch('/hit')">Apply</button>
 ${Array.from({ length: 60 }, (_, i) => `<button>Other ${i}</button>`).join("")}
 ${extra}${rows}`;
}
function client(cwd: string) {
  const child = spawn(process.execPath, [resolve("src/surface/cli.ts"), "mcp"], {
    cwd,
    timeout: 240_000,
    stdio: ["pipe", "pipe", "inherit"],
  });
  const exit = once(child, "exit");
  async function bounded<T>(result: Promise<T>) {
    const timer = setTimeout(() => child.kill("SIGKILL"), 45000);
    try {
      return await result;
    } finally {
      clearTimeout(timer);
    }
  }
  const lines = createInterface({ input: child.stdout })[Symbol.asyncIterator]();
  let id = 0,
    bytes = 0;
  async function call(name: string, args: object = {}, refused = false) {
    const message = { jsonrpc: "2.0", id: ++id, method: "tools/call", params: { name, arguments: args } };
    child.stdin.write(`${JSON.stringify(message)}\n`);
    const line = await bounded(lines.next());
    assert(!line.done);
    const reply = JSON.parse(line.value);
    assert.equal(reply.id, id);
    assert(reply.result && !!reply.result.isError === refused, reply.result?.content[0].text);
    const text: string = reply.result.content[0].text;
    bytes += Buffer.byteLength(text);
    return text;
  }
  return {
    call,
    counts: () => ({ id, bytes }),
    close: async () => {
      child.stdin.end();
      assert.equal((await bounded(exit))[0], 0);
    },
  };
}
type Sample = { ms: number; bytes: number; calls: number };
function summarize(samples: Sample[]) {
  const dist = (key: keyof Sample) => {
    const values = samples.map((s) => s[key]).sort((a, b) => a - b);
    return [0.5, 0.95, 0.99].map((q) => Number(values[Math.ceil(q * values.length) - 1]?.toFixed(3)));
  };
  return { n: samples.length, ms: dist("ms"), bytes: dist("bytes"), calls: dist("calls") };
}
function project(base: string, url: string, shared: boolean) {
  const root = join(base, "project");
  const path = join(root, ".dokimos/config.toml");
  mkdirSync(join(root, ".dokimos"), { recursive: true, mode: 0o700 });
  writeFileSync(
    path,
    `[policy]\nenvironment="isolated"\n[app]\nbase_url="${url}"\n[browser]\nexecutable_path="${browserPath}"\nshared=${shared}\nheadless=${!shared}\n`,
    { mode: 0o600 },
  );
  trustWorkspace(root);
  mkdirSync(join(personalStorage(true), "profiles", profileId(loadConfig(path), root)), {
    recursive: true,
    mode: 0o700,
  });
  return root;
}
async function sample(host: ReturnType<typeof client>, kind: string, snapshot: boolean | undefined) {
  const start = host.counts(),
    at = performance.now();
  let target = kind === "name" ? "apply" : "testid:apply";
  if (kind === "ref") {
    const text = await host.call("browser_snapshot");
    const id = text.match(/^snapshot=(s\d+)/)?.[1],
      ref = text.match(/(e\d+) button Apply/)?.[1];
    assert(id && ref);
    target = `${id}:${ref}`;
  }
  const response = await host.call("browser_act", {
    steps: steps(target, kind === "ref" ? "apply" : undefined),
    snapshot,
  });
  const ms = performance.now() - at;
  assert.equal(JSON.parse(response).steps_completed, 1);
  return { ms, bytes: host.counts().bytes - start.bytes, calls: host.counts().id - start.id };
}
async function run(shared: boolean, path: string, rounds: number) {
  let hits = 0;
  const key = path.slice(1) as keyof typeof tasks;
  const html = compare
    ? checkoutPage
    : workflows
      ? `<!doctype html><title>Tasks</title><link rel=icon href="data:,">${tasks[key]}`
      : fixture(path);
  const outcomes: string[] = [];
  const app = createServer((req, res) => {
    if (compare && req.url === "/suggest") {
      setTimeout(() => res.end("Northville"), 120);
    } else if (req.url?.startsWith("/hit/")) {
      outcomes.push(req.url.slice(5));
      res.end("ok");
    } else if (req.url === "/hit") {
      hits++;
      setTimeout(() => res.end("ok"), path === "/slow" ? 100 : 0);
    } else res.writeHead(200, { "Content-Type": "text/html" }).end(html);
  });
  app.listen(0, "127.0.0.1");
  await once(app, "listening");
  const base = mkdtempSync(join(tmpdir(), "mapper-"));
  const home = process.env.HOME;
  process.env.HOME = join(base, "home");
  mkdirSync(process.env.HOME, { mode: 0o700 });
  const root = project(base, `http://127.0.0.1:${(app.address() as AddressInfo).port}`, shared);
  const host = client(root);
  try {
    if (compare) {
      const start = performance.now();
      const info = await host.call("browser_snapshot", { info_only: true });
      assert.match(info, /installed=match/);
      const infoMs = performance.now() - start;
      await host.call("browser_reset", { reload_auth: true });
      const readyMs = performance.now() - start;
      const batch = path === "/batch";
      const result = await checkout(host.call, batch, outcomes);
      const cleanup = performance.now();
      await host.call("browser_reset", { reload_auth: true });
      const end = performance.now();
      console.log(
        JSON.stringify({
          shared,
          batch,
          compact: process.env.DOKIMOS_COMPACT === "1",
          infoMs,
          readyMs,
          cleanupMs: end - cleanup,
          ms: end - start,
          ...result,
          calls: host.counts().id,
          bytes: host.counts().bytes,
        }),
      );
      return;
    }
    await host.call("browser_reset", { reload_auth: true });
    if (workflows) {
      const start = host.counts();
      const at = performance.now();
      await task(host.call, key, outcomes);
      console.log(
        JSON.stringify({
          shared,
          path,
          ms: performance.now() - at,
          calls: host.counts().id - start.id,
          bytes: host.counts().bytes - start.bytes,
        }),
      );
      return;
    }
    await host.call("browser_act", { steps: [{ op: "goto", target: path }] });
    const cold = await sample(host, "ref", true);
    assert.equal(hits, 1);
    console.log(JSON.stringify({ shared, path, cold }));
    if (concurrent) {
      await stress(base, join(root, ".dokimos/map.db"), rounds, async () => {
        const before: number = hits;
        const row = await sample(host, "name", true);
        assert.equal(hits, before + 1);
        return row.ms;
      });
      return;
    }
    const samples = new Map<string, Sample[]>();
    const modes = process.env.DOKIMOS_COMPACT === "1" ? [undefined] : [false, true];
    const cases = modes.flatMap((mode) => ["id", "name", "ref"].map((kind) => ({ mode, kind })));
    let seed = 917;
    for (let round = 0; round <= rounds; round++) {
      for (let i = cases.length - 1; i > 0; i--) {
        seed = (seed * 16807) % 2147483647;
        const j = seed % (i + 1);
        const a = cases[i],
          b = cases[j];
        assert(a && b);
        cases[i] = b;
        cases[j] = a;
      }
      for (const { kind, mode } of cases) {
        const before: number = hits;
        const row = await sample(host, kind, mode);
        assert.equal(hits, before + 1);
        if (!round) continue;
        const key = `${kind}/${mode ?? "auto"}`;
        const list = samples.get(key) ?? [];
        list.push(row);
        samples.set(key, list);
      }
    }
    for (const [key, list] of samples) console.log(JSON.stringify({ shared, path, key, ...summarize(list) }));
  } finally {
    app.close();
    try {
      await host.close();
    } finally {
      if (shared) assert((await control("release", root)).ok);
    }
    if (home === undefined) delete process.env.HOME;
    else process.env.HOME = home;
    rmSync(base, { recursive: true });
  }
}
const rounds = Number(process.argv[2] ?? 30);
assert(Number.isSafeInteger(rounds) && rounds > 0);
if (compare) {
  for (let round = 0; round < rounds; round++)
    for (const path of round % 2 ? ["/batch", "/refs"] : ["/refs", "/batch"]) await run(false, path, 1);
} else
  for (const shared of concurrent ? [false] : [false, true])
    for (const path of workflows
      ? Object.keys(tasks).map((key) => `/${key}`)
      : concurrent
        ? ["/small"]
        : ["/small", "/large", "/slow"])
      await run(shared, path, rounds);
