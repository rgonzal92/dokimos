import { type EventEmitter, once } from "node:events";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { createServer, type ServerResponse } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { setTimeout as sleep } from "node:timers/promises";
import { type Browser, type CDPSession, chromium } from "playwright-core";
import * as v from "valibot";
import { beforeAll, expect, onTestFinished, test } from "vitest";
import { DispatchGuard } from "../src/browser/binding.ts";
import { type ApiResult, Monitor } from "../src/browser/passive/index.ts";
import { View } from "../src/browser/ui/index.ts";
import { loadConfig } from "../src/core/config.ts";
import { act, snapshot } from "../src/core/models.ts";
import { connectMap } from "../src/store/db.ts";
import { readRun } from "../src/store/report.ts";
import { browserPath } from "./browser-path.ts";
import { idOf, recordedRun } from "./run-client.ts";

let browser: Browser;
beforeAll(async () => {
  browser = await chromium.launch({ executablePath: browserPath, headless: false });
  return () => browser.close();
});

const route = "/orders";
const save = (path: string) => `fetch('${path}',{method:'PATCH'}).then(r=>r.text())`;
function adapter<T extends object>(original: T, override: Partial<T>): T {
  return new Proxy(original, {
    get(target, key) {
      if (Object.hasOwn(override, key)) return Reflect.get(override, key);
      const value = Reflect.get(target, key);
      return typeof value === "function" ? value.bind(target) : value;
    },
  });
}
async function fixture(
  path = "/api/order",
  health?: Promise<void>,
  time?: ConstructorParameters<typeof Monitor>[5],
) {
  const received: string[] = [];
  const pending = Promise.withResolvers<ServerResponse>();
  const server = createServer((req, res) => {
    if (req.url === route) {
      res
        .writeHead(200, { "content-type": "text/html" })
        .end(
          `<link rel=icon href="data:,"><button onclick="document.title+='clicked';${save(path)}">Save</button>`,
        );
    } else if (req.url === "/start") res.writeHead(307, { location: `${path}?early` }).end();
    else {
      received.push(`${req.method} ${req.url}`);
      if (req.url?.endsWith("?early")) pending.resolve(res);
      else if (req.url === "/")
        res.writeHead(200, { "content-type": "text/html" }).end('<link rel=icon href="data:,">');
      else res.end("saved");
    }
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const address = server.address();
  if (!address || typeof address === "string") throw Error();
  const base = `http://127.0.0.1:${address.port}`;
  const root = mkdtempSync(join(tmpdir(), "api-monitor-"));
  const config = join(root, "config.toml");
  writeFileSync(config, `[app]\nbase_url="${base}"\nignore_noise=["/noise/*"]\n`, { mode: 0o600 });
  const page = await (await browser.newContext()).newPage();
  const sessions: { next?: () => Promise<CDPSession> } = {};
  const connect = async () => {
    await health;
    return page.context().newCDPSession(page);
  };
  const context = adapter(page.context(), { newCDPSession: () => sessions.next?.() ?? connect() });
  const monitor = new Monitor(
    adapter(page, { context: () => context }),
    loadConfig(config),
    root,
    undefined,
    undefined,
    time,
  );
  onTestFinished(async () => {
    await monitor.close();
    await page.context().close();
    server.closeAllConnections();
    server.close();
    rmSync(root, { recursive: true, force: true });
  });
  await page.goto(base + route);
  const api = { method: "PATCH", path, status: 200 } as const;
  const observe = () => monitor.observeApi(api, route, () => page.locator("button").click());
  return { page, monitor, observe, received, pending: pending.promise, sessions, connect, api, config, root };
}

async function admitted(path: string, stage: string) {
  const { page, monitor, received, api, config, root } = await fixture(path);
  const db = connectMap(join(root, "map.db"));
  const view = new View(page, loadConfig(config), db, () => 1, {
    check: () => monitor.check(),
    settle: () => monitor.settle(),
    config: () => loadConfig(config),
  });
  onTestFinished(async () => {
    await view.close();
    db.close();
  });
  const shot = await view.snapshot(v.parse(snapshot, {}));
  const target = `s1:${shot.match(/(e\d+) button Save/)?.[1]}`;
  const id = "b.001122334455.demo";
  const cmd = v.parse(act, { run_id: id, snapshot_id: "s1", steps: [{ op: "click", target }] });
  await view.begin(cmd);
  let inspected = false;
  const controlled = adapter(view, {
    async inspect(step) {
      const info = await view.inspect(step);
      if (!inspected) {
        inspected = true;
        if (stage === "moved") await page.evaluate(() => history.pushState({}, "", "?changed"));
        else {
          const addr = stage === "other" ? "/other" : path;
          const done = page.waitForEvent("requestfinished", (r) => r.url().endsWith(addr));
          await page.evaluate((url) => fetch(url, { method: "PATCH" }).then((r) => r.text()), addr);
          await done;
        }
      }
      return { ...info, main: stage !== "refused" };
    },
  });
  const guard = new DispatchGuard(page, controlled, monitor, () => route);
  const claims: boolean[] = [];
  const statuses: ApiResult[] = [];
  const binding = {
    id,
    pages: [route],
    api,
    claim: () => {
      claims.push(inspected && view.accepts("s1"));
      return true;
    },
    status: (result: ApiResult) => statuses.push(result),
  };
  const listeners = () =>
    ["request", "response", "requestfinished", "framenavigated"].map((event) =>
      (page as typeof page & EventEmitter).listenerCount(event),
    );
  const before = listeners();
  const work = guard.run(
    cmd,
    binding,
    async () => {
      for (const step of cmd.steps) await view.step(step);
    },
    () => !view.sent,
  );
  if (stage === "refused") await expect(work).rejects.toThrow(/main-frame/);
  else await work;
  expect(listeners()).toEqual(before);
  expect(view.accepts("s1")).toBe(stage === "refused");
  expect(claims).toEqual(stage === "refused" ? [] : [true]);
  expect(await page.title()).toBe(stage === "other" ? "clicked" : "");
  return { received, statuses };
}

test.each([
  ["/api/order", "matching"],
  ["/noise/order", "matching"],
  ["/api/order", "other"],
  ["/api/order", "moved"],
  ["/api/order", "refused"],
])("Save respects %s traffic and a %s control during admission", async (path, stage) => {
  const { received, statuses } = await admitted(path, stage);
  expect(received).toEqual(
    stage === "other" ? ["PATCH /other", "PATCH /api/order"] : stage === "moved" ? [] : [`PATCH ${path}`],
  );
  expect(statuses).toEqual(
    stage === "other" ? [{ status: 200 }] : stage === "refused" ? [] : [{ gap: "ambiguous" }],
  );
});

test.each([
  ["/api/order", "fetch"],
  ["/noise/order", "fetch"],
  ["/api/order", "stream"],
  ["/noise/order", "xhr"],
  ["/noise/order", "redirect"],
] as const)("an open %s %s blocks a later Save until the request ends", async (path, kind) => {
  const { page, monitor, received, observe, pending } = await fixture(path);
  monitor.begin("earlier");
  const started = page.waitForRequest((r) => r.url().endsWith("?early"));
  await page.evaluate(
    ({ path, kind }) => {
      if (kind === "xhr") {
        const xhr = new XMLHttpRequest();
        xhr.open("GET", path);
        xhr.send();
      } else void fetch(kind === "redirect" ? "/start" : path).then((r) => r.text());
    },
    { path: `${path}?early`, kind },
  );
  const [request, reply] = await Promise.all([started, pending]);
  if (kind === "stream") {
    const headers = page.waitForResponse((r) => r.request() === request);
    reply.writeHead(200, { "content-type": "text/event-stream" }).write("data: ready\n\n");
    await headers;
  }
  expect(monitor.take().counts.incomplete_requests ?? 0).toBe(
    Number(kind === "fetch" && path === "/api/order"),
  );
  monitor.begin("later");
  expect(await observe()).toEqual({ gap: "ambiguous" });
  expect(received).toEqual([`GET ${path}?early`]);
  expect(await page.title()).toBe("");
  const done = page.waitForEvent("requestfinished", (r) => r === request);
  reply.end();
  await done;
  expect(await observe()).toEqual({ status: 200 });
  expect(received).toEqual([`GET ${path}?early`, `PATCH ${path}`]);
  expect(await page.title()).toBe("clicked");
});

test("excess live requests block Save until all unknown requests end, even during admission", async () => {
  const { page, monitor, received, observe, api } = await fixture();
  const traffic = createServer((_, res) =>
    res.writeHead(200, { "access-control-allow-origin": "*" }).write("pending"),
  );
  traffic.listen(0, "127.0.0.1");
  await once(traffic, "listening");
  onTestFinished(() => {
    traffic.closeAllConnections();
    traffic.close();
  });
  const address = traffic.address();
  if (!address || typeof address === "string") throw Error();
  const url = `http://127.0.0.1:${address.port}/noise/other?`;
  const flood = async () => {
    let count = 0;
    const started = page.waitForEvent("request", (r) => r.url().startsWith(url) && ++count === 501);
    const controllers = await page.evaluateHandle((url) => {
      performance.setResourceTimingBufferSize(2000);
      return Array.from({ length: 501 }, (_, i) => {
        const controller = new AbortController();
        void fetch(url + i, { signal: controller.signal })
          .then((r) => r.text())
          .catch(() => {});
        return controller;
      });
    }, url);
    await started;
    return async (remaining: number) => {
      const done = page.waitForEvent(
        "requestfailed",
        (r) => r.url().startsWith(url) && --count === remaining,
      );
      await controllers.evaluate((items, remaining) => {
        for (const item of items.slice(0, items.length - remaining)) item.abort();
      }, remaining);
      await done;
    };
  };
  const abort = await flood();
  expect(await observe()).toEqual({ gap: "ambiguous" });
  monitor.take();
  await abort(500);
  expect(await observe()).toEqual({ gap: "ambiguous" });
  await abort(0);
  const result = await monitor.observeApi(
    api,
    async () => {
      await (await flood())(0);
      return route;
    },
    () => page.locator("button").click(),
  );
  expect(result).toEqual({ gap: "ambiguous" });
  expect(received).toEqual([]);
  expect(await observe()).toEqual({ status: 200 });
  expect(received).toEqual(["PATCH /api/order"]);
}, 20000);

test("an interrupted observer cannot authorize a delayed Save after cleanup", async () => {
  const { monitor, page, api, received, observe } = await fixture();
  const delayed = Promise.withResolvers<() => Promise<void>>();
  const action = monitor.observeApi(api, route, {
    guarded: async (dispatch) => {
      delayed.resolve(async () => {
        if (dispatch("click")) await page.locator("button").click();
      });
      throw Error("Interrupted");
    },
  });
  await expect(action).rejects.toThrow("Interrupted");
  await (await delayed.promise)();
  expect(await page.title()).toBe("");
  expect(received).toEqual([]);
  expect(await observe()).toEqual({ status: 200 });
  expect(received).toEqual(["PATCH /api/order"]);
});

test("a failed API observer withholds Save and leaves the next check usable", async () => {
  const { page, monitor, observe, received, sessions } = await fixture();
  sessions.next = async () => {
    throw Error("Session unavailable");
  };
  expect(await observe()).toEqual({ gap: "unavailable" });
  expect(received).toEqual([]);
  expect(await page.title()).toBe("");
  const scan = await monitor.scan({}, async () => {
    await page.evaluate(() => {
      document.title = "checked";
    });
  });
  expect(scan.gap).toBe("unavailable");
  expect(await page.title()).toBe("checked");
  const stability = await monitor.stability(async () => {
    await page.evaluate(() => {
      document.title = "measured";
    });
  });
  expect(stability.gap).toBe("unavailable");
  expect(await page.title()).toBe("measured");
  sessions.next = undefined;
  expect(await observe()).toEqual({ status: 200 });
  expect(received).toEqual(["PATCH /api/order"]);
});

test("an isolated world without confirmation cannot authorize Save", async () => {
  const { page, sessions, connect, observe, received } = await fixture();
  sessions.next = async () => {
    const session = await connect();
    return adapter(session, {
      send: async (method, params) =>
        session.send(
          method,
          method === "Runtime.evaluate" && params ? { ...params, expression: "void 0" } : params,
        ),
    });
  };
  expect(await observe()).toEqual({ gap: "unavailable" });
  expect(received).toEqual([]);
  expect(await page.title()).toBe("");
});

test.each(["health", "preparation", "failed preparation"])(
  "a matching request that finishes during %s prevents Save",
  async (stage) => {
    const ready = Promise.withResolvers<void>();
    const started = Promise.withResolvers<void>();
    const path = "/noise/order";
    const { page, sessions, connect, observe, received } = await fixture(
      path,
      stage === "health" ? ready.promise : undefined,
    );
    if (stage !== "health") {
      sessions.next = async () => {
        started.resolve();
        await ready.promise;
        if (stage === "failed preparation") throw Error();
        return connect();
      };
    }
    const action = observe();
    if (stage !== "health") await started.promise;
    const completed = page.waitForEvent("requestfinished", (r) => r.url().endsWith(path));
    await page.evaluate((url) => fetch(url).then((r) => r.text()), path);
    await completed;
    ready.resolve();
    expect(await action).toEqual({ gap: "ambiguous" });
    expect(received).toEqual(["GET /noise/order"]);
    expect(await page.title()).toBe("");
    sessions.next = undefined;
    expect(await observe()).toEqual({ status: 200 });
    expect(received).toEqual(["GET /noise/order", "PATCH /noise/order"]);
  },
);

test.each([
  ["mouseover", "PATCH", 0],
  ["mouseover", "GET", 0],
  ["focus", "PATCH", 1],
] as const)(
  "a %s %s keeps the claim and lock even if a click was withheld",
  async (event, method, completed) => {
    const path = "/api/order";
    const api = { method: "PATCH", path, status: 200 };
    const item = {
      api,
      id: "C1",
      intent: "CHECK BEHAVIOR",
      criteria: ["Shown"],
      pages: [route],
      prerequisites: [],
    };
    const trigger = method === "PATCH" ? save(path) : `fetch('${path}?early')`;
    const button = `<button on${event}="${trigger}" onclick="${save(path)}">Save</button>`;
    const run = await recordedRun(
      (req, res) => {
        res.writeHead(200, { "content-type": "text/html" }).end(req.url === route ? button : "done");
      },
      { pages: [route], start: { cases: [item] } },
    );
    const decision = run.decision(1, { expected: "Shown\nAPI PATCH /api/order 200" });
    const opened = await run.send(
      await run.reset(),
      [{ op: "goto", target: route }],
      [decision, run.batch()],
    );
    expect(opened.ok, opened.error ?? "").toBe(true);
    const id = idOf(opened.snapshot);
    const target = opened.snapshot?.match(/(e\d+) button Save/)?.[1];
    const submit = (snapshot_id: string | undefined) =>
      run.send(snapshot_id, [{ op: "click", target }], {
        ...run.batch(),
        snapshot_id,
        verify_api: true,
      });
    const result = await submit(id);
    expect(result).toMatchObject({
      ok: false,
      steps_completed: completed,
      error: expect.stringMatching(/Never replay/),
    });
    expect(result.halted).toBeUndefined();
    const saved = readRun(run.db, "trial");
    expect(saved.filter((row) => row.kind === "began")).toMatchObject([
      { ops: ["goto"] },
      { ops: ["click"], binding: { batch: result.batch, verify_api: true } },
    ]);
    expect(saved.at(-1)).toMatchObject({
      kind: "observation",
      completed,
      api: { gap: "ambiguous" },
      error: "execution",
      screenshot: null,
    });
    expect((await submit(id)).error).toContain("already ran");
    const fresh = idOf((await run.client.execute(v.parse(snapshot, {}))).text);
    expect((await submit(fresh)).error).toContain("Record locked");
    expect(readRun(run.db, "trial")).toEqual(saved);
    expect(run.hits).toEqual([
      route,
      method === "PATCH" ? path : `${path}?early`,
      ...(completed ? [path] : []),
    ]);
  },
  15000,
);

test.each(["shutdown", "failure", "timeout"])(
  "a %s during observer setup leaves no click listeners or delayed Save",
  async (stop) => {
    let expire: (() => void) | undefined;
    const timer = new Proxy(setTimeout, {
      apply(target, self, args) {
        if (args[1] === 2000) expire = args[0];
        return Reflect.apply(target, self, args);
      },
    });
    const { page, monitor, observe, sessions, connect, received } = await fixture(undefined, undefined, {
      now: Date.now,
      sleep,
      setTimeout: timer,
      clearTimeout,
    });
    const release = Promise.withResolvers<void>();
    let listeners: unknown;
    sessions.next = async () => {
      const session = await connect();
      let contextId: number | undefined;
      return adapter(session, {
        async send(method, params) {
          const response = await session.send(method, params);
          if (
            method === "Runtime.evaluate" &&
            params &&
            "contextId" in params &&
            typeof params.contextId === "number" &&
            !contextId
          ) {
            contextId = params.contextId;
            if (stop === "shutdown") await monitor.close();
            if (stop === "failure") throw Error("Lost reply");
            if (stop === "timeout" && expire) {
              expire();
              await release.promise;
            }
          }
          return response;
        },
        async detach() {
          const { result } = await session.send("Runtime.evaluate", {
            contextId,
            includeCommandLineAPI: true,
            expression: "getEventListeners(window).click?.length ?? 0",
          });
          listeners = result.value;
          await session.detach();
        },
      });
    };
    if (stop === "shutdown") await expect(observe()).rejects.toThrow("closed");
    else expect(await observe()).toEqual({ gap: "unavailable" });
    release.resolve();
    expect(listeners).toBe(0);
    expect(await page.title()).toBe("");
    expect(received).toEqual([]);
    if (stop !== "shutdown") {
      sessions.next = undefined;
      expect(await observe()).toEqual({ status: 200 });
      expect(received).toEqual(["PATCH /api/order"]);
    }
  },
  10000,
);

test.each(["/api/order", "/noise/order"])(
  "a late 401 on %s interrupts Save even after the earlier batch closed",
  async (path) => {
    const { monitor, page, observe, received, pending } = await fixture(path);
    monitor.begin("earlier");
    const url = `${path}?early`;
    const started = page.waitForRequest((r) => r.url().endsWith(url));
    await page.evaluate((path) => void fetch(path), url);
    const [request, reply] = await Promise.all([started, pending]);
    monitor.take();
    monitor.begin("later");
    expect(await observe()).toEqual({ gap: "ambiguous" });
    const done = page.waitForEvent("requestfinished", (r) => r === request);
    reply.writeHead(401).end();
    await done;
    await expect(observe()).rejects.toThrow(/HTTP 401.*Sign-in verified/);
    expect(received).toEqual([`GET ${url}`, "GET /"]);
    const { counts, details } = monitor.take();
    expect(counts.unassigned_http ?? 0).toBe(Number(path === "/api/order"));
    if (path === "/noise/order") expect(details).toEqual([]);
    expect(await observe()).toEqual({ status: 200 });
    expect(received).toEqual([`GET ${url}`, "GET /", `PATCH ${path}`]);
  },
);

test.each(["failed", "unrelated"])("a %s request outside a batch leaves Save available", async (kind) => {
  const { monitor, page, observe, received, pending } = await fixture("/noise/order");
  const path = kind === "failed" ? "/noise/order?early" : "/noise/else?early";
  const headers = page.waitForResponse((r) => r.url().endsWith(path));
  await page.evaluate(
    (url) =>
      void fetch(url)
        .then((r) => r.text())
        .catch(() => {}),
    path,
  );
  const reply = await pending;
  reply.writeHead(200, { "content-length": "100" }).write("partial");
  const response = await headers;
  if (kind === "failed") {
    expect(await observe()).toEqual({ gap: "ambiguous" });
    const done = page.waitForEvent("requestfailed", (r) => r === response.request());
    reply.destroy();
    await done;
  }
  monitor.begin("save");
  expect(await observe()).toEqual({ status: 200 });
  expect(received).toEqual([`GET ${path}`, "PATCH /noise/order"]);
  expect(monitor.take().details).toEqual([]);
});
