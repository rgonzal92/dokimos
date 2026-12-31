import { spawnSync } from "node:child_process";
import { copyFileSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { PassThrough } from "node:stream";
import { expect, test, vi } from "vitest";
import { buildHash, shippedFiles } from "../src/core/build.ts";
import { Server, serve } from "../src/surface/mcp.ts";
import { VERSION } from "../src/version.ts";

const request = (method: string, params: unknown = {}, id: unknown = 1) =>
  JSON.stringify({ method, id, jsonrpc: "2.0", params });
const call = (name: string, args: unknown = {}) => request("tools/call", { name, arguments: args });
function copyPlugin(plugin: string) {
  for (const file of shippedFiles(process.cwd())) {
    const target = join(plugin, file);
    mkdirSync(dirname(target), { recursive: true });
    copyFileSync(file, target);
  }
}
test("a changed plugin blocks browser actions until reconnect but keeps live diagnostics", async ({
  onTestFinished,
}) => {
  const plugin = mkdtempSync(join(tmpdir(), "mcp-plugin-"));
  onTestFinished(() => rmSync(plugin, { recursive: true, force: true }));
  copyPlugin(plugin);
  const execute = vi.fn(async () => ({ text: "Reset", result: null, error: "" }));
  const server = new Server(plugin, {
    plugin,
    browser: { execute, info: () => "mode=default settings=changed\npage=open", close: async () => {} },
  });
  const info = call("browser_snapshot", { info_only: true });
  expect(JSON.stringify(await server.reply(info))).toContain("installed=match");
  writeFileSync(join(plugin, "src/version.ts"), "changed");
  for (const action of [
    call("browser_reset"),
    call("browser_snapshot"),
    call("browser_act", { steps: [{ op: "goto", target: "/" }] }),
  ]) {
    expect((await server.reply(action))?.result).toMatchObject({
      isError: true,
      content: [{ text: expect.stringContaining("STALE_MCP_BUILD") }],
    });
  }
  expect(execute).not.toHaveBeenCalled();
  expect(JSON.stringify(await server.reply(info))).toContain("settings=changed installed=changed");
});
test("bare Node discovery survives broken and oversized requests without dependencies or a receipt", ({
  onTestFinished,
}) => {
  const root = mkdtempSync(join(tmpdir(), "mcp-cold-"));
  onTestFinished(() => rmSync(root, { recursive: true, force: true }));
  const plugin = join(root, "plugin"),
    app = join(root, "app");
  mkdirSync(app);
  copyPlugin(plugin);
  const lines = [
    request("initialize"),
    '{"jsonrpc":"2.0","method":"notifications/initialized"}',
    "invalid",
    "[]",
    "x".repeat(1048600),
    request("ping"),
    request("tools/list"),
    call("browser_snapshot", { info_only: true }),
    call("browser_reset"),
    call("map_query", { mode: "trace", target: "/orders" }),
  ];
  const proc = spawnSync(process.execPath, [join(plugin, "src/surface/mcp.ts"), join(root, "data"), app], {
    cwd: app,
    input: `${lines.join("\n")}\n`,
    encoding: "utf8",
    timeout: 5000,
    env: { HOME: root },
  });
  expect(proc.status, proc.stderr).toBe(0);
  const out = proc.stdout
    .trimEnd()
    .split("\n")
    .map((line) => JSON.parse(line));
  expect(out).toHaveLength(9);
  expect(out[0].result).toEqual({
    protocolVersion: "2024-11-05",
    serverInfo: { name: "dokimos", version: VERSION },
    capabilities: { tools: {} },
  });
  expect(out.slice(1, 4).map((r) => r.error.code)).toEqual([-32700, -32600, -32600]);
  expect(out[4].result).toEqual({});
  const tools = out[5].result.tools;
  expect(tools.map((t: { name: string }) => t.name)).toEqual([
    "browser_act",
    "browser_snapshot",
    "browser_reset",
    "map_query",
  ]);
  expect(Buffer.byteLength(JSON.stringify(tools))).toBeLessThan(1890);
  expect(out[6].result.content[0].text).toContain(`build=${buildHash()}`);
  expect(out[6].result.content[0].text).toMatch(/runtime=not_installed$/);
  for (const response of out.slice(7)) {
    expect(response.result.isError).toBe(true);
    expect(response.result.content[0].text).toContain("/dokimos:setup");
  }
});
test("discovery and map lookups do not load Playwright", () => {
  const program = `
    import { registerHooks } from "node:module";
    registerHooks({ resolve(name, context, next) {
      if (name.includes("playwright")) process.exit(91);
      return next(name, context);
    }});
    const {Server} = await import("./src/surface/mcp.ts");
    const server = new Server(process.env.HOME, { lookup: () => "Mapped" });
    for (const line of process.argv.slice(1)) console.log(JSON.stringify(await server.reply(line)));
    await server.close();
  `;
  const result = spawnSync(
    process.execPath,
    [
      "--input-type=module",
      "-e",
      program,
      call("browser_snapshot", { info_only: true }),
      call("map_query", { mode: "trace", target: "/projects" }),
    ],
    { encoding: "utf8", timeout: 5000 },
  );
  expect(result.status, result.stderr).toBe(0);
  expect(result.stdout).toContain("page=unknown");
  expect(result.stdout).toContain("Mapped");
});
test("invalid fields never reach the browser or leak their values", async ({ onTestFinished }) => {
  const execute = vi.fn();
  const root = mkdtempSync(join(tmpdir(), "mcp-validation-"));
  onTestFinished(() => rmSync(root, { recursive: true, force: true }));
  const server = new Server(root, {
    browser: { execute, info: () => "page=none", close: async () => {} },
  });
  for (const [name, args, hint] of [
    ["browser_act", { steps: [{ target: "sensitive" }] }, "steps[i].op"],
    ["browser_act", { steps: [{ op: "eval", sensitive: "arbitrary" }] }, "value"],
    ["browser_act", { steps: [{ op: "wait", target: ["sensitive"] }] }, "steps[i].target"],
    ["browser_snapshot", { max_lines: "sensitive" }, "max_lines (integer)"],
    ["browser_snapshot", { info_only: true, find: "sensitive" }, "alone"],
    ["browser_reset", { sensitive: true }, "listed tool fields"],
    ["browser_reset", { reload_auth: "sensitive" }, "reload_auth (boolean)"],
    ["map_query", { mode: "sensitive" }, "Expected mode"],
    ["map_query", { mode: "find", plan_id: ["sensitive"] }, "plan_id (string)"],
  ] as const) {
    const result = await server.reply(call(name, args));
    expect(result?.error?.code).toBe(-32602);
    expect(result?.error?.message).toContain(hint);
    expect(JSON.stringify(result)).not.toContain("sensitive");
  }
  mkdirSync(join(root, ".dokimos"));
  writeFileSync(join(root, ".dokimos/config.toml"), '[app]\nbase_url="https://app.example.test"\n');
  for (const [i, target] of [
    "sensitive",
    "//else.example.test/orders",
    "/orders/%2e%2e/users",
    "/orders?token=hidden",
  ].entries()) {
    const invalid = await server.reply(
      call("map_query", { mode: "context", details: true, target, plan_id: "review" }),
    );
    expect(invalid?.result).toMatchObject({
      isError: true,
      content: [{ text: expect.stringMatching(new RegExp(`^Context needs.*\nMCP only: ${i + 1}/`)) }],
    });
  }
  expect(execute).not.toHaveBeenCalled();
});
test("malformed call envelopes never reach the browser while optional protocol fields are accepted", async ({
  onTestFinished,
}) => {
  const execute = vi.fn(async () => ({ text: "Reset", result: null, error: "" }));
  const root = mkdtempSync(join(tmpdir(), "mcp-envelope-"));
  onTestFinished(() => rmSync(root, { recursive: true, force: true }));
  const server = new Server(root, {
    browser: { execute, info: () => "page=none", close: async () => {} },
  });
  const related = "io.modelcontextprotocol/related-task";
  const reset = (extra: object) => server.reply(request("tools/call", { name: "browser_reset", ...extra }));
  for (const extra of [
    { name: 7 },
    { arguments: [] },
    { arguments: null },
    { _meta: [] },
    { _meta: { progressToken: {} } },
    { _meta: { progressToken: 1.5 } },
    { _meta: { [related]: { taskId: 7 } } },
    { task: [] },
    { task: { ttl: "5" } },
  ]) {
    const result = await reset(extra);
    expect(result?.error, JSON.stringify(extra)).toEqual({
      code: -32602,
      message: "Expected tool name and arguments in an object.",
    });
  }
  expect(execute).not.toHaveBeenCalled();
  for (const extra of [
    {},
    { _meta: { progressToken: 5, "example.test/id": "x" }, extra: true },
    { _meta: { progressToken: "t", [related]: { taskId: "7" } }, task: { ttl: 5 } },
  ])
    expect((await reset(extra))?.error, JSON.stringify(extra)).toBeUndefined();
});
test("map and info-only calls use no browser action and use a live clock", async () => {
  const execute = vi.fn(),
    lookup = vi.fn(() => "Saved 日本");
  const server = new Server("/work", {
    browser: {
      execute,
      info: () => "mode=default approval=none headless=true\npage=none",
      close: async () => {},
    },
    lookup,
    clock: () => new Date(2026, 11, 12, 3),
  });
  const result = await server.reply(call("map_query", { mode: "trace", target: "/projects" }));
  expect(lookup).toHaveBeenCalledWith(
    "/work/.dokimos/map.db",
    "/work/.dokimos/ledger.db",
    expect.objectContaining({ target: "/projects", mode: "trace" }),
  );
  expect(result?.result).toMatchObject({
    content: [{ type: "text", text: "Saved 日本" }],
  });
  expect(
    JSON.stringify((await server.reply(call("browser_snapshot", { info_only: true })))?.result),
  ).toContain("now=2026-12-12T03:00:00.000");
  expect(execute).not.toHaveBeenCalled();
});
test.each([2, 16, 17])("a departing client cancels the host with %i requests outstanding", async (size) => {
  const input = new PassThrough();
  const moved = Promise.withResolvers<void>();
  const stop = Promise.withResolvers<void>();
  const execute = vi.fn(async () => {
    moved.resolve();
    await stop.promise;
    return { result: null, error: "Stopped", text: "" };
  });
  const server = new Server("/unused", {
    browser: { execute, info: () => "", close: async () => stop.resolve() },
  });
  const running = serve(server, input, new PassThrough());
  input.write(`${call("browser_reset")}\n`);
  await moved.promise;
  input.write(`${call("browser_reset")}\n`.repeat(size - 1));
  input.end();
  await running;
  expect(execute).toHaveBeenCalledTimes(1);
  const closed = await server.reply(call("browser_reset"));
  expect(closed?.result).toMatchObject({ isError: true, content: [{ text: "Connection closed." }] });
});

test("action replies preserve evidence and actionable cache outcomes without routine telemetry", async () => {
  const result = {
    ok: true,
    steps_completed: 3,
    current_url: "/orders",
    errors_observed: [],
    evidence: { console: 0, request: 0 },
    cache: [
      [1, "reused", "name"],
      [2, "stored", "title"],
      [3, "unknown", "apply"],
    ],
  };
  const execute = vi.fn().mockResolvedValue({ result, text: "", error: "" });
  const server = new Server("/work", { browser: { execute, info: () => "", close: async () => {} } });
  const response = await server.reply(call("browser_act", { steps: [{ op: "click", target: "apply" }] }));
  expect(response?.result).toMatchObject({
    content: [{ text: JSON.stringify({ ...result, cache: result.cache.slice(1) }) }],
  });
});

test("overflow rejects only excess calls while a browser step finishes once", async () => {
  const input = new PassThrough();
  const output = new PassThrough();
  const started = Promise.withResolvers<void>();
  const finish = Promise.withResolvers<void>();
  const execute = vi.fn(async () => {
    started.resolve();
    await finish.promise;
    return { result: null, error: "", text: "Observed" };
  });
  const close = vi.fn(async () => finish.resolve());
  const server = new Server("/unused", {
    browser: { execute, info: () => "mode=default\npage=open", close },
  });
  const answers: { id: string | number; result?: unknown }[] = [];
  output.on("data", (data) => answers.push(JSON.parse(data.toString())));
  const running = serve(server, input, output);
  try {
    input.write(`${call("browser_act", { steps: [{ op: "click", target: "save" }] })}\n`);
    await started.promise;
    const queued = Array.from({ length: 15 }, (_, i) => request("ping", {}, i + 2));
    input.write(
      `${[
        ...queued,
        '{"jsonrpc":"2.0","method":"notifications/initialized"}',
        request("tools/call", { name: "browser_reset" }, "excess"),
      ].join("\n")}\n`,
    );
    await vi.waitFor(() => expect(answers).toHaveLength(1));
    expect(answers[0]).toEqual({
      id: "excess",
      jsonrpc: "2.0",
      error: { code: -32001, message: "Server busy" },
    });
    expect(close).not.toHaveBeenCalled();
    finish.resolve();
    await vi.waitFor(() => expect(answers).toHaveLength(17));
    expect(answers.slice(1).map((r) => r.id)).toEqual(Array.from({ length: 16 }, (_, i) => i + 1));
    expect(answers[1]?.result).toMatchObject({ content: [{ text: "Observed" }] });
    input.write(
      `${request("tools/call", { name: "browser_snapshot", arguments: { info_only: true } }, 18)}\n`,
    );
    await vi.waitFor(() => expect(answers).toHaveLength(18));
    expect(JSON.stringify(answers[17]?.result)).toContain("page=open");
    expect(close).not.toHaveBeenCalled();
    expect(execute).toHaveBeenCalledTimes(1);
  } finally {
    finish.resolve();
    input.end();
    await running;
  }
  expect(close).toHaveBeenCalledTimes(1);
});

test("discovery charges scoped retries, isolates plans and leaves ordinary lookups alone", async ({
  onTestFinished,
}) => {
  const root = mkdtempSync(join(tmpdir(), "discovery-"));
  onTestFinished(() => rmSync(root, { recursive: true, force: true }));
  mkdirSync(join(root, ".dokimos"));
  writeFileSync(
    join(root, ".dokimos/config.toml"),
    '[app]\nbase_url="https://app.test"\n[map]\ndiscovery_lookups=2\n',
  );
  const lookup = vi.fn(() => ({ text: "日本", failed: true }));
  let now = 0;
  const server = new Server(root, { lookup, elapsed: () => now });
  const query = async (plan?: string) =>
    (await server.reply(call("map_query", { mode: "find", target: "Save", plan_id: plan })))?.result;
  try {
    expect(await query("first")).toMatchObject({
      isError: true,
      content: [{ text: expect.stringContaining("MCP only: 1/2 lookups, 6/30000 bytes") }],
    });
    expect(JSON.stringify(await query("first"))).toContain("2/2 lookups");
    expect(JSON.stringify(await query("first"))).toContain("Notice: Discovery budget reached");
    expect(JSON.stringify(await query("other"))).toContain("1/2 lookups");
    expect(await query()).toMatchObject({ content: [{ text: "日本" }] });
    expect(lookup).toHaveBeenCalledTimes(5);
    lookup.mockReturnValueOnce({ text: "字".repeat(10001), failed: false });
    const overBytes = JSON.stringify(await query("bytes"));
    expect(overBytes).toContain("Notice: Discovery budget reached");
    expect(overBytes).toContain("字".repeat(100));
    expect(overBytes).not.toContain("Result withheld");
    lookup.mockReturnValueOnce({ text: "字".repeat(80000), failed: false });
    await query("bytes");
    expect(JSON.stringify(await query("bytes"))).toContain("Notice: Discovery budget reached");
    lookup.mockImplementationOnce(() => {
      now += 60001;
      return { text: "Late", failed: false };
    });
    const overTime = JSON.stringify(await query("time"));
    expect(overTime).toContain("Late");
    expect(overTime).toContain("Notice: Discovery budget reached");
    lookup.mockImplementationOnce(() => {
      now += 180000;
      return { text: "VeryLate", failed: false };
    });
    await query("time");
    expect(JSON.stringify(await query("time"))).toContain("Notice: Discovery budget reached");
    expect(lookup).toHaveBeenCalledTimes(11);
  } finally {
    await server.close();
  }
});
