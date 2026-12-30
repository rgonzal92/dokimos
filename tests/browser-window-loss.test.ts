import { ChildProcess } from "node:child_process";
import { channel } from "node:diagnostics_channel";
import { once } from "node:events";
import { readFileSync, realpathSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import * as v from "valibot";
import { expect, onTestFinished, test } from "vitest";
import { control } from "../src/browser/hosts/index.ts";
import { loadConfig } from "../src/core/config.ts";
import { personalStorage } from "../src/core/files.ts";
import { act, snapshot } from "../src/core/models.ts";
import { readRun, record } from "../src/store/report.ts";
import { browserPath } from "./browser-path.ts";
import { profileId } from "./browser-profile.ts";
import { recordedRun } from "./run-client.ts";

function watchChrome(workspace: string) {
  const config = loadConfig(join(workspace, ".dokimos/config.toml"));
  const profile = join(personalStorage(), "profiles", profileId(config, workspace));
  const executable = realpathSync(browserPath);
  const launches: ChildProcess[] = [];
  const previous = process.env.TMPDIR;
  process.env.TMPDIR = workspace;
  const children = channel("child_process");
  const observe = (event: unknown) => {
    if (!event || typeof event !== "object" || !("process" in event)) return;
    const child = event.process;
    if (!(child instanceof ChildProcess)) return;
    child.once("spawn", () => {
      if (child.spawnfile !== executable || !child.spawnargs.includes("--remote-debugging-pipe")) return;
      const arg = child.spawnargs.find((s) => s.startsWith("--user-data-dir="));
      if (arg === `--user-data-dir=${profile}` || arg?.startsWith(`--user-data-dir=${workspace}/`))
        launches.push(child);
    });
  };
  children.subscribe(observe);
  onTestFinished(() => {
    children.unsubscribe(observe);
    if (previous === undefined) delete process.env.TMPDIR;
    else process.env.TMPDIR = previous;
  });
  return {
    launches,
    async closeWindow() {
      const [chrome] = launches;
      if (!chrome || launches.length !== 1) throw new Error("Expected one test browser");
      const closed = once(chrome, "close");
      expect(chrome.kill("SIGTERM")).toBe(true);
      await closed;
    },
  };
}

test.each(["blank saved", "used saved", "temporary"])(
  "losing a %s window blocks snapshots and leaves unsent work unclaimed until a successful reset",
  async (state) => {
    const { workspace, client, hits, db, decision, batch } = await recordedRun(
      (_, res) => res.end("<title>Items</title>"),
      { pages: ["/items"] },
    );
    const { launches, closeWindow } = watchChrome(workspace);
    const reset = { reload_auth: state !== "temporary" };
    expect((await client.execute(reset)).error).toBe("");
    let id = record(db, "trial", [decision(), batch()], { workspace }).batch;
    const visit = (target: string) =>
      client.execute(v.parse(act, { run_id: id, steps: [{ op: "goto", target }] }));
    if (state !== "blank saved") {
      expect((await visit("/items")).result?.ok).toBe(true);
      id = record(db, "trial", batch(), { workspace }).batch;
    }
    const saved = readRun(db, "trial");
    const before = state === "blank saved" ? [] : ["/items"];
    await closeWindow();
    const first = await visit("/next");
    expect(first.error).toContain("browser_reset");
    expect(client.info()).toContain("page=none");
    expect((await control("status", workspace)).text).toMatch(/^UNCHECKED\b/);
    expect((await client.execute(v.parse(snapshot, {}))).error).toBe(first.error);
    expect((await visit("/next")).error).toBe(first.error);
    expect((await visit(" ")).error).toBe(first.error);
    expect(first.error).toMatch(/inspect.*never replay/i);

    const file = join(workspace, ".dokimos/config.toml");
    const settings = readFileSync(file, "utf8");
    writeFileSync(file, settings.replace("127.0.0.1", "localhost"));
    expect((await visit("/next")).error).toBe(first.error);
    expect((await client.execute({ reload_auth: true })).error).toMatch(/^MISSING/);
    writeFileSync(file, settings);
    expect((await visit("/next")).error).toContain("browser_reset");
    expect(launches).toHaveLength(1);
    expect(hits).toEqual(before);
    expect(readRun(db, "trial")).toEqual(saved);
    expect((await client.execute(reset)).error).toBe("");
    expect((await visit("/items")).result?.ok).toBe(true);
    expect(hits).toEqual([...before, "/items"]);
    expect(launches).toHaveLength(2);
  },
  20000,
);

test("losing the window during navigation preserves the interrupted batch and prevents replay", async () => {
  const arrived = Promise.withResolvers<void>();
  const { client, workspace, hits, db, batch, decision, reset } = await recordedRun(
    (req, res) => {
      if (req.url === "/items") arrived.resolve();
      else res.end();
    },
    { pages: ["/items"] },
  );
  const { launches, closeWindow } = watchChrome(workspace);
  const request = v.parse(act, {
    run_id: "trial",
    plan: [decision(), batch()],
    snapshot_id: await reset(),
    steps: [
      { op: "goto", target: "/items" },
      { op: "goto", target: "/next" },
    ],
  });
  const pending = client.execute(request);
  await Promise.race([arrived.promise, pending]);
  expect(hits).toEqual(["/items"]);
  await closeWindow();
  const interrupted = await pending;
  expect(interrupted.result).toMatchObject({ ok: false, steps_completed: 0 });
  expect(interrupted.result?.auth_expired).toBeFalsy();
  const history = readRun(db, "trial");
  expect(history.at(-1)).toMatchObject({
    kind: "observation",
    began: { binding: { batch: interrupted.result?.batch } },
    error: "read_interrupted",
  });
  expect(client.info()).toContain("page=none");
  expect((await client.execute(request)).error).toMatch(/inspect.*never replay.*browser_reset/i);
  expect((await client.execute(v.parse(snapshot, {}))).error).toContain("browser_reset");
  expect(launches).toHaveLength(1);
  expect(await reset()).toBeTruthy();
  expect((await client.execute(request)).result?.error).toMatch(/Never replay/);
  expect(readRun(db, "trial")).toEqual(history);
  expect(hits).toEqual(["/items"]);
}, 20000);

test.each([
  ["/login", "action", true],
  ["/denied", "snapshot", true],
  ["/log-in", "action", false],
  ["background 401", "action", true],
] as const)(
  "window loss after idle %s preserves only confirmed expiry before the next %s",
  async (path, first, saved) => {
    const expired = path !== "background 401";
    const change = expired ? `location.replace('${path}')` : "fetch('/denied').then(()=>fetch('/ready'))";
    const trigger = Promise.withResolvers<() => void>();
    const arrived = Promise.withResolvers<void>();
    const { workspace, client, hits, db, decision, batch } = await recordedRun(
      (req, res) => {
        if (req.url === "/trigger") return trigger.resolve(() => res.end());
        res.setHeader("content-type", "text/html");
        if (req.url === "/items") return res.end(`<img src="/trigger" onerror="${change}">`);
        if (req.url === "/ready") {
          arrived.resolve();
          return res.end();
        }
        if (req.url === "/login") return res.writeHead(302, { location: "/home" }).end();
        if (req.url === "/denied") res.statusCode = 401;
        res.end('<script>fetch("/ready")</script>');
      },
      { pages: ["/items"] },
    );
    const { launches, closeWindow } = watchChrome(workspace);
    const reset = { reload_auth: saved };
    expect((await client.execute(reset)).error).toBe("");
    const open = record(db, "trial", [decision(), batch()], { workspace }).batch;
    const visit = (run_id: string) =>
      client.execute(v.parse(act, { run_id, steps: [{ op: "goto", target: "/items" }] }));
    expect((await visit(open)).result?.ok).toBe(true);
    (await trigger.promise)();
    await arrived.promise;
    await closeWindow();
    const next = record(db, "trial", batch(), { workspace }).batch;
    const history = readRun(db, "trial");
    const before = hits.slice();
    const snap = () => client.execute(v.parse(snapshot, {}));
    const stopped = first === "snapshot" ? await snap() : await visit(next);
    if (first === "action") expect(stopped.result?.auth_expired).toBe(expired || undefined);
    const reason = stopped.result?.error || stopped.error;
    if (expired) expect(reason).toMatch(saved ? /auth status --live/ : /temporary session expired/i);
    else expect(reason).not.toMatch(/sign-in|expired/i);
    expect(reason).toMatch(/inspect.*never replay.*browser_reset/i);
    expect(await snap()).toEqual({ text: "", result: null, error: reason });
    const again = await visit(next);
    if (expired)
      expect(again.result).toMatchObject({ auth_expired: true, error: reason, steps_completed: 0 });
    else expect(again).toEqual(stopped);
    expect(launches).toHaveLength(1);
    expect(hits).toEqual(before);
    expect(readRun(db, "trial")).toEqual(history);
    expect((await client.execute(reset)).error).toBe("");
    expect((await visit(next)).result?.ok).toBe(true);
  },
  20000,
);
