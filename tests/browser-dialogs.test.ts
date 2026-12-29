import { appendFileSync } from "node:fs";
import { join } from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { type Browser, chromium } from "playwright-core";
import { parse } from "valibot";
import { beforeAll, expect, onTestFinished, test } from "vitest";
import { control } from "../src/browser/hosts/index.ts";
import { execute } from "../src/browser/recorded.ts";
import { LivePage } from "../src/browser/session.ts";
import { loadConfig } from "../src/core/config.ts";
import { act, snapshot } from "../src/core/models.ts";
import { connectMap } from "../src/store/db.ts";
import { getLocator, locate } from "../src/store/navigation.ts";
import { readRun } from "../src/store/report.ts";
import { browserPath } from "./browser-path.ts";
import { type Input, idOf, recordedRun } from "./run-client.ts";

let browser: Browser;
beforeAll(async () => {
  browser = await chromium.launch({ executablePath: browserPath, headless: true });
  return () => browser.close();
});
const buttons = `<button onclick="if(prompt('Rename 12345678?', 'private value')==='private value')fetch('/kept')">Rename</button>
<button onclick="fetch('/next')">Next</button>`;
const next = { op: "click", target: "role:button:Next" } as const;
const rename = { op: "click", target: "role:button:Rename", dialog: "accept=rename" } as const;

async function trial(
  receipt: () => Promise<void>,
  settings = "",
  active = () => true,
  intercept?: (release: () => Promise<void>) => Promise<void>,
) {
  const { workspace, db, hits, decision, batch } = await recordedRun(
    (req, res) => {
      if (req.url === "/slow") return setTimeout(() => res.end(), 400);
      const home = '<b id="role">Viewer</b><script>alert("Startup")</script>';
      const popup = "<script>setTimeout(()=>alert('Popup'),50)</script><img src='/slow'>";
      res
        .writeHead(200, { "content-type": "text/html" })
        .end(req.url === "/home" ? home : req.url === "/popup" ? popup : buttons);
    },
    { pages: ["/items"], settings },
  );
  const cfg = loadConfig(join(workspace, ".dokimos/config.toml"));
  const map = connectMap(join(workspace, ".dokimos/map.db"));
  const owner = cfg.browser.shared
    ? await chromium.launch({ executablePath: browserPath, headless: false })
    : browser;
  const page = await owner.newPage();
  const answers: string[] = [];
  page.context().on("dialog", (dialog) => {
    const dismiss = dialog.dismiss.bind(dialog);
    for (const kind of ["accept", "dismiss"] as const) {
      const respond = dialog[kind].bind(dialog);
      dialog[kind] = async (value?: string) => {
        answers.push(kind);
        if (intercept) return intercept(dismiss);
        await respond(value);
        await receipt();
        hits.push("confirmed");
      };
    }
  });
  let id = 0;
  const live = new LivePage(page, cfg, map, () => ++id, workspace, { active });
  onTestFinished(async () => {
    await live.close();
    await page.close();
    if (owner !== browser) await owner.close();
    map.close();
  });
  await page.goto(`${cfg.app.base_url}/items`);
  live.boot();
  const send = async (steps: Input["steps"], more = {}) => {
    const plan = [decision(), batch()];
    const command = parse(act, { run_id: "trial", plan, snapshot_id: live.newest, steps, ...more });
    const { result, error } = await execute(live, command, workspace);
    if (!result) throw new Error(error);
    return result;
  };
  const another = { plan: [decision(2), { ...batch(2), record: "item2" }] };
  return {
    workspace,
    live,
    page,
    map,
    send,
    answers,
    hits,
    another,
    retry: [decision(2), batch(2)],
    journal: () => readRun(db, "trial"),
  };
}

test("a second click waits for the confirmed prompt and its approved default stays private", async () => {
  const { send, answers, hits, journal } = await trial(() => delay(335));
  const result = await send([rename, next]);
  expect(result).toMatchObject({ ok: true, steps_completed: 2, evidence: { dialog_expected: 1 } });
  expect(answers).toEqual(["accept"]);
  expect(hits).toEqual(["/items", "/kept", "confirmed", "/next"]);
  expect(result.dialogs?.[0]).toContain("prompt accepted: Rename [masked]?");
  expect(JSON.stringify([result, journal()])).not.toMatch(/private value|12345678/);
});

test.each([rename.dialog, "dismiss", undefined])(
  "a rejected reply for %s stops the next click and leaves one uncertain observation",
  async (dialog) => {
    const { send, answers, hits, journal, retry } = await trial(async () => {
      await delay(335);
      throw new Error("private failure");
    });
    const result = await send([{ ...rename, dialog }, next]);
    expect(result).toMatchObject({ ok: false, steps_completed: 0, evidence: { dialog: 1 } });
    expect(result.evidence).not.toHaveProperty("dialog_expected");
    expect(result.dialogs?.[0]).toContain("unconfirmed");
    expect(result.error).toMatch(/dialog.*Never replay/);
    const saved = journal();
    expect(saved.at(-1)).toMatchObject({ error: "execution", dialogs: result.dialogs, completed: 0 });
    expect(JSON.stringify([result, saved])).not.toMatch(
      /accepted:|dismissed:|private (failure|value)|12345678/,
    );
    expect((await send([next], { plan: retry })).error).toContain("Record locked");
    expect(journal()).toEqual(saved);
    expect(answers).toEqual([dialog === rename.dialog ? "accept" : "dismiss"]);
    expect(hits).toEqual(dialog === rename.dialog ? ["/items", "/kept"] : ["/items"]);
  },
);

test.each([false, true])(
  "a mismatched navigation dialog locks the record even after reset (shared %s)",
  async (shared) => {
    const { client, workspace, db, send, hits, batch, decision, reset } = await recordedRun(
      (_, res) =>
        res
          .writeHead(200, { "content-type": "text/html" })
          .end("<script>if(confirm('Continue?'))fetch('/confirmed')</script>"),
      { pages: ["/items"], settings: `shared=${shared}\nheadless=false` },
    );
    const go = (dialog: string): Input["steps"] => [{ op: "goto", target: "/items", dialog }];
    try {
      const good = await send(await reset(), go("dismiss"), [decision(), batch()]);
      expect(good).toMatchObject({ ok: true, evidence: { dialog_expected: 1 } });
      const wrong = await send(idOf(good.snapshot), go("accept=archive"), batch());
      expect(wrong.error).toMatch(/expected text.*Never replay/);
      expect(wrong.dialogs?.[0]).toContain("confirm dismissed: Continue?");
      const saved = readRun(db, "trial");
      expect(saved.at(-1)).toMatchObject({ error: "execution", counts: { dialog: 1 } });
      const fresh = await reset();
      const retry = await send(fresh, go("dismiss"), [decision(2), batch(2)]);
      expect(retry.error).toContain("Record locked");
      expect(readRun(db, "trial")).toEqual(saved);
      const other = await send(fresh, go("accept=continue"), [decision(2), { ...batch(2), record: "item2" }]);
      expect(other).toMatchObject({ ok: true, evidence: { dialog_expected: 1 } });
      expect(hits).toEqual(["/items", "/items", "/items", "/confirmed"]);
    } finally {
      await client.close();
      if (shared) await control("release", workspace);
    }
  },
  30000,
);

test("a late confirmation cannot change the timed-out receipt or leak into another attempt", async () => {
  const gate = Promise.withResolvers<void>();
  const { send, hits, answers, journal, retry, another } = await trial(() => gate.promise);
  const result = await send([rename, next]);
  const saved = journal();
  gate.resolve();
  expect(result).toMatchObject({ ok: false, steps_completed: 0, evidence: { dialog: 1 } });
  expect(result.error).toMatch(/dialog.*Never replay/);
  expect(result.dialogs?.[0]).toContain("unconfirmed");
  expect(saved.at(-1)).toMatchObject({ error: "execution", dialogs: result.dialogs });
  expect((await send([next], { plan: retry })).error).toContain("Record locked");
  expect(journal()).toEqual(saved);
  const other = await send([next], another);
  expect(other.ok, other.error ?? "").toBe(true);
  expect(other.dialogs).toBeUndefined();
  expect(other.evidence).not.toHaveProperty("dialog_expected");
  expect(answers).toEqual(["accept"]);
  expect(hits).toEqual(["/items", "/kept", "confirmed", "/next"]);
}, 12000);

test.each([
  { op: "wait", value: undefined, completed: 1 },
  { op: "check", value: "disabled", completed: 0 },
] as const)(
  "a lost reply during $op evidence takes priority over the read outcome",
  async ({ op, value, completed }) => {
    let delivered = false;
    const { page, send, journal, retry, answers } = await trial(async () => {
      await delay(335);
      delivered = true;
      throw new Error("private failure");
    });
    const shot = page.screenshot.bind(page);
    page.screenshot = async (options) => {
      await page.evaluate(() => alert("During capture"));
      return shot(options);
    };
    const result = await send([{ op, target: next.target, value }], { screenshot: true });
    expect(delivered).toBe(true);
    expect(result).toMatchObject({ ok: false, steps_completed: completed, evidence: { dialog: 1 } });
    expect(result.error).toMatch(/dialog.*Never replay/);
    expect(result.check_failed).toBeUndefined();
    expect(result.screenshot_path).toMatch(/\.png$/);
    expect(answers).toEqual(["dismiss"]);
    expect(journal().at(-1)).toMatchObject({
      error: "execution",
      screenshot: result.screenshot_path,
      completed,
    });
    expect((await send([next], { plan: retry })).error).toContain("Record locked");
  },
);

test.each([false, true])("a delayed reply between calls stays unassigned (rejected %s)", async (fail) => {
  const { page, answers, hits, send, journal } = await trial(async () => {
    await delay(335);
    if (fail) throw new Error("private failure");
  });
  await page.evaluate(() => alert("Earlier"));
  const before = journal();
  const result = await send([next]);
  expect(result).toMatchObject({
    ok: !fail,
    steps_completed: fail ? 0 : 1,
    evidence: { unassigned_dialog: 1 },
  });
  expect(result.dialogs?.[0]).toContain(
    fail ? "between calls alert answer unconfirmed" : "between calls alert dismissed: Earlier",
  );
  expect(answers).toEqual(["dismiss"]);
  if (fail) {
    expect(result.error).toMatch(/between calls.*browser_reset/);
    expect((await send([next])).error).toContain("browser_reset");
    expect(hits).toEqual(["/items"]);
    expect(journal()).toEqual(before);
  } else {
    expect(hits).toEqual(["/items", "confirmed", "/next"]);
    expect(journal().at(-1)).toMatchObject({ counts: { unassigned_dialog: 1 } });
  }
});

test("a lost dismissal while a button is disabled prevents arming or sending its click", async () => {
  const { page, answers, hits, send, journal, retry } = await trial(async () => {
    throw new Error("private failure");
  });
  await page.evaluate(() => {
    document.querySelector("button")?.setAttribute("disabled", "");
  });
  const running = send([rename, next]);
  await expect.poll(() => journal().at(-1)?.kind).toBe("began");
  await page.evaluate(() => {
    alert("Earlier");
    document.querySelector("button")?.removeAttribute("disabled");
  });
  const result = await running;
  expect(result.error).toMatch(/dialog.*Never replay/);
  expect(answers).toEqual(["dismiss"]);
  expect(hits).toEqual(["/items"]);
  expect(journal().at(-1)).toMatchObject({ error: "execution", counts: { dialog: 1 }, completed: 0 });
  expect((await send([next], { plan: retry })).error).toContain("Record locked");
});

test("a failed reply during the last burst settle preserves progress but saves no locator", async () => {
  const { page, map, answers, send, journal } = await trial(async () => {
    throw new Error("private failure");
  });
  await page.route("**/later", async (route) => {
    await delay(200);
    await route.fulfill({ body: "ok" });
  });
  await page.getByRole("button", { name: "Next" }).evaluate((el) => {
    el.addEventListener("click", () => {
      void fetch("/later").then(() => alert("Delayed"));
    });
  });
  const result = await send([{ ...next, save_as: "advance" }], { burst: true });
  expect(result).toMatchObject({ ok: false, steps_completed: 1, evidence: { dialog: 1 } });
  expect(result.error).toMatch(/dialog.*Never replay/);
  expect(answers).toEqual(["dismiss"]);
  expect(journal().at(-1)).toMatchObject({ error: "execution", completed: 1 });
  expect(getLocator(map, locate(map, "/items")[1], "advance")).toBeUndefined();
});

test("a popup closes independently and a lost dismissal disarms the waiting approval", async () => {
  const closed = Promise.withResolvers<void>();
  const { page, send, hits, answers, journal } = await trial(async () => {
    await closed.promise;
    if (answers.length === 1) throw new Error("private failure");
  });
  page.on("popup", (tab) => tab.once("close", () => closed.resolve()));
  await page.getByRole("button", { name: "Rename" }).evaluate((button) => {
    button.setAttribute("onclick", "window.open('/popup')");
  });
  const action = send([rename, next]);
  await closed.promise;
  const accepted = await page.evaluate(() => confirm("Rename?"));
  const result = await action;
  expect(accepted).toBe(false);
  expect(result).toMatchObject({ ok: false, steps_completed: 0, evidence: { tab_closed: 1, dialog: 2 } });
  expect(result.dialogs?.[0]).toContain("alert answer unconfirmed");
  expect(page.context().pages()).toHaveLength(1);
  expect(answers).toEqual(["dismiss", "dismiss"]);
  expect(hits).not.toContain("/next");
  expect(journal().at(-1)).toMatchObject({ error: "execution", dialogs: result.dialogs });
}, 10000);

test("receipts stay in arrival order when a second dialog finishes before the approved prompt", async () => {
  let first = true;
  const { page, send, answers } = await trial(async () => {
    if (!first) return;
    first = false;
    await delay(335);
  });
  await page.getByRole("button", { name: "Rename" }).evaluate((button) => {
    button.addEventListener("click", () => alert("Extra"));
  });
  const result = await send([rename, next]);
  expect(result).toMatchObject({ ok: true, steps_completed: 2, evidence: { dialog_expected: 1, dialog: 1 } });
  expect(answers).toEqual(["accept", "dismiss"]);
  expect(result.dialogs).toEqual([
    expect.stringContaining("prompt accepted: Rename [masked]?"),
    expect.stringContaining("alert dismissed: Extra"),
  ]);
});

test.each([true, false])(
  "the Start Check stops and records only its own failed replies (between calls %s)",
  async (idle) => {
    const { page, send, hits, journal } = await trial(async () => {
      throw new Error("private failure");
    }, '[start_check]\npath="/home"\nrole=["#role","Viewer"]\n');
    if (idle) await page.evaluate(() => alert("Earlier"));
    const result = await send([{ op: "goto", target: "/items" }]);
    expect(result).toMatchObject({ ok: false, steps_completed: 0 });
    expect(result.error).toMatch(/dialog.*Never replay/);
    expect(hits).toEqual(idle ? ["/items"] : ["/items", "/home"]);
    const saved = journal();
    expect(saved.map((row) => row.kind)).toEqual(idle ? ["start"] : ["start", "session"]);
    if (idle) expect(result.evidence).toMatchObject({ unassigned_dialog: 1 });
    else expect(saved.at(-1)).toMatchObject({ matched: [], counts: { dialog: 1 } });
  },
);

test("losing the window during an answer preserves the earlier click and waits for the final receipt", async () => {
  let finished = false;
  const { page, send, answers, hits, journal } = await trial(async () => {
    await page.close();
    await delay(335);
    finished = true;
    throw new Error("private failure");
  }, "settle_timeout_seconds=2");
  const result = await send([next, rename, next]);
  expect(finished).toBe(true);
  expect(result).toMatchObject({ ok: false, steps_completed: 1, evidence: { dialog: 1 } });
  expect(result.dialogs?.[0]).toContain("answer unconfirmed");
  expect(answers).toEqual(["accept"]);
  expect(hits.filter((path) => path === "/next")).toHaveLength(1);
  expect(journal().at(-1)).toMatchObject({ completed: 1, error: "execution", dialogs: result.dialogs });
}, 15000);

test.each(["private value", "private   value", "private\n value"])(
  "a prompt cannot disclose its suggested value after cleaning %j",
  async (message) => {
    const { page, send, journal, hits } = await trial(async () => {});
    await page.getByRole("button", { name: "Rename" }).evaluate((button, message) => {
      if (!(button instanceof HTMLButtonElement)) throw new Error();
      button.onclick = () => {
        if (prompt(`Rename ${message}?`, "private value") === "private value") void fetch("/kept");
      };
    }, message);
    const result = await send([rename]);
    expect(hits).toContain("/kept");
    expect(result.dialogs?.[0]).toContain("prompt accepted:");
    expect(JSON.stringify([result, journal()])).not.toContain("private value");
  },
);

test("disconnect during a pending reply cannot issue a new Snapshot ID", async () => {
  let active = true;
  const { page, live } = await trial(
    async () => {
      await delay(335);
      active = false;
    },
    "",
    () => active,
  );
  const first = live.newest;
  await page.evaluate(() => alert("Earlier"));
  const result = await live.execute(parse(snapshot, {}));
  expect(result.error).toContain("disconnected");
  expect(live.newest).toBe(first);
});

test.each(["timeout", "reject", "validation", "direct", "first", "native", "key"])(
  "a still-open dialog during %s locks the only receipt before the fixture releases it",
  async (kind) => {
    const shown = Promise.withResolvers<() => Promise<void>>();
    const late = Promise.withResolvers<void>();
    const { page, live, send, map, journal, answers, hits, another } = await trial(
      async () => {},
      "",
      undefined,
      async (release) => {
        shown.resolve(release);
        if (kind === "timeout") return late.promise;
        throw new Error("lost");
      },
    );
    const direct = kind === "direct";
    const handler =
      kind === "key"
        ? "this.onkeydown=()=>alert(1)"
        : ["validation", "native"].includes(kind)
          ? "this.onbeforeinput=()=>alert(1)"
          : "alert(1)";
    await page.setContent(`<input aria-label=Street autofocus>
      <input type=${direct ? "date" : "text"} id=town aria-label=Town onfocus="${handler}" oninput="fetch('/changed')">
      ${buttons}`);
    const preceding: Input["steps"] = ["first", "native", "key"].includes(kind)
      ? []
      : [{ op: "fill", target: "role:textbox:Street", value: "West" }];
    const work = send([
      ...preceding,
      kind === "key"
        ? { op: "press", target: "css:#town", value: "x" }
        : { op: "fill", target: "css:#town", value: direct ? "2025-02-01" : "East", save_as: "town" },
      next,
    ]);
    const release = await Promise.race([shown.promise, work.then(() => undefined)]);
    if (!release) throw new Error("The intended dialog never appeared");
    let saved: ReturnType<typeof journal>;
    try {
      const result = await Promise.race([work, delay(kind === "timeout" ? 5300 : 1500).then(() => null)]);
      expect(result).toMatchObject({
        ok: false,
        steps_completed: preceding.length,
        dialogs: [expect.stringContaining("answer unconfirmed")],
      });
      expect(result?.error).toMatch(/Inspect.*Never replay/);
      expect(result?.halted).toBeUndefined();
      saved = journal();
      expect(saved.map((row) => row.kind)).toEqual(["start", "decision", "batch", "began", "observation"]);
      expect(saved.at(-1)).toMatchObject({
        error: "execution",
        completed: preceding.length,
        dialogs: result?.dialogs,
      });
      expect(answers).toEqual(["dismiss"]);
      expect((await live.execute(parse(snapshot, {}))).error).toMatch(/Inspect/);
    } finally {
      await release();
      late.resolve();
      await work;
    }
    live.drain("client changed");
    expect((await send([next], another)).ok).toBe(false);
    expect((await live.execute(parse(snapshot, {}))).error).toMatch(/Inspect/);
    expect(await page.locator("#town").inputValue()).toBe("");
    expect(hits).toEqual(["/items"]);
    expect(journal()).toEqual(saved);
    expect(getLocator(map, locate(map, "/items")[1], "town")).toBeUndefined();
  },
  12000,
);

test.each([false, true])(
  "a blocked page cannot be borrowed or replaced after a client handoff (shared %s)",
  async (shared) => {
    const shown = Promise.withResolvers<() => Promise<void>>();
    const { page, live, journal, send, hits, answers } = await trial(
      async () => {},
      shared ? "shared=true\nheadless=false" : "",
      undefined,
      async (release) => {
        shown.resolve(release);
        throw new Error("failed before release");
      },
    );
    const before = journal();
    const suspended = page.evaluate(() => alert("Between clients"));
    const release = await shown.promise;
    try {
      live.drain("handed off");
      const blocked = await live.availability();
      expect(blocked).toMatch(/Inspect.*release.*Never replay/);
      await expect(live.withManagedTab(() => page.evaluate(() => fetch("/borrowed")))).rejects.toThrow(
        /Inspect/,
      );
      expect((await send([next])).error).toBe(blocked);
      expect((await live.execute(parse(snapshot, {}))).error).toBe(blocked);
      expect(() => live.boot()).toThrow(/Inspect/);
      expect(live.newest).toBe("");
    } finally {
      await release();
      await suspended;
    }
    expect(answers).toEqual(["dismiss"]);
    expect(hits).toEqual(["/items"]);
    expect(journal()).toEqual(before);
    expect(await live.availability()).toMatch(/Inspect/);
  },
);

test("shutdown during an idle failed answer skips a pinned field's blocked cleanup", async () => {
  const shown = Promise.withResolvers<() => Promise<void>>();
  const { workspace, live, page, answers } = await trial(
    async () => {},
    "",
    undefined,
    async (release) => {
      shown.resolve(release);
      throw new Error("failed before release");
    },
  );
  appendFileSync(
    join(workspace, ".dokimos/config.toml"),
    `
[field_state]
frame_origin="${new URL(page.url()).origin}"
route="/items"
group="items"
row="item"
field="qty"
position=1
`,
  );
  await page.setContent(
    '<div data-testid="items"><div data-testid="item"><input type="number" aria-label="Count" data-testid="qty"></div></div>',
  );
  const snapshotResult = await live.execute(parse(snapshot, {}));
  expect(snapshotResult.text).toContain("spinbutton Count");
  const suspended = page.evaluate(() => alert("Closing"));
  const release = await shown.promise;
  const closing = live.close();
  try {
    expect(await Promise.race([closing, delay(3500).then(() => "stalled")])).toBeUndefined();
    expect(live.undrained).toMatch(/Inspect/);
  } finally {
    await release();
    await suspended;
    await closing;
  }
  expect(answers).toEqual(["dismiss"]);
});
