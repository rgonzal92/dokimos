import { spawn } from "node:child_process";
import { once } from "node:events";
import { closeSync, constants, mkdirSync, mkdtempSync, readSync, rmSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createInterface } from "node:readline";
import koffi from "koffi";
import { expect, test } from "vitest";
import { control } from "../src/browser/hosts/index.ts";
import { syncMap } from "../src/codemap/sync.ts";
import { loadConfig } from "../src/core/config.ts";
import { personalStorage, trustWorkspace } from "../src/core/files.ts";
import { connectMap } from "../src/store/db.ts";
import { pageWriter } from "../src/store/navigation.ts";
import { browserPath } from "./browser-path.ts";
import { profileId } from "./browser-profile.ts";

function project(shared: boolean, url: string, environment = "isolated") {
  const root = mkdtempSync(join(tmpdir(), "mcp-host-"));
  const dir = join(root, ".dokimos");
  mkdirSync(dir, { mode: 0o700 });
  const settings = join(dir, "config.toml");
  writeFileSync(
    settings,
    `[policy]\nenvironment="${environment}"\n[app]\nbase_url="${url}"\n[browser]\nexecutable_path="${browserPath}"\nshared=${shared}\nheadless=${!shared}`,
    { mode: 0o600 },
  );
  trustWorkspace(root);
  mkdirSync(join(personalStorage(true), "profiles", profileId(loadConfig(settings), root)), {
    recursive: true,
    mode: 0o700,
  });
  return root;
}

function connect(root: string) {
  const script = `import { main } from ${JSON.stringify(import.meta.resolve("../src/surface/commands.ts"))}; await main(["mcp"])`;
  const child = spawn(process.execPath, ["--input-type=module", "-e", script], { cwd: root });
  const exit = once(child, "exit");
  const reader = createInterface({ input: child.stdout });
  const lines = reader[Symbol.asyncIterator]();
  let id = 0;
  async function call(name: string, args: object = {}) {
    const request = { jsonrpc: "2.0", id: ++id, method: "tools/call", params: { name, arguments: args } };
    child.stdin.write(`${JSON.stringify(request)}\n`);
    const line = await lines.next();
    return line.done ? "" : (JSON.parse(line.value).result.content[0].text as string);
  }
  async function close() {
    child.stdin.destroy();
    reader.close();
    child.stdout.destroy();
    expect((await exit)[0]).toBe(0);
  }
  return { call, close };
}

async function info(root: string, client: ReturnType<typeof connect>) {
  const libc = koffi.load("libc.so.6");
  const init = libc.func("int inotify_init1(int flags)");
  const watch = libc.func("int inotify_add_watch(int fd, const char *path, unsigned int mask)");
  const fd = init(constants.O_NONBLOCK);
  try {
    // Include opens and reads, which ordinary file-change notifications miss.
    const access = 1,
      open = 32,
      movedTo = 128,
      create = 256;
    expect(watch(fd, join(root, ".dokimos"), access | open | movedTo | create)).toBeGreaterThan(0);
    const report = await client.call("browser_snapshot", { info_only: true });
    const events = Buffer.alloc(65536);
    const names = events.toString("latin1", 0, readSync(fd, events));
    expect(names).toContain("config.toml");
    expect(names).not.toMatch(/map\.db|\.lock/);
    return report;
  } finally {
    closeSync(fd);
  }
}

test.each([false, true])(
  "info-only avoids the map before and after opening Chrome, shared=%s",
  async (shared) => {
    const app = createServer((_, response) => response.end("<title>Example</title>"));
    app.listen(0, "127.0.0.1");
    await once(app, "listening");
    const root = project(shared, `http://127.0.0.1:${(app.address() as AddressInfo).port}`);
    const client = connect(root);
    try {
      expect(await info(root, client)).toContain(shared ? "mode=shared" : "page=none");
      const writer = connectMap(join(root, ".dokimos/map.db"));
      try {
        expect(await info(root, client)).toContain("installed=match");
        expect(await client.call("browser_reset", { reload_auth: true })).toContain("Verify sign-in");
        expect(await info(root, client)).toContain(shared ? "mode=shared" : "profile=owned");
        const visit = await client.call("browser_act", { steps: [{ op: "goto", target: "/" }] });
        expect(JSON.parse(visit)).toMatchObject({
          ok: true,
          route_status: "unmapped",
          current_url: expect.stringMatching(/^http:/),
        });
        expect(JSON.parse(visit)).not.toHaveProperty("matched_route");
        writer.exec("BEGIN IMMEDIATE");
        expect(await info(root, client)).toContain(shared ? "page=unknown" : "page=open");
      } finally {
        writer.close();
      }
    } finally {
      app.close();
      await client.close();
      if (shared) expect((await control("release", root)).ok).toBe(true);
      rmSync(root, { recursive: true });
    }
  },
  30000,
);

test("losing both MCP pipes during a shared action stops later steps and queued calls across reconnect", async () => {
  const arrived = Promise.withResolvers<void>();
  const resume = Promise.withResolvers<void>();
  const requests: string[] = [];
  const app = createServer(async (req, res) => {
    const path = req.url ?? "";
    if (path !== "/favicon.ico") requests.push(path);
    if (path === "/slow") {
      arrived.resolve();
      await resume.promise;
    }
    res.end("<title>Example</title>");
  });
  app.listen(0, "127.0.0.1");
  await once(app, "listening");
  const root = project(true, `http://127.0.0.1:${(app.address() as AddressInfo).port}`);
  const first = connect(root);
  try {
    expect(await first.call("browser_reset", { reload_auth: true })).toContain("Shared Browser");
    const go = (target: string) => ({ op: "goto", target });
    const pending = first.call("browser_act", { steps: [go("/slow"), go("/next")] });
    await Promise.race([arrived.promise, pending]);
    expect(requests).toEqual(["/slow"]);
    const queued = first.call("browser_act", { steps: [go("/queued")] });
    await first.close();
    expect(await Promise.all([pending, queued])).toEqual(["", ""]);
    resume.resolve();
    const second = connect(root);
    try {
      await expect.poll(() => second.call("browser_snapshot"), { timeout: 8000 }).toContain("browser_reset");
      expect(await second.call("browser_reset", { reload_auth: true })).toContain("Replaced");
      expect(requests).toEqual(["/slow"]);
    } finally {
      await second.close();
    }
  } finally {
    resume.resolve();
    await first.close();
    app.close();
    expect((await control("release", root)).ok).toBe(true);
    rmSync(root, { recursive: true });
  }
}, 30000);

test("a browser-learned shell stays unmapped while a declared module reports its Page", async () => {
  const app = createServer((req, res) =>
    res.end(
      req.url === "/portal/plans/day" ? '<iframe src="/module/plans/day"></iframe>' : "<title>Plans</title>",
    ),
  );
  app.listen(0, "127.0.0.1");
  await once(app, "listening");
  const root = project(false, `http://127.0.0.1:${(app.address() as AddressInfo).port}`);
  const client = connect(root);
  try {
    const path = join(root, ".dokimos/map.db");
    const repo = join(root, "ui");
    mkdirSync(repo);
    writeFileSync(
      join(repo, "app.tsx"),
      'export const tab = <Route path="/module/plans/:tabId" element={<Plans/>}/>;',
    );
    syncMap(path, [{ id: "ui", role: "frontend", root: repo }]);
    const db = connectMap(path);
    try {
      pageWriter(db)("/portal/plans/day");
    } finally {
      db.close();
    }
    const go = async (target: string) =>
      JSON.parse(await client.call("browser_act", { steps: [{ op: "goto", target }] }));
    const shell = await go("/portal/plans/day");
    expect(shell).toMatchObject({
      ok: true,
      route_status: "unmapped",
      current_url: expect.stringContaining("/portal/plans/day"),
      observed_route: "/portal/plans/day",
    });
    expect(shell).not.toHaveProperty("matched_route");
    const module = await go("/module/plans/day");
    expect(module).toMatchObject({ ok: true, matched_route: "/module/plans/:id" });
    expect(module).not.toHaveProperty("route_status");
  } finally {
    app.close();
    await client.close();
    rmSync(root, { recursive: true, force: true });
  }
}, 30000);

test.each([false, true])(
  "live gestures cannot reach the server, shared=%s",
  async (shared) => {
    const writes: string[] = [];
    const server = createServer((request, response) => {
      if (request.method === "POST") writes.push(request.url ?? "");
      response
        .writeHead(200, { "content-type": "text/html" })
        .end(`<button onclick="if(confirm('Save?'))send()">Save</button>
      <input aria-label="Amount" oninput="send()">
      <select aria-label="Choice" onchange="send()"><option>A</option><option>B</option></select>
      <script>function send(){fetch('/save',{method:'POST'})}</script>`);
    });
    server.listen(0, "127.0.0.1");
    await once(server, "listening");
    const root = project(shared, `http://127.0.0.1:${(server.address() as AddressInfo).port}`, "live");
    const client = connect(root);
    try {
      await client.call("browser_reset", { reload_auth: true });
      const act = async (step: object) => JSON.parse(await client.call("browser_act", { steps: [step] }));
      expect((await act({ op: "goto", target: "/" })).ok).toBe(true);
      for (const step of [
        { op: "click", target: "role:button:Save" },
        { op: "click", target: "role:button:Save", dialog: "accept=Save?" },
        { op: "fill", target: "role:textbox:Amount", value: "5" },
        { op: "select", target: "role:combobox:Choice", value: "B" },
        { op: "goto", target: "/save" },
      ])
        expect(await act(step)).toMatchObject({
          ok: false,
          steps_completed: 0,
          error: expect.stringMatching(/Gesture held|Accepting a dialog/),
        });
      expect(writes).toEqual([]);
    } finally {
      await client.close();
      if (shared) await control("release", root);
      server.close();
      rmSync(root, { recursive: true });
    }
  },
  30000,
);
