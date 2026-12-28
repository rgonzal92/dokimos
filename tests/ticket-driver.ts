import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import { once } from "node:events";
import { readFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { createInterface } from "node:readline";

type Stats = Record<string, number>;
function add(s: Stats, k: string, n = 1) {
  s[k] = (s[k] ?? 0) + n;
}
function mcp(root: string, script: string, stats: Stats, lose: boolean) {
  const child = spawn(process.execPath, [script, "mcp"], {
    cwd: root,
    env: { ...process.env, LOSE_OBSERVATION: lose ? "1" : "0" },
    timeout: 120000,
    stdio: ["pipe", "pipe", "inherit"],
  });
  const exit = once(child, "exit");
  const lines = createInterface({ input: child.stdout })[Symbol.asyncIterator]();
  let id = 0;
  let previous: object | undefined;
  async function call(name: string, args: object, failed = false) {
    const start = performance.now();
    child.stdin.write(
      JSON.stringify({ jsonrpc: "2.0", id: ++id, method: "tools/call", params: { name, arguments: args } }) +
        "\n",
    );
    const line = await lines.next();
    assert(!line.done);
    const reply = JSON.parse(line.value);
    assert.equal(reply.id, id);
    const response: string = reply.result?.content[0].text;
    assert.equal(!!reply.result?.isError, failed, response);
    add(stats, `${name}Ms`, performance.now() - start);
    add(stats, "mcpCalls");
    if (args === previous) add(stats, "retries");
    previous = args;
    if ("cursor" in args) add(stats, "cursorReads");
    add(stats, "mcpBytes", Buffer.byteLength(response));
    return response;
  }
  return {
    call,
    close: async () => {
      child.stdin.end();
      assert.equal((await exit)[0], 0);
    },
  };
}
export function instruments(root: string, lose: boolean) {
  const script = resolve("tests/ticket-meter.ts");
  const stats: Stats = {
    cliCalls: 0,
    mcpCalls: 0,
    cursorReads: 0,
    retries: 0,
    mcpBytes: 0,
    cliBytes: 0,
  };
  let host: ReturnType<typeof mcp> | undefined;
  function cli(stage: string, ...args: string[]) {
    const at = performance.now();
    const result = spawnSync(process.execPath, [script, ...args], {
      cwd: root,
      encoding: "utf8",
      timeout: 45000,
    });
    assert.equal(result.status, 0, result.stderr);
    add(stats, `${stage}Ms`, performance.now() - at);
    add(stats, "cliCalls");
    if (stage === "retry") add(stats, "retries");
    add(stats, "cliBytes", Buffer.byteLength(result.stdout));
    return result.stdout.trim();
  }
  async function tool(name: string, args: object, failed = false) {
    if (!host) {
      host = mcp(root, script, stats, lose);
      add(stats, "mcpLaunches");
    }
    return host.call(name, args, failed);
  }
  async function close() {
    const current = host;
    host = undefined;
    await current?.close();
  }
  async function complete(totalMs: number) {
    await close();
    const lines = readFileSync(join(root, "meter.jsonl"), "utf8").trim().split("\n");
    assert.equal(lines.length, (stats.cliCalls ?? 0) + (stats.mcpLaunches ?? 0));
    for (const line of lines) {
      const counters: Stats = JSON.parse(line);
      for (const [key, value] of Object.entries(counters)) add(stats, key, value);
    }
    assert.equal(stats.observationLosses, lose ? 1 : 0);
    assert.equal(stats.remoteCalls, 0);
    assert.equal(stats.refreshes, 1);
    return { ...stats, totalMs };
  }
  return { cli, tool, complete, close };
}
export function summarize(samples: Stats[]) {
  const keys = Array.from(new Set(samples.flatMap(Object.keys)));
  return {
    columns: ["median", "p95"],
    metrics: Object.fromEntries(
      keys.map((k) => {
        const series = samples.map((row) => row[k] ?? 0).sort((a, b) => a - b);
        const middle = Math.floor(series.length / 2);
        const median = ((series[middle] ?? 0) + (series[Math.floor((series.length - 1) / 2)] ?? 0)) / 2;
        const tail = series[Math.ceil(series.length * 0.95) - 1] ?? 0;
        return [k, [+median.toFixed(2), +tail.toFixed(2)]];
      }),
    ),
  };
}
