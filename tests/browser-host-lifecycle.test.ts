import { hash } from "node:crypto";
import { once } from "node:events";
import {
  chmodSync,
  existsSync,
  lstatSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  readlinkSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { createServer, type ServerResponse } from "node:http";
import { type AddressInfo, connect } from "node:net";
import { hostname, tmpdir } from "node:os";
import { join } from "node:path";
import * as v from "valibot";
import { beforeEach, expect, test } from "vitest";
import { Browser, control } from "../src/browser/hosts/index.ts";
import { loadConfig } from "../src/core/config.ts";
import { personalStorage, trustWorkspace } from "../src/core/files.ts";
import { act, snapshot } from "../src/core/models.ts";
import { browserPath } from "./browser-path.ts";
import { profileId } from "./browser-profile.ts";
import { idOf } from "./run-client.ts";

let workspace: string, settings: string;
function setup(browser = "", url = "https://app.test") {
  writeFileSync(
    settings,
    `[policy]\nenvironment="isolated"\n[app]\nbase_url="${url}"\n[browser]\nexecutable_path="${browserPath}"\n${browser}`,
    { mode: 0o600 },
  );
  trustWorkspace(workspace);
  return loadConfig(settings);
}
beforeEach(() => {
  workspace = mkdtempSync(join(tmpdir(), "host-"));
  mkdirSync(join(workspace, ".dokimos"), { mode: 0o700 });
  settings = join(workspace, ".dokimos/config.toml");
  setup();
  return () => rmSync(workspace, { recursive: true, force: true });
});
function profileDir() {
  const profiles = join(personalStorage(true), "profiles");
  const path = join(profiles, profileId(loadConfig(settings), workspace));
  mkdirSync(path, { recursive: true, mode: 0o700 });
  return path;
}
test("an exhausted login budget never creates a profile", async () => {
  expect(await control("login", workspace, { timeoutMs: 0 })).toEqual({
    ok: false,
    text: "Login timed out.",
  });
  expect((await control("status", workspace)).text).toMatch(/^MISSING/);
});

test("offline status isolates each project and origin, and never removes a Chrome lock", async () => {
  const status = async () => (await control("status", workspace)).text;
  expect(await status()).toMatch(/^MISSING/);
  const profile = profileDir();
  expect(await status()).toBe("UNCHECKED");
  setup("", "https://app.test/deeper");
  expect(await status()).toBe("UNCHECKED");
  setup("", "https://other.test");
  expect(await status()).toMatch(/^MISSING/);
  setup("shared=true\nheadless=false");
  expect(await status()).toMatch(/^MISSING/);
  setup();
  const marker = join(profile, "SingletonLock");
  symlinkSync(`${hostname()}-${process.pid}`, marker);
  expect(await status()).toMatch(/^LOCK_PRESENT.*running/);
  expect(readlinkSync(marker)).toBe(`${hostname()}-${process.pid}`);
  chmodSync(profile, 0o755);
  expect(await status()).toMatch(/Unsafe ownership/);
});

async function serve(intercept?: (path: string, response: ServerResponse) => Promise<void>) {
  const server = createServer(async (req, res) => {
    await intercept?.(req.url ?? "", res);
    if (req.url === "/bounce") res.writeHead(302, { Location: "/login" });
    else if (req.url === "/login") res.writeHead(302, { Location: "/" });
    else if (req.url === "/reject") res.writeHead(401);
    else res.setHeader("Content-Type", "text/html");
    if (req.url === "/draft") res.write("<script>onpagehide=()=>navigator.sendBeacon('/discard')</script>");
    res.end("<title>Example</title><label>Note<input></label><button>Go</button>");
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  return { url: `http://127.0.0.1:${(server.address() as AddressInfo).port}`, close: () => server.close() };
}
test("local cancellation during navigation drains Chrome and releases the profile", async ({
  onTestFinished,
}) => {
  const abort = new AbortController();
  const app = await serve(async () => abort.abort());
  onTestFinished(() => {
    app.close();
  });
  setup("", app.url);
  expect(await control("login", workspace, { signal: abort.signal })).toEqual({
    ok: false,
    text: "Login cancelled.",
  });
  expect((await control("status", workspace)).text).toBe("UNCHECKED");
}, 15000);

test("live status checks a browser landing and its entire redirect chain under the profile lock", async ({
  onTestFinished,
}) => {
  const app = await serve();
  onTestFinished(() => {
    app.close();
  });
  setup("", app.url);
  profileDir();
  const check = () => control("status", workspace, { live: true });
  expect(await check()).toEqual({ text: "VALID", ok: true });
  setup("", `${app.url}/bounce`);
  expect(await check()).toEqual({ text: "EXPIRED", ok: false });
  setup("", `${app.url}/reject`);
  expect(await check()).toEqual({ text: "EXPIRED", ok: false });
  expect((await control("status", workspace)).text).toEqual("UNCHECKED");
}, 20000);
test.each(["", "shared=true"])("a temporary reset defers launch with %s", async (mode) => {
  setup(`headless=false\n${mode}`);
  const client = new Browser(workspace);
  try {
    if (!mode) expect(client.info()).toEqual("mode=default approval=none headless=false\npage=none");
    const reset = await client.execute({ reload_auth: false });
    expect(reset.error).toBe("");
    expect(reset.text).toContain("opens on first use");
    expect(existsSync(join(workspace, ".dokimos/map.db"))).toBe(false);
    setup();
    expect(client.info()).toContain("headless=true");
    expect((await client.execute({ reload_auth: true })).error).toMatch(/^MISSING\..*\/dokimos:login/);
    expect(client.info()).toContain("page=none");
  } finally {
    await client.close();
  }
});

test("a saved reset swaps a single tab, keeps the same lock and drops old Refs", async ({
  onTestFinished,
}) => {
  const app = await serve();
  onTestFinished(() => {
    app.close();
  });
  setup("", app.url);
  const folder = profileDir();
  const client = new Browser(workspace);
  try {
    expect((await client.execute({ reload_auth: true })).text).toContain("Saved profile opened");
    expect(client.info()).toContain("profile=owned\npage=blank");
    const marker = readlinkSync(join(folder, "SingletonLock"));
    const goto = v.parse(act, { steps: [{ op: "goto", target: "/" }] });
    expect((await client.execute(goto)).result?.ok).toBe(true);
    const view = await client.execute(v.parse(snapshot, {}));
    const id = idOf(view.text);
    expect(id).toBeTruthy();
    expect((await client.execute({ reload_auth: true })).text).toContain("Replaced managed tabs.");
    expect(readlinkSync(join(folder, "SingletonLock"))).toBe(marker);
    expect((await control("status", workspace)).text).toContain("BUSY. PROFILE");
    expect((await client.execute(goto)).result?.ok).toBe(true);
    const stale = await client.execute(
      v.parse(act, { snapshot_id: id, steps: [{ op: "wait", target: "e1" }] }),
    );
    expect(stale.result?.error).toMatch(/stale/i);
    chmodSync(folder, 0o750);
    expect(client.info()).toContain("settings=changed");
    expect(client.info()).not.toContain("profile=owned");
    expect((await client.execute(goto)).error).toContain("browser_reset");
    expect((await client.execute({ reload_auth: true })).error).toBeTruthy();
    expect(client.info()).toContain("page=none");
    chmodSync(folder, 0o700);
    expect((await control("status", workspace)).text).toEqual("UNCHECKED");
  } finally {
    await client.close();
  }
}, 20000);

const registry = () => join(personalStorage(true), `shared-${hash("sha256", workspace).slice(0, 16)}`);
test("shared release never takes over a leftover owner, even with no project settings", async () => {
  setup("shared=true\nheadless=false");
  writeFileSync(settings, "[invalid");
  expect((await control("release", workspace)).text).toContain("No registered shared owner");
  const record = `${registry()}.json`;
  writeFileSync(record, "unknown", { mode: 0o600 });
  expect((await control("release", workspace)).text).toContain("LOCK_PRESENT");
  expect(readFileSync(record, "utf8")).toBe("unknown");
});
test("shared startup rejects WSL, headless mode, and stale Chrome locks without guessing ownership", async () => {
  const browser = new Browser(workspace);
  try {
    setup("shared=true");
    const invalid = await browser.execute(v.parse(act, { steps: [{ op: "goto", target: " " }] }));
    expect(invalid.result?.error).toContain("goto");
    expect(existsSync(`${registry()}.lock`)).toBe(false);
    expect((await browser.execute({ reload_auth: true })).error).toMatch(/headless=false/);
    setup("shared=true\nheadless=false");
    process.env.WSL_INTEROP = "fixture";
    try {
      expect((await browser.execute({ reload_auth: true })).error).toContain("WSL");
      expect(existsSync(`${registry()}.lock`)).toBe(false);
    } finally {
      delete process.env.WSL_INTEROP;
    }
    const folder = profileDir();
    const marker = join(folder, "SingletonLock");
    symlinkSync(`${hostname()}-99999999`, marker);
    expect((await control("status", workspace)).text).toContain("LOCK_PRESENT");
    expect((await control("login", workspace)).text).toContain("LOCK_PRESENT");
    await expect
      .poll(async () => (await control("release", workspace)).text, { timeout: 3000 })
      .toContain("No registered shared owner");
    expect(lstatSync(marker).isSymbolicLink()).toBe(true);
  } finally {
    await browser.close();
  }
});
test("a shared outage blocks work until a healthy check lets the driver rejoin without reset", async () => {
  const arrived = Promise.withResolvers<void>(),
    resume = Promise.withResolvers<void>();
  let visits = 0;
  const app = await serve(async (path, response) => {
    if (path !== "/") return;
    if (++visits === 1) response.statusCode = 503;
    else {
      arrived.resolve();
      await resume.promise;
    }
  });
  setup("shared=true\nheadless=false", app.url);
  profileDir();
  const browser = new Browser(workspace),
    next = new Browser(workspace);
  const snap = v.parse(snapshot, {});
  const check = () => control("status", workspace, { live: true });
  try {
    const open = v.parse(act, { steps: [{ op: "goto", target: "/app" }] });
    expect((await browser.execute(open)).result?.ok).toBe(true);
    expect((await check()).text).toMatch(/^INCONCLUSIVE/);
    expect((await browser.execute(snap)).error).toMatch(/^INCONCLUSIVE/);
    expect((await browser.execute({ reload_auth: true })).error).toMatch(/^INCONCLUSIVE/);
    await browser.close();
    const pending = check();
    await Promise.race([arrived.promise, pending]);
    expect((await next.execute(snap)).error).toContain("BUSY. OPERATION");
    expect((await check()).text).toContain("BUSY. OPERATION");
    expect((await control("release", workspace)).text).toContain("BUSY. OPERATION");
    resume.resolve();
    expect(await pending).toEqual({ ok: true, text: "VALID" });
    expect((await next.execute(snap)).text).toContain("Note");
    expect(visits).toBe(2);
  } finally {
    resume.resolve();
    await browser.close();
    await next.close();
    await control("release", workspace);
    app.close();
  }
}, 20000);

test.each(["attached", "detached"])(
  "each live check visits the site after shared expiry (%s)",
  async (mode) => {
    let visits = 0,
      status = 401,
      discarded = false,
      drafts = 0;
    const app = await serve(async (path, response) => {
      if (path === "/discard") discarded = true;
      if (path === "/draft") drafts++;
      if (path === "/") {
        visits++;
        response.statusCode = status;
      }
    });
    setup("shared=true\nheadless=false", app.url);
    profileDir();
    const check = () => control("status", workspace, { live: true });
    let driver = new Browser(workspace);
    const draft = v.parse(act, { steps: [{ op: "goto", target: "/draft" }], snapshot: true });
    try {
      expect((await driver.execute({ reload_auth: true })).error).toBe("");
      const opened = await driver.execute(draft);
      const id = idOf(opened.result?.snapshot);
      expect(id).toBeTruthy();
      if (mode === "detached") {
        await driver.close();
        driver = new Browser(workspace);
      }
      expect(await check()).toEqual({ ok: false, text: "EXPIRED" });
      expect(visits).toBe(1);
      if (mode === "attached") expect((await driver.execute(draft)).error).toContain("/dokimos:login");
      expect(await check()).toEqual({ ok: false, text: "EXPIRED" });
      expect(visits).toBe(2);
      status = 503;
      expect((await check()).text).toMatch(/^INCONCLUSIVE/);
      expect(visits).toBe(3);
      if (mode === "attached") expect((await driver.execute(draft)).error).toMatch(/^INCONCLUSIVE/);
      status = 200;
      expect(await check()).toEqual({ ok: true, text: "VALID" });
      expect(visits).toBe(4);
      expect((await driver.execute(v.parse(snapshot, {}))).error).toContain("browser_reset");
      expect((await driver.execute(draft)).error).toContain("browser_reset");
      expect(drafts).toBe(1);
      expect(discarded).toBe(false);
      expect((await driver.execute({ reload_auth: true })).text).toContain("Replaced");
      await expect.poll(() => discarded).toBe(true);
      expect((await driver.execute(draft)).result?.ok).toBe(true);
      const stale = await driver.execute(
        v.parse(act, { snapshot_id: id, steps: [{ op: "wait", target: "e1" }] }),
      );
      expect(stale.result?.error).toMatch(/stale/i);
    } finally {
      await driver.close();
      await control("release", workspace);
      app.close();
    }
  },
  20000,
);

test.each(["cancelled", "timed out"])(
  "shared login %s preserves the owner until verified release",
  async (reason) => {
    const abort = new AbortController();
    let visits = 0;
    const app = await serve(async (path, response) => {
      if (path !== "/") return;
      if (++visits === 1) response.statusCode = 401;
      else if (reason === "cancelled") abort.abort();
    });

    setup("shared=true\nheadless=false", app.url);
    profileDir();
    const browser = new Browser(workspace);
    try {
      expect((await browser.execute({ reload_auth: true })).error).toBe("");
      const marker = `${registry()}.json`;
      const record = readFileSync(marker, "utf8");
      expect((await control("status", workspace, { live: true })).text).toBe("EXPIRED");
      const result = await control("login", workspace, { signal: abort.signal, timeoutMs: 1500 });
      expect(result).toEqual({ ok: false, text: `Login ${reason}.` });
      expect(readFileSync(marker, "utf8")).toBe(record);
      expect((await control("status", workspace)).text).toContain("BUSY. PROFILE");
      await expect
        .poll(async () => (await browser.execute(v.parse(snapshot, {}))).error, { timeout: 8000 })
        .toMatch(/^INCONCLUSIVE/);
      expect((await control("status", workspace, { live: true })).text).toMatch(/^INCONCLUSIVE/);
      expect(visits).toBe(2);
      await expect
        .poll(async () => (await control("release", workspace)).text, { timeout: 8000 })
        .toBe("Shared Browser closed.");
      expect(existsSync(marker)).toBe(false);
    } finally {
      app.close();
      await browser.close();
      await control("release", workspace);
    }
  },
  20000,
);

test("one detached visible Chrome stays pinned across connections and exits on verified release", async ({
  onTestFinished,
}) => {
  const app = await serve();
  onTestFinished(() => {
    app.close();
  });
  setup("shared=true\nheadless=false", app.url);
  const folder = profileDir();
  const a = new Browser(workspace),
    b = new Browser(workspace);
  const request = () => control("release", workspace);
  try {
    const opening = await a.execute({ reload_auth: true });
    expect(opening.error).toBe("");
    expect(opening.text).toContain("Shared Browser");
    const marker = registry();
    const record = JSON.parse(readFileSync(`${marker}.json`, "utf8"));
    expect(record.owner.pid).not.toBe(process.pid);
    expect(record.chrome.pid).toBeGreaterThan(1);
    expect(lstatSync(`${marker}.sock`).mode & 0o777).toBe(0o700);
    expect(lstatSync(`${marker}.json`).mode & 0o777).toBe(0o600);
    expect(readlinkSync(join(folder, "SingletonLock"))).toBe(`${hostname()}-${record.chrome.pid}`);
    const args = readFileSync(`/proc/${record.chrome.pid}/cmdline`, "utf8").split(/[\0 ]/);
    expect(args.includes("--remote-debugging-pipe")).toBe(true);
    expect(args.some((arg) => /^--(?:headless|no-sandbox|remote-debugging-port)/.test(arg))).toBe(false);
    const snap = v.parse(snapshot, {});
    const navigate = await a.execute(v.parse(act, { steps: [{ op: "goto", target: "/" }], snapshot: true }));
    expect(navigate.result?.ok).toBe(true);
    const id = idOf(navigate.result?.snapshot);
    expect(id).toBeTruthy();
    const socket = `${marker}.sock`;
    chmodSync(socket, 0o770);
    try {
      expect((await b.execute(snap)).error).toContain("LOCK_PRESENT");
    } finally {
      chmodSync(socket, 0o700);
    }
    expect((await b.execute(snap)).error).toContain("BUSY. ATTACHED");
    await a.close();
    const fresh = await b.execute(snap);
    expect(fresh.error).toBe("");
    expect(fresh.text).toContain("Note");
    expect(
      (await b.execute(v.parse(act, { snapshot_id: id, steps: [{ op: "wait", target: "e1" }] }))).result
        ?.error,
    ).toMatch(/stale/i);
    const expired = await b.execute(v.parse(act, { steps: [{ op: "goto", target: "/reject" }] }));
    expect(expired.result?.auth_expired).toBe(true);
    const early = new Browser(workspace);
    try {
      expect((await early.execute({ reload_auth: true })).error).toMatch(/sign-in.*\/dokimos:login/);
    } finally {
      await early.close();
    }
    expect((await control("status", workspace, { live: true })).text).toEqual("VALID");
    expect((await b.execute(snap)).error).toContain("browser_reset");
    expect((await b.execute({ reload_auth: true })).text).toContain("Replaced");
    expect(JSON.parse(readFileSync(`${marker}.json`, "utf8"))).toEqual(record);
    const foreign = connect(socket);
    foreign.write(`${JSON.stringify({ project: "/foreign", identity: null, protocol: 2, challenge: "" })}\n`);
    const [reply] = await once(foreign, "data");
    expect(JSON.parse(reply.toString()).error).toContain("LOCK_PRESENT");
    foreign.destroy();
    setup("shared=true\nheadless=false\nwait_timeout_seconds=8", app.url);
    expect((await b.execute(snap)).error).toContain("settings or build changed");
    expect((await control("status", workspace, { live: true })).text).toContain("settings or build changed");
    writeFileSync(settings, "[invalid");
    expect(await request()).toEqual({ text: "Shared Browser closed.", ok: true });
    expect(existsSync(`${marker}.sock`)).toBe(false);
    expect(existsSync(`${marker}.json`)).toBe(false);
    expect(existsSync(`/proc/${record.chrome.pid}`)).toBe(false);
  } finally {
    await a.close();
    await b.close();
    await request();
  }
}, 30000);

test("disconnects stop subsequent steps, leave Chrome running and require an explicit reset", async ({
  onTestFinished,
}) => {
  const arrived = Promise.withResolvers<void>(),
    complete = Promise.withResolvers<void>();
  let replayed = false;
  const app = await serve(async (path) => {
    if (path === "/slow") {
      arrived.resolve();
      await complete.promise;
    }
    if (path === "/never") replayed = true;
  });
  onTestFinished(() => {
    app.close();
  });
  setup("shared=true\nheadless=false", app.url);
  profileDir();
  const a = new Browser(workspace),
    b = new Browser(workspace);
  try {
    expect((await a.execute({ reload_auth: true })).error).toBe("");
    const pending = a.execute(
      v.parse(act, {
        steps: [
          { op: "goto", target: "/slow" },
          { op: "goto", target: "/never" },
        ],
      }),
    );
    await Promise.race([arrived.promise, pending]);
    expect((await control("release", workspace)).text).toContain("BUSY. OPERATION");
    const closing = a.close();
    complete.resolve();
    await closing;
    expect((await pending).error).toContain("Never replay");
    let error = "";
    await expect
      .poll(
        async () => {
          error = (await b.execute(v.parse(snapshot, {}))).error;
          return !error.includes("BUSY");
        },
        { timeout: 8000 },
      )
      .toBe(true);
    expect(error).toContain("browser_reset");
    expect((await control("status", workspace, { live: true })).text).toBe("VALID");
    expect((await b.execute(v.parse(snapshot, {}))).error).toContain("browser_reset");
    expect(replayed).toBe(false);
    expect((await b.execute({ reload_auth: true })).text).toContain("Replaced");
  } finally {
    complete.resolve();
    await a.close();
    await b.close();
    await control("release", workspace);
  }
}, 30000);

test("local expiry suppresses the page, unlocks the profile and refuses all attempts until reset", async ({
  onTestFinished,
}) => {
  const app = await serve();
  onTestFinished(() => {
    app.close();
  });
  setup("", app.url);
  profileDir();
  const client = new Browser(workspace);
  try {
    const attempt = v.parse(act, { steps: [{ op: "goto", target: "/bounce" }], snapshot: true });
    const expired = await client.execute(attempt);
    expect(expired.result?.auth_expired).toBe(true);
    expect(expired.result?.snapshot).toBeFalsy();
    expect((await control("status", workspace)).text).toEqual("UNCHECKED");
    expect((await client.execute(attempt)).result?.auth_expired).toBe(true);
    expect(client.info()).toContain("page=none");
    expect((await client.execute({ reload_auth: true })).error).toBe("");
    expect(client.info()).toContain("profile=owned");
  } finally {
    await client.close();
  }
}, 20000);
test("local disconnect stops a running batch before the next action", async ({ onTestFinished }) => {
  const client = new Browser(workspace);
  let attempts = 0;
  const app = await serve(async (path) => {
    if (path === "/begin") void client.close();
    if (path === "/later") attempts++;
  });
  onTestFinished(async () => {
    await client.close();
    app.close();
  });
  setup("", app.url);
  await client.execute({ reload_auth: false });
  const outcome = await client.execute(
    v.parse(act, {
      steps: [
        { op: "goto", target: "/begin" },
        { op: "goto", target: "/later" },
      ],
    }),
  );
  expect(outcome.result?.ok).toBe(false);
  expect(attempts).toBe(0);
});

import { connectLedger, connectMap } from "../src/store/db.ts";
import { pageWriter } from "../src/store/navigation.ts";
import { readRun, record, startRun } from "../src/store/report.ts";
import { report } from "../src/surface/report/index.ts";

test("an active report requires its batch even on the first navigation and never replays the issued ID", async () => {
  let visits = 0;
  const app = await serve(async (path) => {
    if (path === "/items") {
      visits++;
      await expect(report(["flow", "--finish"], "", workspace)).rejects.toThrow(/in progress/);
    }
  });
  setup("", app.url);
  const client = new Browser(workspace),
    db = connectLedger(join(workspace, ".dokimos/ledger.db"));
  const map = connectMap(join(workspace, ".dokimos/map.db"));
  pageWriter(map)("/items");
  map.close();
  try {
    await client.execute({ reload_auth: false });
    const c = {
      id: "C1",
      intent: "CHECK BEHAVIOR",
      criteria: ["Shown"],
      pages: ["/items"],
      prerequisites: [],
    };
    startRun(
      db,
      "flow",
      {
        kind: "start",
        command: "run",
        ticket: "",
        criteria: c.criteria,
        pages: c.pages,
        cases: [c],
        selected: [c.id],
      },
      workspace,
    );
    const decision = {
      kind: "decision",
      case: "C1",
      attempt: 1,
      rule: "Current",
      note: "Viewer verified",
      expected: "Shown",
      source: "User this run",
      authorized: true,
      verified: true,
    };
    const batch = { kind: "batch", case: "C1", attempt: 1, revision: "abc", record: "item1" };
    const id = record(db, "flow", [decision, batch], { workspace }).batch;
    const go = (run_id: string) =>
      client.execute(v.parse(act, { run_id, steps: [{ op: "goto", target: "/items" }], screenshot: true }));
    expect((await go("flow")).result?.ok).toBe(false);
    expect(visits).toBe(0);
    const first = await go(id);
    expect(first.result, first.error).toMatchObject({ ok: true, matched_route: "/items" });
    expect((await go(id)).result?.ok).toBe(false);
    expect(visits).toBe(1);
    expect(readRun(db, "flow").at(-1)).toMatchObject({ kind: "observation", route: "/items", completed: 1 });
  } finally {
    db.close();
    await client.close();
    app.close();
  }
}, 20000);
