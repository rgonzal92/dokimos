import { once } from "node:events";
import {
  chmodSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  statSync,
  writeFileSync,
} from "node:fs";
import { createServer, type ServerResponse } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { type Browser, chromium, type Page } from "playwright-core";
import { afterAll, afterEach, beforeAll, beforeEach, expect, test } from "vitest";
import { Monitor, verifyPage } from "../src/browser/passive/index.ts";
import { loadConfig } from "../src/core/config.ts";
import { trustWorkspace } from "../src/core/files.ts";
import { browserPath } from "./browser-path.ts";

let base: string, browser: Browser, page: Page, monitor: Monitor, root: string;
const routes = new Map<string, (response: ServerResponse) => void>();
const received: string[] = [];
const server = createServer((req, response) => {
  const path = (req.url ?? "").split("?")[0] ?? "";
  received.push(path);
  const route = routes.get(path);
  if (route) route(response);
  else response.writeHead(200, { "content-type": "text/html" }).end("<title>ready</title>");
});
function serve(path: string, body: string, status = 200, mime = "text/html") {
  routes.set(path, (res) => res.writeHead(status, { "content-type": mime }).end(body));
}
beforeAll(async () => {
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const addr = server.address();
  if (!addr || typeof addr === "string") throw Error("No address");
  base = `http://127.0.0.1:${addr.port}`;
  browser = await chromium.launch({ executablePath: browserPath, headless: false });
}, 20000);
function config(extra = "", app = "") {
  const path = join(root, ".dokimos/config.toml");
  writeFileSync(
    path,
    `[app]
base_url="${base}"
graphql_paths=["/gql"]
ignore_noise=["/noise/*","127.0.0.1/metrics/**"]
${app}
[browser]
settle_timeout_seconds=2
${extra}
`,
    { mode: 0o600 },
  );
  return loadConfig(path);
}
beforeEach(async () => {
  routes.clear();
  received.length = 0;
  root = mkdtempSync(join(tmpdir(), "passive-check-"));
  mkdirSync(join(root, ".dokimos"), { mode: 0o700 });
  page = await (await browser.newContext()).newPage();
  monitor = new Monitor(page, config(), root);
  monitor.begin("orders");
});
afterEach(async () => {
  await monitor?.close();
  await page.context().close();
  rmSync(root, { recursive: true, force: true });
});
afterAll(async () => {
  await browser.close();
  server.closeAllConnections();
  server.close();
});

test("a quiet batch counts REST errors, GraphQL errors and dismissed dialogs without exposing values", async () => {
  serve("/bad", "private", 403);
  serve("/noise/report", "private", 500);
  serve("/metrics/send", "private", 500);
  serve(
    "/gql",
    JSON.stringify({ errors: [{ message: "private 1234" }] }),
    200,
    "application/graphql-response+json",
  );
  await page.goto(base);
  await page.evaluate(async () => {
    alert("unknown dialog text");
    await Promise.all(["/bad?query=hidden", "/noise/report", "/metrics/send", "/gql"].map((p) => fetch(p)));
  });
  await monitor.settle();
  const first = monitor.take();
  expect(first.counts).toMatchObject({
    http: 1,
    graphql_checked: 1,
    graphql_incomplete: 0,
    graphql_errors: 1,
    dialog: 1,
  });
  expect(first.errors.join(" ")).toContain("dialog alert");
  expect(first.errors.join(" ")).not.toMatch(/dialog text|hidden|private|1234/);
  expect(monitor.take().counts).toEqual({
    console: 0,
    page: 0,
    http: 0,
    graphql_checked: 0,
    graphql_incomplete: 0,
    graphql_errors: 0,
  });
});
test("child document startup stays with a batch through async scripts and a history update", async () => {
  serve("/home", '<iframe src="/child"></iframe>');
  serve("/child", '<script async src="/late.js"></script>');
  routes.set("/late.js", (res) =>
    setTimeout(
      () => res.writeHead(200, { "content-type": "application/javascript" }).end("fetch('/gql')"),
      150,
    ),
  );
  serve("/gql", '{"data":{"ok":true}}', 200, "application/json");
  await page.goto(`${base}/home`, { waitUntil: "domcontentloaded" });
  await monitor.settle();
  expect(monitor.take().counts).toMatchObject({ graphql_checked: 1, graphql_during_load: 1 });
  monitor.begin("later");
  await page.frames()[1]?.evaluate(async () => {
    history.replaceState({}, "", "/other");
    await fetch("/gql");
  });
  await monitor.settle();
  const { counts } = monitor.take();
  expect(counts.graphql_checked).toBe(1);
  expect(counts).not.toHaveProperty("graphql_during_load");
  expect(counts).not.toHaveProperty("frame_load_incomplete");
});

async function startupDeadline() {
  let offset = 0;
  await monitor.close();
  monitor = new Monitor(page, config(), root, () => Date.now() + offset);
  monitor.begin("orders", "first", true);
  serve("/graphql", '{"data":{"ok":true}}', 200, "application/json");
  return () =>
    monitor.settle(async (ms) => {
      offset += ms;
    });
}

test.each([false, true])(
  "a late GraphQL body keeps only its own startup and batch with drain=%s",
  async (drain) => {
    const expire = await startupDeadline();
    const pending = Promise.withResolvers<ServerResponse>();
    serve("/home", '<script>fetch("/gql").then(r=>r.text())</script>');
    routes.set("/gql", (res) => {
      res.writeHead(200, { "content-type": "application/json" }).write('{"data":');
      pending.resolve(res);
    });
    const [headers] = await Promise.all([page.waitForResponse(`${base}/gql`), page.goto(`${base}/home`)]);
    await expire();
    if (drain) {
      const { counts } = monitor.take();
      expect(counts).toMatchObject({ graphql_checked: 0, graphql_incomplete: 1, incomplete_reading: 1 });
      expect(counts).not.toHaveProperty("graphql_during_load");
      monitor.begin("orders", "second", true);
    }
    const finished = page.waitForEvent("requestfinished", (r) => r === headers.request());
    (await pending.promise).end('{"ok":true}}');
    await finished;
    await page.evaluate(() => fetch("/graphql").then((r) => r.text()));
    await monitor.settle();
    const { counts } = monitor.take();
    expect(counts).toMatchObject({ graphql_checked: drain ? 1 : 2, graphql_incomplete: 0 });
    expect(counts.graphql_during_load ?? 0).toBe(drain ? 0 : 1);
  },
);

test.each([false, true])(
  "an overdue child document cannot reopen startup with redirect=%s",
  async (redirect) => {
    const expire = await startupDeadline();
    const pending = Promise.withResolvers<ServerResponse>();
    serve("/home", '<iframe src="/late"></iframe>');
    routes.set("/late", pending.resolve);
    await page.goto(`${base}/home`, { waitUntil: "domcontentloaded" });
    const reply = await pending.promise;
    await expire();
    const finished = page.waitForEvent(
      "requestfinished",
      (r) => r.url() === base + (redirect ? "/final" : "/late"),
    );
    if (redirect) reply.writeHead(302, { location: "/final" }).end();
    else reply.writeHead(200, { "content-type": "text/html" }).end("ready");
    await finished;
    await page.evaluate(() => fetch("/graphql").then((r) => r.text()));
    await monitor.settle();
    const { counts } = monitor.take();
    expect(counts).toMatchObject({ graphql_checked: 1, graphql_incomplete: 0 });
    expect(counts).not.toHaveProperty("graphql_during_load");
  },
);

test.each([
  ["main", "/noise/home"],
  ["child", "/noise/move"],
] as const)("an ignored %s document still marks the startup of its own GraphQL query", async (kind, path) => {
  await page.goto(base);
  await monitor.settle();
  serve("/noise/home", '<script>fetch("/gql")</script>', 500);
  routes.set("/noise/move", (res) => res.writeHead(302, { location: "/noise/home" }).end());
  serve("/gql", '{"data":{"ok":true}}', 200, "application/json");
  const query = page.waitForResponse(`${base}/gql`);
  if (kind === "main") await page.goto(base + path);
  else
    await page.evaluate((src) => {
      const frame = document.createElement("iframe");
      frame.src = src;
      document.body.append(frame);
    }, path);
  await query;
  await monitor.settle();
  const { counts, details } = monitor.take();
  expect(counts).toMatchObject({ graphql_checked: 1, graphql_during_load: 1, http: 0 });
  expect(details).toEqual([]);
});

test("unsettled requests and frames block one batch and a late HTTP failure remains unassigned", async () => {
  let reply: ServerResponse | undefined;
  serve("/home", '<iframe src="/slow"></iframe>');
  routes.set("/slow", () => {});
  routes.set("/rest", (res) => {
    reply = res;
  });
  routes.set("/graphql", () => {});
  await page.goto(`${base}/home`, { waitUntil: "domcontentloaded" });
  await page.evaluate(() => {
    void fetch("/rest");
    void fetch("/graphql");
  });
  await monitor.settle();
  expect(monitor.take().counts).toMatchObject({
    frame_load_incomplete: 1,
    incomplete_requests: 1,
    graphql_incomplete: 1,
    incomplete_pending: 1,
  });
  monitor.begin("other");
  const late = page.waitForResponse(`${base}/rest`);
  reply?.writeHead(500).end();
  await late;
  await monitor.settle();
  expect(monitor.take().counts).toMatchObject({ http: 0, unassigned_http: 1, graphql_checked: 0 });
}, 8000);
test("an unexpected subresource 401 is recorded without interrupting the application session", async () => {
  await page.goto(`${base}/orders`);
  serve("/account", "", 401);
  monitor.begin("access");
  await page.evaluate(() => fetch("/account").then((r) => r.status));
  await monitor.check();
  expect(monitor.take().counts).toMatchObject({ http: 1 });
  expect(monitor.expired).toBe(false);
  expect(page.context().pages()).toEqual([page]);
  expect(received).not.toContain("/");
});

test("a sign-in redirect back into the app expires the action without a second request", async () => {
  routes.set("/login", (res) => res.writeHead(302, { location: "/home" }).end());
  monitor.advance("step 1", "goto");
  await page.goto(`${base}/login`);
  await expect(monitor.check()).rejects.toThrow(/login.*step 1/);
  expect(monitor.expired).toBe(true);
  expect(received).not.toContain("/");
});
test("a direct 401 on navigation expires without verification", async () => {
  serve("/restricted", "restricted", 401);
  await page.goto(`${base}/restricted`);
  await expect(monitor.check()).rejects.toThrow(/HTTP 401/);
  expect(monitor.expired).toBe(true);
  expect(received).not.toContain("/");
});
test("a managed tab is separate from the page, and a tab a person opens stops the run but stays open", async () => {
  await page.goto(base);
  await monitor.withManagedTab(async () => {
    await (await page.context().newPage()).close();
  });
  await monitor.check();
  const own = await page.context().newPage();
  await expect(monitor.check()).rejects.toThrow(/may not close/);
  expect(own.isClosed()).toBe(false);
});
const local = (): string => base.replace("127.0.0.1", "localhost");
test("a foreign frame cannot turn a first-party GraphQL check into startup traffic", async () => {
  await page.goto(base);
  await monitor.settle();
  serve("/gql", '{"data":{"ok":true}}', 200, "application/json");
  await page.evaluate(async (url) => {
    const frame = document.createElement("iframe");
    frame.src = url;
    await new Promise<void>((resolve) => {
      frame.onload = () => resolve();
      document.body.append(frame);
    });
    await fetch("/gql");
  }, `${local()}/foreign`);
  await monitor.settle();
  const { counts } = monitor.take();
  expect(counts.graphql_checked).toBe(1);
  expect(counts).not.toHaveProperty("graphql_during_load");
});
test.each<[string, () => string, Record<string, number>, RegExp]>([
  ["an application page", () => "/orders/42", { tab_closed: 1 }, /^tab \/orders\/:id 200$/m],
  ["a missing page", () => "/gone", { tab_closed: 1 }, /^tab \/gone 404$/m],
  ["an empty print window", () => "", { tab_closed: 1 }, /^tab about$/m],
  ["a file made by the page", () => "blob:", { tab_closed: 1, popup_blob_seen: 1 }, /^tab blob 200$/m],
  [
    "another address",
    () => `${local()}/a/9912345`,
    { popup: 1 },
    /^blocked tab http:\/\/localhost:\d+\/a\/\[withheld\] 200$/m,
  ],
  ["a sign-in page", () => "/login", { popup: 1 }, /^blocked tab .*\/login 200$/m],
])("%s opened by the page is recorded and closed, and the run continues", async (_, url, counts, row) => {
  serve("/gone", "no", 404);
  await page.goto(base);
  await page.evaluate((path) => {
    const file = () => URL.createObjectURL(new Blob(["x"], { type: "text/html" }));
    window.open(path === "blob:" ? file() : path);
  }, url());
  await monitor.settle();
  await monitor.check();
  expect(page.context().pages()).toEqual([page]);
  const seen = monitor.take();
  expect(seen.counts).toMatchObject(counts);
  expect(
    Object.keys(seen.counts)
      .filter((k) => /tab|popup/.test(k))
      .sort(),
  ).toEqual(Object.keys(counts).sort());
  expect(seen.tabs.join()).toMatch(row);
});
test("a tab from the page of a visible browser is left alone between calls, and a flood stops the run", async () => {
  await monitor.close();
  monitor = new Monitor(page, config("headless=false"), root);
  await page.goto(base);
  await page.evaluate(() => void window.open("/orders"));
  await expect.poll(() => page.context().pages().length).toBe(2);
  await expect(monitor.check()).rejects.toThrow(/may not close/);
  expect(page.context().pages()).toHaveLength(2);
  await page.context().pages()[1]?.close();
  await monitor.close();
  monitor = new Monitor(page, config(), root);
  monitor.begin("orders");
  await page.evaluate(() => {
    for (let i = 0; i < 6; i++) window.open("/orders");
  });
  await expect.poll(() => monitor.stopped).toBe(true);
}, 15000);
test("a requested tab that never appears is counted without stopping the run", async () => {
  routes.set("/never", () => {});
  await page.goto(base);
  await page.evaluate(() => void window.open("/never"));
  await monitor.settle();
  await monitor.check();
  expect(monitor.take().counts).toMatchObject({ popup: 1 });
}, 10000);
test.each([
  ["accept=delete order", ["Delete  ORDER 4 of 12?"], [true], { dialog_expected: 1 }, true],
  ["accept", ["Any text"], [true], { dialog_expected: 1 }, true],
  ["dismiss", ["Discard?"], [false], { dialog_expected: 1 }, true],
  ["accept=delete order", ["Delete all customers?"], [false], { dialog: 1 }, false],
  [
    "accept=delete",
    ["Delete one?", "Delete the rest?"],
    [true, false],
    { dialog_expected: 1, dialog: 1 },
    true,
  ],
  ["accept", [], [], { dialog_missing: 1 }, true],
  [undefined, ["Delete?"], [false], { dialog: 1 }, true],
] as const)("rule %s for dialogs %j", async (rule, texts, answers, counts, matched) => {
  await page.goto(base);
  monitor.expectDialog(rule);
  touch();
  expect(await page.evaluate((all) => all.map((text) => confirm(text)), texts)).toEqual(answers);
  expect(await monitor.dialogMatched()).toBe(matched);
  const seen = monitor.take();
  expect(Object.fromEntries(Object.entries(seen.counts).filter(([k]) => k.startsWith("dialog")))).toEqual(
    counts,
  );
  expect(seen.dialogs).toHaveLength(texts.length);
  if (texts[0]) expect(seen.dialogs[0]).toContain(`${answers[0] ? "accepted" : "dismissed"}: `);
});
test.each([
  ["Send 12345678 to ann@example.test with token=abc123?", "Send [masked] to [masked] with [masked]"],
  ["Charge 4111 1111 1111 1111 or 123-45-6789?", "Charge [masked] or [masked]?"],
  ["Call (555) 123-4567 on 2026-12-28 about order 42?", "Call [masked] on 2026-12-28 about order 42?"],
])("recorded dialog text %s hides private values", async (text, shown) => {
  await page.goto(base);
  await page.evaluate((message) => alert(message), text);
  expect(monitor.take().dialogs[0]).toContain(`alert dismissed: ${shown}`);
});
test("an accepted prompt keeps the answer the page suggested", async () => {
  await page.goto(base);
  monitor.expectDialog("accept=rename");
  touch();
  expect(await page.evaluate(() => prompt("Rename the order", "Order 7"))).toBe("Order 7");
});
test("a dialog inside an opened tab is dismissed, counted and recorded", async () => {
  serve("/noisy", "<script>setTimeout(()=>alert('Report failed'),50)</script><img src='/slow.png'>");
  routes.set("/slow.png", (res) => setTimeout(() => res.end(), 400));
  await page.goto(base);
  await page.evaluate(() => void window.open("/noisy"));
  await monitor.settle();
  const { counts, dialogs } = monitor.take();
  expect(counts).toMatchObject({ dialog: 1, tab_closed: 1 });
  expect(dialogs[0]).toContain("alert dismissed: Report failed");
});
test("a tab that moves to another site while it is pictured keeps no picture and needs explaining", async () => {
  await monitor.close();
  monitor = new Monitor(page, config(), root, Date.now, async (tab) => {
    await tab.goto(`${local()}/away`);
    return () => "saved picture";
  });
  monitor.begin("orders");
  await page.goto(base);
  await page.evaluate(() => void window.open("/orders"));
  await monitor.settle();
  const { counts, tabs } = monitor.take();
  expect(counts).toMatchObject({ popup: 1 });
  expect(counts).not.toHaveProperty("tab_closed");
  expect(tabs[0]).toMatch(/^blocked tab http:\/\/localhost:\d+\/away 200$/m);
});
test("personal approval binds startup console text, script, frame, argument shape and load phase", async () => {
  const load = async (code: string) => {
    serve("/noisy", "<script src='/app.js?v=2'></script>");
    serve("/app.js", `console.error(${code})`, 200, "application/javascript");
    monitor.begin("orders");
    monitor.advance("step 1", "goto");
    await page.goto(`${base}/noisy`);
    await monitor.settle();
    return monitor.take();
  };
  const first = await load("'Acme 41 load failed'");
  expect(first.details[0]?.message).toBe("Acme 41 load failed");
  const grant = String(first.details[0]?.grant);
  expect(grant).toMatch(/^[a-f0-9]{64}$/);
  expect(first.counts.console).toBe(1);
  const cfgPath = join(root, ".dokimos/config.toml");
  writeFileSync(cfgPath, `[app]\nbase_url="${base}"\nknown_startup_errors=["Acme 41 load failed"]\n`, {
    mode: 0o600,
  });
  trustWorkspace(root);
  await monitor.close();
  monitor = new Monitor(page, loadConfig(cfgPath), root);
  const approved = await load("'Acme 41 load failed'");
  expect(approved.counts).toMatchObject({ approved_notice: 1, console: 0 });
  expect(approved.errors).toEqual([]);
  expect(approved.details[0]?.kind).toBe("notice");
  const other = await load("'Acme 42 load failed'");
  expect(other.details[0]?.message).toBe("Acme 42 load failed");
  expect(other.counts.console).toBe(1);
  monitor.begin("order2");
  monitor.advance("step 1", "click");
  await page.goto(`${base}/noisy`);
  await monitor.settle();
  expect(monitor.take().details[0]).not.toHaveProperty("grant");
});
test("only enabled raw console storage contains unmasked secrets and remains owner-only", async () => {
  const log = join(root, ".dokimos/runs/orders/console-raw.jsonl");
  await page.goto(base);
  const rawMessage =
    "TypeError: Cannot read properties of undefined for alice@acme.example Bearer secretTok123 at /home/alice/app.ts card 4111-2222-3333-4444";
  const report = async () => {
    await page.evaluate((msg) => console.error(msg), rawMessage);
    await monitor.settle();
    const result = monitor.take();
    const serialized = JSON.stringify(result);
    expect(result.details[0]?.message).toContain("TypeError: Cannot read properties of undefined");
    expect(serialized).not.toMatch(/alice@acme\.example|secretTok123|\/home\/alice|4111-2222-3333-4444/);
    expect(result.counts.console).toBe(1);
  };
  await report();
  expect(existsSync(log)).toBe(false);
  await monitor.close();
  monitor = new Monitor(page, config("keep_raw_console=true"), root);
  monitor.begin("orders", "first");
  await report();
  expect(statSync(log).mode & 0o777).toBe(0o600);
  expect(JSON.parse(readFileSync(log, "utf8"))).toMatchObject({
    batch: "first",
    text: rawMessage,
    kind: "console",
    index: 1,
  });
  chmodSync(log, 0o644);
  monitor.begin("orders", "next");
  await report();
  expect(readFileSync(log, "utf8")).not.toContain("next");
});
test("network diagnostics redact variables and PII while keeping error context, and completion outside a batch stays separate", async () => {
  serve(
    "/graphql",
    JSON.stringify({
      errors: [{ message: "failed for user@acme.example" }, { message: "network error ".repeat(20) }],
    }),
    200,
    "application/json",
  );
  await page.goto(base);
  await page.evaluate(() =>
    fetch("/graphql", {
      method: "POST",
      body: JSON.stringify({ query: "query Inventory { total }", variables: { name: "private-value" } }),
    }),
  );
  await monitor.settle();
  const summary = monitor.take();
  expect(summary.details[0]).toMatchObject({
    kind: "graphql",
    operation: "Inventory",
    operation_kind: "query",
    reason: "errors",
    message: expect.stringMatching(/^failed for \[masked\] \| network error /),
  });
  expect(summary.details[0]?.message).toHaveLength(200);
  expect(JSON.stringify(summary)).not.toMatch(/private-value|user@acme\.example/);
  await page.evaluate(() => console.error("background"));
  monitor.begin("next");
  await monitor.settle();
  expect(monitor.take().counts).toMatchObject({ console: 0, unassigned_console: 1 });
});
const api = { method: "PATCH", path: "/api/orders/:id", status: 200 } as const;
test.each([true, false])("binds an opaque API path after admission traffic, same record=%s", async (same) => {
  const path = "/v1.2/api/orders/ord_17";
  const incidental = same ? path : "/v1.2/api/orders/ord_99";
  serve("/orders/ord_17", `<button onclick="fetch('${path}',{method:'PATCH'})">Save</button>`);
  serve(path, "saved");
  serve(incidental, "available");
  await page.goto(`${base}/orders/ord_17`);
  const result = await monitor.observeApi(
    { ...api, path: "/v1.2/api/orders/:id" },
    async () => {
      await page.evaluate(async (url) => (await fetch(url)).text(), incidental);
      return "/orders/:id";
    },
    async () => {
      await page.getByRole("button", { name: "Save" }).click();
    },
  );
  expect(result).toEqual(same ? { gap: "ambiguous" } : { status: 200 });
});

test.each([
  ["fetch('/api/orders/17',{method:'PATCH'})", 200],
  ["fetch('/api/orders/17',{method:'PATCH'});fetch('/api/orders/17',{method:'PATCH'})", "ambiguous"],
  ["fetch('/api/orders/17?detail=1',{method:'PATCH'})", "unattributed"],
  ["fetch('/api/orders/19',{method:'PATCH'})", "incomplete"],
  ["setTimeout(()=>fetch('/api/orders/17',{method:'PATCH'}),150)", 200],
] as const)("attribute only one completed fetch following a trusted click (%s)", async (script, expected) => {
  serve("/orders/17", `<button onclick="${script}">Save</button>`);
  serve("/api/orders/17", "unrelated receipt");
  await page.goto(`${base}/orders/17`);
  const result = await monitor.observeApi(api, "/orders/:id", async () => {
    await page.locator("button").click();
  });
  expect(result).toEqual(typeof expected === "number" ? { status: expected } : { gap: expected });
  expect(received.filter((path) => path.startsWith("/api/orders/"))).toHaveLength(
    expected === "ambiguous" ? 2 : 1,
  );
});
test("readback and body expectations are explicit gaps before dispatch", async () => {
  await page.goto(`${base}/orders/17`);
  const calls: number[] = [];
  for (const requires of ["readback", "json", "graphql"] as const) {
    const result = await monitor.observeApi({ ...api, requires }, "/orders/:id", async () => {
      calls.push(1);
    });
    expect(result.gap).toMatch(/disabled|separate check/);
  }
  expect(calls).toEqual([]);
  expect(received.filter((path) => path.startsWith("/api/"))).toEqual([]);
});
test("a matching redirect or an already-pending request cannot prove the saved status", async () => {
  serve("/orders/17", `<button onclick="fetch('/api/orders/17',{method:'PATCH'})">Save</button>`);
  routes.set("/api/orders/17", (res) => res.writeHead(307, { location: "/moved" }).end());
  await page.goto(`${base}/orders/17`);
  const click = async () => {
    await page.locator("button").click();
  };
  expect(await monitor.observeApi(api, "/orders/:id", click)).toEqual({ gap: "redirect" });
  let release: ServerResponse | undefined;
  routes.set("/api/orders/17", (res) => {
    if (!release) release = res;
    else res.end();
  });
  const pending = page.waitForRequest(`${base}/api/orders/17`);
  await page.evaluate(() => {
    void fetch("/api/orders/17", { method: "PATCH" });
  });
  await pending;
  const result = await monitor.observeApi(api, "/orders/:id", async () => {
    release?.end();
    await click();
  });
  expect(result.gap).toBeTruthy();
});
test("an isolated scan keeps focus, document, input values and page globals unchanged", async () => {
  serve(
    "/scan",
    `<!doctype html><html lang="en"><head><title>Order</title></head><body><input aria-label="Name" value="private-sample"><button></button><script>window.axe="untrusted";document.querySelector('input').focus()</script></body></html>`,
  );
  await page.goto(`${base}/scan`);
  const state = () =>
    page.evaluate(() => [
      document.documentElement.outerHTML,
      document.activeElement?.tagName,
      scrollY,
      Reflect.get(window, "axe"),
    ]);
  const before = await state();
  const result = await monitor.scan({ required: "button-name" });
  expect(result).toMatchObject({ scope: "document", version: "4.14.1", gap: "" });
  expect(result.rules).toEqual(
    expect.arrayContaining([
      expect.objectContaining({ rule: "button-name", outcome: "violation", count: 1 }),
    ]),
  );
  expect(JSON.stringify(result)).not.toMatch(/private-sample|untrusted|Name/);
  expect(await state()).toEqual(before);
  expect(received.filter((path) => path !== "/scan" && path !== "/favicon.ico")).toEqual([]);
});
test.each([
  ["<iframe id='panel' src='/panel'></iframe>", {}, "frames omitted"],
  ["<iframe id='panel' src='/panel'></iframe>", { frames: ["#panel"], region: "dialog" }, ""],
  ["<iframe sandbox id='panel' src='/panel'></iframe>", { frames: ["#panel"] }, "unavailable"],
  ["<dialog open></dialog><dialog open></dialog>", { region: "dialog" }, "unavailable"],
  [
    "<section id='cart'><button>Save</button></section><iframe sandbox srcdoc='<iframe></iframe>'></iframe>",
    { region: "#cart" },
    "",
  ],
  [
    "<section id='cart'><div id='host'></div></section><script>host.attachShadow({mode:'closed'}).innerHTML='<iframe></iframe>'</script>",
    { region: "#cart" },
    "frames omitted",
  ],
] as const)(
  "scan only the requested scope, accounting for unscanned frames (%s, %o)",
  async (html, check, gap) => {
    serve("/scan", html);
    serve("/panel", "<dialog open><button></button></dialog>");
    await page.goto(`${base}/scan`);
    const result = await monitor.scan(check);
    expect(result.gap).toBe(gap);
    if ("frames" in check && gap === "") {
      expect(result.scope).toBe("#panel > dialog");
      expect(result.rules.find((row) => row.rule === "button-name")?.outcome).toBe("violation");
    }
  },
);
const child = "<iframe id=child src='/child'></iframe>";
const outside = `<div slot=other>${child}</div>`;
const shadowHost = (shadow: string, content = "") =>
  `<x-row><template shadowrootmode=open>${shadow}</template>${content}</x-row>`;
const panel = (content: string) =>
  shadowHost(
    "<section id=cart><button>Save</button><slot></slot></section><slot name=other></slot>",
    content,
  );

test.each([
  [
    "an ordinary descendant",
    `<section id=cart><button>Save</button>${child}</section>`,
    [],
    "frames omitted",
  ],
  ["a projected frame", panel(child), [], "frames omitted"],
  ["a projected wrapper", panel(`<div>${child}</div>`), [], "frames omitted"],
  ["an opaque frame", panel("<iframe sandbox src='/child'></iframe>"), [], "frames omitted"],
  ["nested slots", shadowHost(panel("<slot></slot>"), child), [], "frames omitted"],
  ["an open shadow tree", panel(shadowHost(child)), [], "frames omitted"],
  ["too many ancestors", panel("<div>".repeat(64) + child + "</div>".repeat(64)), [], "unavailable"],
  ["a sibling slot", panel(outside), [], ["passed"]],
  ["an unnamed slotted control", panel(`<button></button>${outside}`), [], ["passed", "violation"]],
  ["an explicitly selected frame", panel(child), ["#child"], ["violation"]],
] as const)("a required scan respects the selected area with %s", async (_, content, frames, expected) => {
  serve("/scan", `<!doctype html><link rel=icon href="data:,">${content}`);
  serve("/child", "<section id=cart><button></button></section>");
  await page.goto(`${base}/scan`);
  const result = await monitor.scan({ region: "#cart", required: "button-name", frames });
  const buttons = result.rules.filter((row) => row.rule === "button-name");
  expect(result.gap || buttons.map((row) => row.outcome).sort()).toEqual(expected);
  expect(received).toEqual(["/scan", "/child"]);
});
test("a UI state replaced during a checkpoint is unable to earn scan credit", async () => {
  serve("/scan", "<dialog open><button>Save</button></dialog>");
  await page.goto(`${base}/scan`);
  const result = await monitor.scan({ region: "dialog" }, async () => {
    await page.evaluate(() => {
      const root = document.querySelector("dialog");
      if (root) root.replaceWith(root.cloneNode(true));
    });
  });
  expect(result.gap).toBe("changed state");
});

test("handoff counts only new background requests once", async () => {
  await page.goto(base);
  routes.set("/slow", () => {});
  routes.set("/graphql", () => {});
  monitor.take();
  await Promise.all([
    page.waitForRequest(`${base}/slow`),
    page.waitForRequest(`${base}/graphql`),
    page.evaluate(() => {
      void fetch("/slow");
      void fetch("/graphql");
    }),
  ]);
  expect(monitor.checkpoint()).toEqual({ incomplete_requests: 2, unassigned_graphql: 1 });
  expect(monitor.checkpoint()).toEqual({});
});

const query = { query: "query Inventory { total }" };
const data = { data: { total: 5 } };
const failure = { errors: [{ message: "failed for violet@sparrow.example" }] };

async function exchange(request: unknown, response: unknown) {
  serve("/gql", JSON.stringify(response), 200, "application/json");
  await page.goto(base);
  await monitor.settle();
  await page.evaluate(
    (body) => fetch("/gql", { method: "POST", body }).then((r) => r.text()),
    JSON.stringify(request),
  );
  await monitor.settle();
  return monitor.take();
}

test.each<[string, unknown, unknown]>([
  ["missing result", [query, query], [failure]],
  ["extra result", query, [data, failure]],
  ["single reply to a batch", [query], failure],
  ["batch reply to a single operation", query, [failure]],
  ["empty batch", [], failure],
  ["over 100 requests", Array(101).fill(query), [failure, ...Array(100).fill(data)]],
  ["oversized request", { ...query, variables: { value: "x".repeat(262144) } }, failure],
  ["missing operation", [query, null], [data, failure]],
  ["empty operation", [query, {}], [data, failure]],
  ["malformed query", { query: "query Broken {" }, failure],
  ["unknown selection", { ...query, operationName: "Other" }, failure],
  ["invalid variables", { ...query, variables: [] }, failure],
  ["invalid persisted operation", { operationName: "not an operation" }, failure],
  ["malformed persisted query", { operationName: "Inventory", extensions: { persistedQuery: {} } }, failure],
  ["malformed first result", [query, query], [null, failure]],
  ["malformed last result", [query, query], [failure, {}]],
  ["incremental batch member", [query, query], [data, { ...failure, hasNext: true }]],
  ["invalid data beside an error", query, { ...failure, data: [] }],
  ["invalid extensions beside an error", query, { ...failure, extensions: [] }],
  ["invalid error beside a known one", query, { errors: [null, ...failure.errors] }],
])("GraphQL %s leaves one gap and keeps the known error", async (_, request, response) => {
  const seen = await exchange(request, response);
  expect(seen.counts).toMatchObject({
    graphql_checked: 0,
    graphql_incomplete: 1,
    incomplete_unexpected_shape: 1,
    graphql_errors: 1,
  });
  expect(seen.details).toMatchObject([
    { kind: "graphql", reason: "unexpected_shape", message: "failed for [masked]" },
  ]);
  expect(JSON.stringify(seen)).not.toMatch(/violet|sparrow/);
  expect(seen.errors).toHaveLength(1);
});

test.each<[string, unknown]>([
  ["missing message", { data: null, errors: [{}] }],
  ["invalid message", { data: {}, errors: [{ message: 5 }] }],
  ["invalid error", { errors: [null] }],
  ["empty error list", { data: {}, errors: [] }],
  ["hasNext false", { ...data, hasNext: false }],
  ["pending entries", { ...data, pending: [{ id: "0", path: ["items"] }] }],
  ["incremental entries", { ...data, incremental: [{ items: [{}] }] }],
  ["completed entries", { ...data, completed: [{ id: "0" }] }],
  ["empty batch", []],
  ["too many rows", [failure, ...Array(10000).fill(data)]],
])("GraphQL reply with %s earns no check or guessed errors", async (_, response) => {
  const { counts } = await exchange(query, response);
  expect(counts).toMatchObject({
    graphql_checked: 0,
    graphql_incomplete: 1,
    incomplete_unexpected_shape: 1,
    graphql_errors: 0,
  });
});

test.each<[string, unknown, unknown]>([
  ["single result", query, data],
  ["one-item batch", [query], [data]],
  ["persisted operation", { operationName: "Inventory" }, data],
  ["persisted hash", { extensions: { persistedQuery: { version: 1, sha256Hash: "a".repeat(64) } } }, data],
  ["bounded batch", Array(100).fill(query), Array(100).fill(data)],
  ["mixed batch", [query, { query: "mutation Count { add }" }], [data, data]],
])("GraphQL %s earns one check per complete reply", async (_, request, response) => {
  const { counts } = await exchange(request, response);
  expect(counts).toMatchObject({ graphql_checked: 1, graphql_incomplete: 0, graphql_errors: 0 });
});

test.each([
  {
    name: "supported",
    metadata: {
      path: ["privateField", 0, "_code"],
      locations: [{ line: 1, column: 42 }],
      extensions: { pending: true, privateLabel: "secret" },
      extra: "customText",
    },
    checked: 1,
  },
  { name: "non-list path", metadata: { path: 3 } },
  { name: "non-field name", metadata: { path: ["bad-name"] } },
  { name: "negative index", metadata: { path: ["privateField", -1] } },
  { name: "unsafe index", metadata: { path: ["privateField", Number.MAX_SAFE_INTEGER + 1] } },
  { name: "non-list locations", metadata: { locations: {} } },
  { name: "zero line", metadata: { locations: [{ line: 0, column: 42 }] } },
  { name: "fractional column", metadata: { locations: [{ line: 1, column: 0.5 }] } },
  { name: "invalid extensions", metadata: { extensions: [] } },
])("GraphQL $name error metadata preserves both filtered messages", async ({ metadata, checked = 0 }) => {
  const row = {
    ...data,
    extra: "customText",
    errors: [{ message: "network failed", ...metadata }, ...failure.errors],
  };
  const seen = await exchange([query, query], [data, row]);
  expect(seen.counts).toMatchObject({
    graphql_checked: checked,
    graphql_incomplete: 1 - checked,
    graphql_errors: 2,
  });
  expect(seen.details).toMatchObject([
    {
      kind: "graphql",
      reason: checked ? "errors" : "unexpected_shape",
      message: "network failed | failed for [masked]",
    },
  ]);
  expect(JSON.stringify(seen)).not.toMatch(
    /violet|sparrow|privateField|privateLabel|secret|customText|_code|column|locations/,
  );
});

test("two GET query parameters cannot share one GraphQL result", async () => {
  serve("/gql", JSON.stringify(data), 200, "application/json");
  await page.goto(base);
  await page.evaluate(() => fetch("/gql?query={count}&query={total}").then((r) => r.text()));
  await monitor.settle();
  const { counts } = monitor.take();
  expect(counts).toMatchObject({ graphql_checked: 0, graphql_incomplete: 1, incomplete_unexpected_shape: 1 });
  expect(counts).not.toHaveProperty("graphql_during_load");
});

test("network details distinguish unfinished from unreadable GraphQL", async () => {
  await page.goto(base);
  routes.set("/slow", () => {});
  serve("/gql", "loading");
  serve("/graphql", "not JSON", 200, "application/json");
  await page.evaluate(async () => {
    await Promise.all([fetch("/graphql"), fetch("/gql")]);
  });
  await monitor.settle();
  await Promise.all([
    page.waitForRequest(`${base}/slow`),
    page.evaluate(() => {
      void fetch("/slow");
    }),
  ]);
  const missing = monitor.take().details.map((r) => r.reason);
  expect(missing).toContain("pending at cutoff");
  expect(missing).toContain("unsupported_content");
  expect(missing).toContain("unreadable_json");
  expect(monitor.checkpoint()).toEqual({});
});

function touch() {
  monitor.gesture("start");
  monitor.gesture("end");
}
const alerts = "query Alerts($after:String,$at:String,$region:String){alerts{id}}";
type Query = { query?: string; operationName?: string; variables?: Record<string, unknown> };
async function polling(settings = "") {
  let ahead = 0;
  const now = () => Date.now() + ahead;
  await monitor.close();
  monitor = new Monitor(page, config("", settings), root, now);
  await page.goto(base);
  const answer = () => serve("/graphql", '{"data":{"ok":true}}', 200, "application/json");
  answer();
  const send = async (body: Query, { wait = 5000, act = false, hang = false, keep = false } = {}) => {
    ahead += wait;
    if (act) touch();
    if (hang && !keep) routes.set("/graphql", () => {});
    const variables = { at: new Date(now()).toISOString(), ...body.variables };
    const sent = () => received.filter((path) => path === "/graphql").length;
    const before = sent();
    const seen = page.waitForRequest(`${base}/graphql`);
    const done = page.evaluate(
      (data) => {
        const reply = fetch("/graphql", { method: "POST", body: JSON.stringify(data) }).then((r) => r.text());
        return Reflect.get(data, "hang") ? undefined : reply;
      },
      { ...body, variables, hang },
    );
    await Promise.all([seen, done]);
    await expect.poll(sent).toBeGreaterThan(before);
    if (!hang) await monitor.settle();
  };
  const skip = (ms: number) => {
    ahead += ms;
  };
  return { send, skip };
}
test.each([
  ["between calls", false, [5000, 5000]],
  ["only during quick back-to-back calls", true, [1200, 1900]],
] as const)("a poll seen %s stays out of the case, whatever its time and cursor", async (_, busy, waits) => {
  const { send } = await polling();
  for (const [i, wait] of waits.entries()) {
    if (busy) {
      monitor.begin("orders");
      touch();
    }
    await send({ query: alerts, variables: { after: `page${i}` } }, { wait });
    if (busy) monitor.take();
  }
  monitor.begin("orders");
  await send({ query: alerts, variables: { after: "c" } }, { hang: true });
  const start = Date.now();
  await monitor.settle();
  expect(Date.now() - start).toBeLessThan(1000);
  const { counts } = monitor.take();
  expect(counts).toMatchObject({ background_incomplete: 1, graphql_incomplete: 0 });
  expect(counts).not.toHaveProperty("incomplete_pending");
  monitor.begin("orders");
  await send({ query: alerts }, { hang: true });
  await page.goto(base);
  const left = monitor.take().counts;
  expect(left).toMatchObject({ background_incomplete: 1, graphql_incomplete: 0 });
  expect(left).not.toHaveProperty("incomplete_failed");
});
test.each([
  ["a mutation", { query: "mutation Ping{ping}" }, {}, false],
  ["a query with a new filter", { query: alerts, variables: { region: "west" } }, {}, false],
  ["the next page right after a click", { query: alerts, variables: { after: "z" } }, { act: true }, false],
  ["a persisted query of unknown kind", { operationName: "Alerts" }, {}, false],
  ["a poll in a batch that requires GraphQL", { query: alerts }, {}, true],
] as [string, Query, { act?: boolean }, boolean][])(
  "%s still counts when unfinished",
  async (_, body, options, required) => {
    const { send } = await polling();
    const { query = "", operationName } = body;
    for (let i = 0; i < 3; i++)
      await send(query.startsWith("mutation") || operationName ? body : { query: alerts });
    monitor.begin("orders", "orders", required);
    await send(body, { ...options, hang: true });
    await monitor.settle();
    const { counts } = monitor.take();
    expect(counts).toMatchObject({ graphql_incomplete: 1, incomplete_pending: 1 });
    expect(counts).not.toHaveProperty("background_incomplete");
  },
);
type Send = Awaited<ReturnType<typeof polling>>["send"];
const known = async (send: Send) => {
  for (let i = 0; i < 3; i++) await send({ query: alerts });
};
test.each<[string, (send: Send) => Promise<void>, (send: Send) => Promise<void>]>([
  [
    "a refetch right after every action",
    async (send) => {
      for (let i = 0; i < 4; i++) await send({ query: alerts }, { act: true });
    },
    (send) => send({ query: alerts }, { act: true, hang: true }),
  ],
  [
    "a refetch on a timer after every action",
    async (send) => {
      for (let i = 0; i < 4; i++) {
        touch();
        await send({ query: alerts }, { wait: 1300 });
      }
    },
    (send) => {
      touch();
      return send({ query: alerts }, { wait: 1300, hang: true });
    },
  ],
  [
    "a refetch that looks like a known poll",
    known,
    (send) => send({ query: alerts }, { act: true, hang: true }),
  ],
  [
    "a request sent while a click still waits for its button",
    known,
    (send) => {
      monitor.gesture("start");
      return send({ query: alerts }, { wait: 1500, hang: true });
    },
  ],
])("%s still counts when unfinished", async (_, before, final) => {
  const { send } = await polling();
  await before(send);
  monitor.begin("orders");
  await final(send);
  await monitor.settle();
  expect(monitor.take().counts).toMatchObject({ graphql_incomplete: 1, incomplete_pending: 1 });
});
test("loading every page after one click stays tied to that click", async () => {
  await polling();
  let served = 0;
  routes.set("/graphql", (res) => {
    if (++served < 5)
      setTimeout(
        () => res.writeHead(200, { "content-type": "application/json" }).end('{"data":{"a":1}}'),
        400,
      );
  });
  monitor.begin("orders");
  touch();
  await page.evaluate((query) => {
    void (async () => {
      for (let after = 0; after < 5; after++) {
        await fetch("/graphql", { method: "POST", body: JSON.stringify({ query, variables: { after } }) });
        await new Promise((resolve) => setTimeout(resolve, 60));
      }
    })();
  }, alerts);
  await expect.poll(() => served, { timeout: 5000 }).toBe(5);
  await monitor.settle();
  expect(monitor.take().counts).toMatchObject({ graphql_incomplete: 1, graphql_checked: 4 });
}, 10000);
test("a REST poll is matched on every repeated parameter", async () => {
  const { skip } = await polling();
  serve("/orders", "[]");
  const load = async (query: string) => {
    skip(5000);
    await Promise.all([
      page.waitForRequest((r) => r.url().includes("/orders?")),
      page.evaluate((path) => void fetch(path), `/orders?${query}`),
    ]);
    await monitor.settle();
  };
  for (let i = 0; i < 2; i++) await load("status=open&status=late");
  routes.set("/orders", () => {});
  monitor.begin("orders");
  await load("status=open&status=late");
  await load("status=paid&status=late");
  expect(monitor.take().counts).toMatchObject({ background_incomplete: 1, incomplete_requests: 1 });
}, 10000);
test("a poll with an unreadable stream keeps its reason next to its count", async () => {
  const { send } = await polling();
  await known(send);
  routes.set("/graphql", (res) => {
    res.writeHead(200, { "content-type": "multipart/mixed" }).write("part");
  });
  monitor.begin("orders");
  await Promise.all([
    page.waitForResponse(`${base}/graphql`),
    send({ query: alerts, variables: { after: "z" } }, { hang: true, keep: true }),
  ]);
  await monitor.settle();
  const { counts } = monitor.take();
  expect(counts).toMatchObject({ graphql_incomplete: 1, incomplete_unsupported_content: 1 });
  expect(counts).not.toHaveProperty("background_incomplete");
});
test("queries that follow or run beside a slow save are tied to it, not taken for polls", async () => {
  const { send } = await polling();
  const save = { query: "mutation Save{save}" };
  for (let i = 0; i < 2; i++) {
    routes.set("/graphql", (res) => setTimeout(() => res.end("{}"), 1100));
    touch();
    await Promise.all([
      page.waitForEvent("requestfinished"),
      page.evaluate((body) => void fetch("/graphql", { method: "POST", body }), JSON.stringify(save)),
    ]);
    serve("/graphql", '{"data":{"ok":true}}', 200, "application/json");
    await send({ query: alerts }, { wait: 0 });
  }
  await send(save, { act: true, hang: true });
  serve("/graphql", '{"data":{"ok":true}}', 200, "application/json");
  for (let i = 0; i < 2; i++) await send({ query: alerts });
  monitor.begin("orders");
  await send({ query: alerts }, { hang: true });
  await monitor.settle();
  expect(monitor.take().counts).toMatchObject({ graphql_incomplete: 1 });
}, 15000);
test.each([false, true])(
  "exempt child startup keeps a later checked reply with required=%s",
  async (required) => {
    const { send } = await polling('background_operations=["Audit*"]');
    monitor.begin("orders", "orders", required);
    serve("/home", '<iframe src="/child"></iframe>');
    serve(
      "/child",
      `<script>
    fetch("/gql", {method:"POST", body:JSON.stringify({query:"mutation AuditView{log}"})});
    fetch("/graphql", {method:"POST", body:JSON.stringify({query:"subscription Live{alert}"})});
  </script>`,
    );
    serve("/gql", JSON.stringify(failure), 503, "application/json");
    await Promise.all([
      page.waitForResponse(`${base}/gql`),
      page.waitForResponse(`${base}/graphql`),
      page.goto(`${base}/home`),
    ]);
    await monitor.settle();
    await send({ query: alerts }, { act: true });
    const { counts } = monitor.take();
    expect(counts).toMatchObject({
      background_failed: 1,
      graphql_checked: 1,
      graphql_incomplete: 0,
      graphql_errors: 0,
      http: 0,
    });
    expect(counts).not.toHaveProperty("graphql_during_load");
  },
);

test("listed operations and subscriptions never block, even unfinished, failed or in a required batch", async () => {
  const { send } = await polling('background_operations=["Audit*"]');
  monitor.begin("orders", "orders", true);
  await send({ query: "mutation AuditView{log}" }, { act: true, hang: true });
  await send({ query: "subscription Live{alert}" }, { act: true, hang: true });
  const start = Date.now();
  await monitor.settle();
  expect(Date.now() - start).toBeLessThan(1000);
  routes.set("/graphql", (res) => {
    res.writeHead(500, { "content-length": 100 }).write("denied");
    setTimeout(() => res.destroy(), 50);
  });
  await Promise.all([
    page.waitForEvent("requestfailed"),
    send({ operationName: "AuditClick" }, { act: true, hang: true, keep: true }),
  ]);
  const { counts, errors } = monitor.take();
  expect(counts).toMatchObject({
    background_incomplete: 2,
    background_failed: 1,
    graphql_incomplete: 0,
    http: 0,
  });
  expect(errors).toEqual([]);
});
test("a slow response is awaited to its end, and a stuck one only once", async () => {
  await monitor.close();
  const patient = config();
  monitor = new Monitor(
    page,
    { ...patient, browser: { ...patient.browser, settle_timeout_seconds: 10 } },
    root,
  );
  await page.goto(base);
  routes.set("/slow", (res) => setTimeout(() => res.end("done"), 2500));
  monitor.begin("orders");
  await page.evaluate(() => void fetch("/slow"));
  await monitor.settle();
  expect(monitor.take().counts).not.toHaveProperty("incomplete_requests");
  await monitor.close();
  monitor = new Monitor(page, config(), root);
  routes.set("/stuck", () => {});
  monitor.begin("orders");
  await page.evaluate(() => void fetch("/stuck"));
  await monitor.settle();
  const start = Date.now();
  await monitor.settle();
  expect(Date.now() - start).toBeLessThan(500);
  expect(monitor.take().counts).toMatchObject({ incomplete_requests: 1 });
}, 15000);

function verificationClock(...events: [number, () => Promise<void>][]) {
  let elapsed = 0;
  return {
    now: () => elapsed,
    async sleep(ms: number, signal: AbortSignal) {
      const until = elapsed + ms;
      for (const [at, run] of events) {
        if (at <= elapsed || at > until) continue;
        await run();
        elapsed = at;
        signal.throwIfAborted();
      }
      elapsed = until;
    },
  };
}

async function startFetch(path: string) {
  await Promise.all([page.waitForRequest(base + path), page.evaluate((url) => void fetch(url), path)]);
}

test("live verification catches a first-party 401 that starts 170 ms after the document is ready", async () => {
  serve("/account", "expired", 401);
  const clock = verificationClock([
    170,
    async () => {
      await page.evaluate(() => fetch("/account").then((r) => r.status));
    },
  ]);
  await expect(verifyPage(page, config(), clock)).resolves.toBe("EXPIRED");
  expect(clock.now()).toBe(170);
});

test("a healthy landing observes startup for 250 ms even with unfinished noise", async () => {
  routes.set("/noise/report", () => {});
  const clock = verificationClock([170, () => startFetch("/noise/report")]);
  await expect(verifyPage(page, config(), clock)).resolves.toBe("VALID");
  expect(clock.now()).toBe(250);
});

const landing = "/noise/landing";
async function replaceDocument(path = landing, target = path) {
  await Promise.all([
    page.waitForRequest(base + target),
    page.evaluate((url) => location.replace(url), path),
  ]);
}

test.each([
  ["fetch", 200, "VALID"],
  ["fetch", 401, "EXPIRED"],
  ["fetch", 503, "VALID"],
  ["document", 200, "VALID"],
  ["document", 503, "INCONCLUSIVE"],
] as const)(
  "live verification waits for a startup %s that returns %i after 250 ms",
  async (kind, status, expected) => {
    const reply = Promise.withResolvers<ServerResponse>();
    const path = kind === "fetch" ? "/account" : landing;
    routes.set(path, reply.resolve);
    const clock = verificationClock(
      [170, kind === "fetch" ? () => startFetch(path) : replaceDocument],
      [
        350,
        async () => {
          const done = page.waitForEvent("requestfinished", (r) => r.url() === base + path);
          (await reply.promise).writeHead(status, { "content-type": "text/html" }).end("done");
          await done;
        },
      ],
    );
    const result = verifyPage(page, config(), clock);
    if (expected === "INCONCLUSIVE") await expect(result).rejects.toThrow("HTTP 503");
    else await expect(result).resolves.toBe(expected);
    expect(clock.now()).toBe(350);
  },
);

test("an embedded 503 does not invalidate a healthy main document", async () => {
  serve("/", '<iframe src="/child"></iframe>');
  serve("/child", "unavailable", 503);
  const clock = verificationClock([100, () => page.waitForLoadState("load")]);
  await expect(verifyPage(page, config(), clock)).resolves.toBe("VALID");
  expect(received).toContain("/child");
});

test.each(["/second", "/noise/report"])(
  "live verification remembers a failed main document at %s even after recovery",
  async (path) => {
    serve(path, "unavailable", 503);
    const clock = verificationClock([
      100,
      async () => {
        await page.goto(base + path);
        await page.goto(`${base}/restored`);
      },
    ]);
    await expect(verifyPage(page, config(), clock)).rejects.toThrow("HTTP 503");
    expect(page.url()).toBe(`${base}/restored`);
  },
);

test.each([
  ["/", "/home", "VALID"],
  ["/second", "/home", "VALID"],
  ["/second", "/log-in", "EXPIRED"],
  ["/second", "", "INCONCLUSIVE"],
] as const)(
  "live verification follows a 302 from %s to %s only with a destination",
  async (path, target, status) => {
    routes.set(path, (res) => {
      if (target) res.setHeader("location", target);
      res.writeHead(302, { "content-type": "text/html" }).end("moved");
    });
    routes.set("/log-in", (res) => res.writeHead(302, { location: "/home" }).end());
    const clock = verificationClock([
      100,
      async () => {
        if (path !== "/") await page.goto(base + path);
      },
    ]);
    const result = verifyPage(page, config(), clock);
    if (status === "INCONCLUSIVE") await expect(result).rejects.toThrow("Verification did not finish.");
    else await expect(result).resolves.toBe(status);
  },
);

test("an unanswered replacement under a noise path cannot confirm sign-in", async () => {
  routes.set(landing, () => {});
  const clock = verificationClock([100, replaceDocument]);
  await expect(verifyPage(page, config(), clock)).rejects.toThrow("Verification did not finish.");
  expect(clock.now()).toBe(2000);
  await page.close();
});

test("a network error page after a dropped replacement is inconclusive, without evidence of expiry", async () => {
  routes.set(landing, (res) => res.destroy());
  const clock = verificationClock([
    100,
    async () => {
      await Promise.all([
        page.waitForEvent("requestfailed", (r) => r.url() === base + landing),
        page.waitForEvent("framenavigated", (frame) => frame === page.mainFrame()),
        replaceDocument(),
      ]);
    },
  ]);
  await expect(verifyPage(page, config(), clock)).rejects.toThrow("Cannot verify sign-in.");
});

test("a cancelled replacement cannot be cleared by a later successful document", async () => {
  routes.set(landing, () => {});
  const clock = verificationClock(
    [100, replaceDocument],
    [
      200,
      async () => {
        await Promise.all([
          page.waitForEvent("requestfailed", (r) => r.url() === base + landing),
          page.goto(`${base}/restored`),
        ]);
      },
    ],
  );
  await expect(verifyPage(page, config(), clock)).rejects.toThrow("Cannot verify sign-in.");
  expect(page.url()).toBe(`${base}/restored`);
});

test.each(["/log-in", "/denied", "/outside"])(
  "a prior failed document cannot hide expiry via %s",
  async (path) => {
    serve("/down", "unavailable", 503);
    serve("/denied", "denied", 401);
    routes.set("/log-in", (res) => res.writeHead(302, { location: "/pending" }).end());
    routes.set("/pending", () => {});
    const clock = verificationClock([
      100,
      async () => {
        await page.goto(`${base}/down`);
        if (path === "/log-in") await replaceDocument(path, "/pending");
        else await page.goto((path === "/outside" ? local() : base) + path);
      },
    ]);
    await expect(verifyPage(page, config(), clock)).resolves.toBe("EXPIRED");
    expect(clock.now()).toBe(100);
    await page.close();
  },
);

test("a late wake-up with a pending request cannot extend the verification deadline", async () => {
  routes.set("/account", () => {});
  const clock = verificationClock([170, () => startFetch("/account")]);
  const now = () => (clock.now() === 0 ? 0 : clock.now() + 13);
  await expect(verifyPage(page, config(), { ...clock, now })).rejects.toThrow("Verification did not finish.");
  expect(now()).toBe(2000);
});

test.each(["close", "crash"])(
  "a page %s interrupts live verification without confirming sign-in",
  async (event) => {
    const clock = verificationClock([
      170,
      async () => {
        if (event === "close") return page.close();
        const session = await page.context().newCDPSession(page);
        const crashed = page.waitForEvent("crash");
        void session.send("Page.crash").catch(() => {});
        await crashed;
      },
    ]);
    await expect(verifyPage(page, config(), clock)).rejects.toThrow("Cannot verify sign-in.");
    expect(clock.now()).toBe(170);
  },
  15000,
);

test("a late subresource 401 remains unassigned to the next Test Case", async () => {
  serve("/", "expired", 401);
  const reply = Promise.withResolvers<ServerResponse>();
  routes.set("/account", reply.resolve);
  await page.goto(`${base}/orders`);
  await startFetch("/account");
  expect(monitor.take().counts.incomplete_requests).toBe(1);
  const late = page.waitForResponse(`${base}/account`);
  (await reply.promise).writeHead(401).end();
  await late;
  monitor.begin("next");
  await monitor.check();
  expect(monitor.take().counts).toMatchObject({ http: 0, unassigned_http: 1 });
});

test("verification fails immediately for an empty unauthorized reply and a sign-in redirect chain", async () => {
  const clock = verificationClock();
  serve("/", "", 401);
  await expect(verifyPage(page, config(), clock)).resolves.toBe("EXPIRED");
  routes.set("/", (res) => res.writeHead(302, { location: "/login" }).end());
  routes.set("/login", (res) => res.writeHead(302, { location: "/home" }).end());
  await expect(verifyPage(page, config(), clock)).resolves.toBe("EXPIRED");
  expect(clock.now()).toBe(0);
});

test("an unavailable landing is inconclusive without waiting for startup traffic", async () => {
  serve("/", "unavailable", 503);
  const clock = verificationClock();
  await expect(verifyPage(page, config(), clock)).rejects.toThrow("HTTP 503");
  expect(clock.now()).toBe(0);
});

test("a disabled readback cannot cause a navigation to verify sign-in", async () => {
  serve("/account", "blocked", 401);
  await page.goto(`${base}/orders/17`);
  await page.evaluate(() => fetch("/account").then((r) => r.status));
  const result = await monitor.observeApi({ ...api, requires: "readback" }, "/orders/:id", async () => {});
  expect(result.gap).toContain("disabled");
  expect(received).not.toContain("/");
});

test("a fixed API path requires matching the approved Page before dispatch", async () => {
  await page.goto(`${base}/orders/17`);
  const calls: number[] = [];
  const result = await monitor.observeApi({ ...api, path: "/orders" }, "/profiles/:id", async () => {
    calls.push(1);
  });
  expect(result.gap).toBeTruthy();
  expect(calls).toEqual([]);
});

test("closing the monitor cancels observation and prevents replay", async () => {
  serve("/orders/17", `<button onclick="fetch('/api/orders/17',{method:'PATCH'})">Save</button>`);
  await page.goto(`${base}/orders/17`);
  const save = () =>
    monitor.observeApi(api, "/orders/:id", async () => {
      await page.locator("button").click();
      await monitor.close();
    });
  await expect(save()).rejects.toThrow("closed");
  await expect(save()).rejects.toThrow("closed");
  expect(received.filter((p) => p === "/api/orders/17")).toHaveLength(1);
});
test("an embedded sign-in error cannot supply a startup approval or raw text", async () => {
  await monitor.close();
  monitor = new Monitor(page, config("keep_raw_console=true"), root);
  monitor.begin("orders", "login");
  monitor.advance("step 1", "goto");
  serve("/embedded", '<iframe src="/login"></iframe>');
  serve("/login", '<script>console.error("private login text")</script>');
  await page.goto(`${base}/embedded`);
  await monitor.settle();
  const data = monitor.take();
  expect(data.counts.console).toBe(1);
  expect(data.details[0]).not.toHaveProperty("grant");
  expect(data.raw).toBe(false);
  expect(existsSync(join(root, ".dokimos/runs/orders/console-raw.jsonl"))).toBe(false);
});
test("an oversized GraphQL result stays incomplete", async () => {
  serve("/gql", JSON.stringify({ data: { label: "a".repeat(4194304) } }), 200, "application/json");
  await page.goto(base);
  await page.evaluate(() =>
    fetch("/gql")
      .then((r) => r.arrayBuffer())
      .then(() => {}),
  );
  await monitor.settle();
  expect(monitor.take().counts).toMatchObject({
    incomplete_oversized: 1,
    graphql_incomplete: 1,
    graphql_checked: 0,
  });
});

test("settling ends after 50 quiet milliseconds, including a request just before the cutoff", async () => {
  await monitor.close();
  await page.goto(base);
  serve("/slow", "offline", 500);
  let now = 0;
  const fail = () =>
    Promise.all([
      page.waitForEvent("requestfinished", (request) => request.url().endsWith("/slow")),
      page.evaluate(async () => {
        await fetch("/slow");
      }),
    ]);
  const sleep = async (ms: number) => {
    const until = now + ms;
    if (now < 49 && until >= 49) {
      now = 49;
      await fail();
    }
    now = until;
  };
  monitor = new Monitor(page, config(), root, () => now);
  monitor.begin("orders");
  await monitor.settle(sleep);
  expect(now).toBe(99);
  expect(monitor.take().counts.http).toBe(1);
  now = 125;
  await fail();
  monitor.begin("next");
  await monitor.settle(sleep);
  expect(now).toBe(175);
  expect(monitor.take().counts).toMatchObject({ http: 0, unassigned_http: 1 });
});

test("known_startup_errors require workspace trust, match origin, and never suppress post-load errors", async () => {
  await monitor.close();
  const cfgPath = join(root, ".dokimos/config.toml");
  const baseOrigin = new URL(base).origin;
  const writeCfg = (entries: string) =>
    writeFileSync(cfgPath, `[app]\nbase_url="${base}"\nknown_startup_errors=${entries}\n`, { mode: 0o600 });
  serve("/boot", '<script>console.error("Benign boot notice");</script>');

  // Untrusted workspace cannot suppress startup error.
  writeCfg('["Benign boot notice"]');
  monitor = new Monitor(page, loadConfig(cfgPath), root);
  monitor.begin("untrusted");
  monitor.advance("step 1", "goto");
  await page.goto(`${base}/boot`);
  await monitor.settle();
  expect(monitor.take().counts).toMatchObject({ console: 1 });

  // Wrong origin entry in trusted workspace cannot suppress base origin startup error.
  writeCfg('[{ origin = "https://other.example.test", message = "Benign boot notice" }]');
  trustWorkspace(root);
  await monitor.close();
  monitor = new Monitor(page, loadConfig(cfgPath), root);
  monitor.begin("wrong-origin");
  monitor.advance("step 1", "goto");
  await page.goto(`${base}/boot`);
  await monitor.settle();
  expect(monitor.take().counts).toMatchObject({ console: 1 });

  // Trusted matching origin suppresses startup error as approved_notice, but post-load error still fails.
  writeCfg(`[{ origin = "${baseOrigin}", message = "Benign boot notice" }]`);
  trustWorkspace(root);
  await monitor.close();
  monitor = new Monitor(page, loadConfig(cfgPath), root);
  monitor.begin("trusted");
  monitor.advance("step 1", "goto");
  await page.goto(`${base}/boot`);
  await monitor.settle();
  expect(monitor.take().counts).toMatchObject({ console: 0, approved_notice: 1 });

  monitor.begin("post-load");
  monitor.advance("step 1", "click");
  await page.evaluate(() => console.error("Benign boot notice"));
  await monitor.settle();
  expect(monitor.take().counts).toMatchObject({ console: 1 });
});

test.each([401, 403, 422])("expected HTTP %s matches a scoped endpoint and method", async (status) => {
  const route = "/v1/orgs/north/orders/ord_123";
  serve(route, "denied", status);
  await page.goto(`${base}/home`);
  monitor.begin("access", "access", false, {
    status,
    routes: ["/home"],
    path: "/v1/orgs/:org/orders/:id",
    method: "POST",
  });
  await page.evaluate(async (route) => {
    await fetch(route, { method: "POST" });
    await fetch(route);
  }, route);
  await monitor.check();
  expect(monitor.take().counts).toMatchObject({ http: 1, http_expected: 1 });
});

test("expected_http only matches responses for the case route or declared endpoint, not unrelated 403s", async () => {
  serve("/admin/sla", "forbidden", 403);
  serve("/api/telemetry", "telemetry forbidden", 403);
  serve("/home", '<button id="go" onclick="fetch(\'/api/telemetry\')">Ping</button>');
  await monitor.close();
  monitor = new Monitor(page, config(), root);

  monitor.begin("bg-403", "bg-403", false, { status: 403, routes: ["/admin/sla"] });
  await page.goto(`${base}/home`);
  await page.click("#go");
  await monitor.settle();
  const unrelated = monitor.take().counts;
  expect(unrelated.http).toBe(1);
  expect(unrelated.http_expected ?? 0).toBe(0);

  monitor.begin("target-403", "target-403", false, { status: 403, routes: ["/admin/sla"] });
  await page.goto(`${base}/admin/sla`);
  await monitor.settle();
  const expected = monitor.take().counts;
  expect(expected.http_expected).toBe(1);
  expect(expected.http).toBe(0);
});
