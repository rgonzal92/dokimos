import { once } from "node:events";
import { mkdirSync, mkdtempSync, rmSync, statSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { setTimeout as wait } from "node:timers/promises";
import { chromium, type Page } from "playwright-core";
import * as v from "valibot";
import { beforeAll, expect, test } from "vitest";
import { Approvals, type Preparation } from "../src/browser/approval.ts";
import { LivePage } from "../src/browser/session.ts";
import { loadConfig } from "../src/core/config.ts";
import { personalStorage } from "../src/core/files.ts";
import { act, snapshot } from "../src/core/models.ts";
import { readPng } from "../src/core/png.ts";
import { decode } from "../src/core/report/index.ts";
import { connectMap } from "../src/store/db.ts";
import { browserPath } from "./browser-path.ts";

const html = `<html><body><h1>Orders</h1><button onclick="count.textContent=String(+count.textContent+1)">Add</button><div id="count">0</div><span class="agency">North</span><span class="agency">South</span><div id="agency">North</div><div id="role">Manager</div><div id="account">Sandbox</div><table><tr><td id="sample">Sample</td><td id="state">Draft</td><td><button onclick="state.textContent='Pending'">Save</button></td></tr></table><button onclick="fetch('/api/orders',{method:'POST'})">Submit</button><div data-testid="items"><div data-testid="item"><input type="number" aria-label="Count" data-testid="qty" value="8231"></div></div><button onclick="console.error('error unprinted')">Warn</button></body></html>`;
let waiting = Promise.withResolvers<void>();
let live: LivePage,
  page: Page,
  root: string,
  hits = 0;
beforeAll(async () => {
  const app = createServer(async (req, res) => {
    hits++;
    if (req.url === "/review") {
      await wait(450);
      res.writeHead(200, { "content-type": "text/html" }).end("<h1>Review loaded</h1>");
      return;
    }
    res.writeHead(200, { "content-type": "text/html" });
    res.end(html);
  });
  app.listen(0, "127.0.0.1");
  await once(app, "listening");
  const address = app.address();
  if (!address || typeof address === "string") throw Error();
  root = mkdtempSync(join(tmpdir(), "browser-test-"));
  mkdirSync(join(root, ".dokimos"), { mode: 0o700 });
  const config = join(root, ".dokimos/config.toml");
  writeFileSync(
    config,
    `[app]\nbase_url="http://127.0.0.1:${address.port}"\n[field_state]\nframe_origin="http://127.0.0.1:${address.port}"\nroute="/orders"\ngroup="items"\nrow="item"\nfield="qty"\nposition=1\n`,
    { mode: 0o600 },
  );
  const browser = await chromium.launch({
    executablePath: browserPath,
    headless: false,
  });
  const db = connectMap(join(root, ".dokimos/map.db"));
  let id = 0;
  page = await browser.newPage();
  live = new LivePage(page, loadConfig(config), db, () => ++id, root, {
    temporary: true,
    clock: {
      sleep(ms) {
        waiting.resolve();
        return wait(ms);
      },
    },
  });
  return async () => {
    await live.close();
    await browser.close();
    db.close();
    app.close();
    rmSync(root, { recursive: true, force: true });
  };
});
test("checks the entire batch and rejects unbound runs before sending a request", async () => {
  for (const args of [
    {
      steps: [
        { op: "goto", target: "/" },
        { op: "wait", value: "sensitive" },
      ],
    },
    { steps: [{ op: "goto", target: "/" }], run_id: "b.001122334455.run" },
  ]) {
    const before = hits;
    const result = await live.execute(v.parse(act, args));
    expect(result.result).toMatchObject({ ok: false, steps_completed: 0 });
    expect(JSON.stringify(result)).not.toContain("sensitive");
    expect(hits).toBe(before);
  }
});
test("a Snapshot Ref drives the visible browser, records query names only, and saves a validated private screenshot", async () => {
  const go = await live.execute(
    v.parse(act, { steps: [{ op: "goto", target: "/?region=never-shown" }], snapshot: true }),
  );
  expect(go.result?.ok, JSON.stringify(go)).toBe(true);
  expect(go.result?.query_keys).toEqual(["region"]);
  expect(JSON.stringify(go)).not.toContain("never-shown");
  const image = go.result?.snapshot ?? "";
  const id = image.match(/snapshot=(s\d+)/)?.[1];
  const button = image.match(/((?:f\d+)?e\d+) button Add/)?.[1];
  expect(button, image).toBeDefined();
  const add = await live.execute(
    v.parse(act, {
      run_id: "demo",
      steps: [{ op: "click", target: button }],
      snapshot_id: id,
      screenshot: true,
    }),
  );
  expect(add.result?.ok, JSON.stringify(add)).toBe(true);
  expect(add.result?.steps_completed).toBe(1);
  expect(add.result?.screenshot_path).toMatch(/^\.dokimos\/runs\/demo\/.+\.png$/);
  const file = join(root, add.result?.screenshot_path ?? "");
  expect(readPng(file).length).toBeGreaterThan(100);
  expect(statSync(file).mode & 0o777).toBe(0o600);
  expect((await live.execute(v.parse(snapshot, {}))).text).toContain("1");
});

test("recorded clicks require the right Page, bind to the current Ref and consume a batch once", async () => {
  const go = await live.execute(v.parse(act, { steps: [{ op: "goto", target: "/orders" }], snapshot: true }));
  const image = go.result?.snapshot ?? "";
  const snapshot_id = image.match(/snapshot=(s\d+)/)?.[1];
  const target = image.match(/((?:f\d+)?e\d+) button Add/)?.[1];
  expect(target, image).toBeDefined();
  const run_id = "b.aabbccddeeff.demo";
  const cmd = v.parse(act, { steps: [{ op: "click", target }], run_id, snapshot_id });
  let claimed = 0;
  const binding = { id: run_id, pages: ["/other"], claim: () => ++claimed === 1 };
  expect((await live.executeRecorded(cmd, binding)).result?.ok).toBe(false);
  expect(claimed).toBe(0);
  binding.pages = ["/orders"];
  const first = await live.executeRecorded(cmd, binding);
  expect(first.result?.ok, JSON.stringify(first)).toBe(true);
  expect((await live.executeRecorded(cmd, binding)).result?.ok).toBe(false);
  expect((await live.execute(v.parse(snapshot, {}))).text).toContain("1");
});

async function order() {
  const go = await live.execute(v.parse(act, { steps: [{ op: "goto", target: "/orders" }], snapshot: true }));
  const image = go.result?.snapshot ?? "";
  const snapshot_id = image.match(/snapshot=(s\d+)/)?.[1] ?? "";
  return { image, snapshot_id, run_id: "b.001122334455.demo" };
}
test("a slow navigation after the press records the destination and its Snapshot", async () => {
  await order();
  await page.setContent('<a href="/review">Next</a>');
  const { result } = await live.execute(v.parse(act, { steps: [{ op: "click", target: "role:link:Next" }] }));
  expect(result).toMatchObject({ ok: true, steps_completed: 1, matched_route: "/review" });
  expect(result?.snapshot).toContain("Review loaded");
});

async function afterClaim(
  execute: (claim: () => boolean) => ReturnType<LivePage["executeRecorded"]>,
  release: () => Promise<void>,
) {
  waiting = Promise.withResolvers<void>();
  const began = Promise.withResolvers<void>();
  let claims = 0;
  const action = execute(() => {
    began.resolve();
    return ++claims === 1;
  });
  expect(await Promise.race([began.promise, action])).toBeUndefined();
  expect(await Promise.race([waiting.promise, action])).toBeUndefined();
  await release();
  const { result } = await action;
  expect(claims).toBe(1);
  return result;
}

test.each(["role:combobox:Colour", "css:#colour", "Ref", "unchanged"])(
  "a pending choice checks %s again when its option arrives",
  async (selector) => {
    const { run_id } = await order();
    await page.setContent(
      '<select id=colour aria-label=Colour onchange="document.title+=1"><option>Red</option></select>',
    );
    const view = await live.execute(v.parse(snapshot, {}));
    const target = selector === "Ref" ? view.text.match(/((?:f\d+)?e\d+) combobox Colour/)?.[1] : selector;
    const steps = [
      { op: "select", target: selector === "unchanged" ? "role:combobox:Colour" : target, value: "Blue" },
    ];
    const cmd = v.parse(act, { run_id, snapshot_id: live.newest, steps });
    const result = await afterClaim(
      (claim) => live.executeRecorded(cmd, { id: run_id, pages: ["/orders"], claim }),
      () =>
        page.locator("select").evaluate((select, changed) => {
          if (changed) select.setAttribute("aria-label", "Size");
          (select as HTMLSelectElement).add(new Option("Blue"));
        }, selector !== "unchanged"),
    );
    expect(await page.title()).toBe(selector === "unchanged" ? "1" : "");
    expect(result).toMatchObject(
      selector === "unchanged"
        ? { ok: true, steps_completed: 1 }
        : { ok: false, steps_completed: 0, halted: "unsent" },
    );
  },
);
async function preparation() {
  const { image, snapshot_id, run_id } = await order();
  const token = image.match(/((?:f\d+)?e\d+) row\b/)?.[1];
  expect(token, image).toBeDefined();
  const authority = new Approvals(root, () => loadConfig(join(root, ".dokimos/config.toml"), { safe: true }));
  const target: Preparation = {
    batch: run_id,
    revision: "rev",
    build: "build",
    case: "C1",
    record: "sample",
    row: `${snapshot_id}:${token}`,
    snapshot_id,
    live: {
      account: ["#account", "Sandbox"],
      role: ["#role", "Manager"],
      agency: ["#agency", "South"],
      route: "/orders",
      ready: ["h1", "Orders"],
      identity: ["#sample", "Sample"],
      state: ["#state", "Draft"],
      prepare: {
        designation: "user",
        record: "sample",
        effects: ["save"],
        button: "Save",
        after: "Pending",
        cleanup: "restore",
      },
    },
  };
  const command = v.parse(act, {
    run_id,
    snapshot_id,
    steps: [{ op: "click", scope: token, target: "role:button:Save" }],
  });
  const execute = (claim: () => boolean) => {
    writeFileSync(join(personalStorage(true), "effects.allow"), authority.key(target, "save"), {
      mode: 0o600,
    });
    return live.executeRecorded(command, {
      id: run_id,
      pages: ["/orders"],
      claim,
      change: { target, authority, grants: authority.authorize(target) },
    });
  };
  return { target, execute };
}
test("a change verifies the selected row, Agency and resulting state on screen", async () => {
  const { target, execute: perform } = await preparation();
  let attempts = 0;
  const execute = () => perform(() => ++attempts === 1);
  expect((await execute()).result?.ok).toBe(false);
  expect(attempts).toBe(0);
  target.live.agency[1] = "North";
  target.live.agency[0] = ".agency";
  expect((await execute()).result?.ok).toBe(false);
  expect(attempts).toBe(0);
  target.live.agency[0] = "#agency";
  const result = await execute();
  expect(result.result?.ok, JSON.stringify(result)).toBe(true);
  expect(attempts).toBe(1);
  expect((await live.execute(v.parse(snapshot, {}))).text).toContain("Pending");
});
test.each(["agency", "role", "sample", "grant", "unchanged"])(
  "a covered Save rechecks %s against its one original approval",
  async (which) => {
    const { target, execute } = await preparation();
    target.live.agency[1] = "North";
    await page.evaluate(() => {
      const cover = document.createElement("div");
      cover.style.cssText = "position:fixed;inset:0";
      cover.id = "cover";
      document.body.append(cover);
      document.querySelector("tr button")?.addEventListener("click", () => {
        document.title += "saved";
      });
    });
    const result = await afterClaim(execute, async () => {
      if (which === "grant") writeFileSync(join(personalStorage(true), "effects.allow"), "");
      await page.evaluate((id) => {
        const marker = document.getElementById(id);
        if (marker) marker.textContent = "Other";
        document.getElementById("cover")?.remove();
      }, which);
    });
    const stable = which === "unchanged";
    expect(await page.title()).toBe(stable ? "saved" : "");
    expect(result).toMatchObject({ ok: stable, steps_completed: Number(stable) });
  },
);
test.each(["route", "form", "Agency", "unchanged"])(
  "a recorded button without a Ref rechecks %s after pointer movement",
  async (which) => {
    const { run_id } = await order();
    const target = "role:button:Review";
    await page.evaluate((which) => {
      const button = document.createElement("button");
      button.textContent = "Review";
      button.addEventListener("click", () => {
        document.title += `pressed ${button.textContent}`;
      });
      const form = document.createElement("form");
      form.id = "send";
      form.onsubmit = () => false;
      button.onmousemove = () => {
        if (document.title) button.textContent = "Archive";
        document.title += "reached";
        if (which === "route") history.pushState(null, "", "/elsewhere");
        if (which === "form") button.setAttribute("form", "send");
        const agency = document.getElementById("agency");
        if (which === "Agency" && agency) agency.textContent = "Other";
      };
      document.body.append(button, form);
    }, which);
    await live.execute(v.parse(snapshot, {}));
    const current = { case: "C1", attempt: 1 };
    const navigation =
      which === "form" || which === "unchanged"
        ? { path: "/orders", op: "click", target, code: { file: "app.ts", line: 1, text: "toggle()" } }
        : undefined;
    const batch = decode({
      kind: "batch",
      ...current,
      record: "sample",
      revision: "abc",
      navigation,
      snapshot_id: live.newest,
    });
    const markers = {
      route: "/orders",
      account: ["#account", "Sandbox"],
      agency: ["#agency", "North"],
      role: ["#role", "Manager"],
      ready: ["h1", "Orders"],
    };
    const decision = decode({
      kind: "decision",
      ...current,
      rule: navigation ? "Suggestion" : "Current",
      note: "Confirmed",
      live: which === "Agency" ? markers : undefined,
    });
    if (batch.kind !== "batch" || decision.kind !== "decision") throw Error();
    const action = await live.executeRecorded(
      v.parse(act, { run_id, snapshot_id: live.newest, steps: [{ op: "click", target }] }),
      {
        id: run_id,
        pages: ["/orders"],
        claim: () => true,
        checks: { batch, decision, transitionRead: false },
      },
    );
    const stable = which === "unchanged";
    expect(await page.title()).toBe(stable ? "reachedpressed Review" : "reached");
    expect(action.result).toMatchObject({ ok: stable, steps_completed: Number(stable) });
  },
);
test("recorded API evidence observes a real submit, readback requests stop before dispatch", async () => {
  const { image, snapshot_id, run_id } = await order();
  const target = image.match(/((?:f\d+)?e\d+) button Submit/)?.[1];
  const cmd = v.parse(act, { run_id, snapshot_id, steps: [{ op: "click", target }] });
  const seen: unknown[] = [];
  const run = (requires: "readback" | "status") =>
    live.executeRecorded(cmd, {
      id: run_id,
      pages: ["/orders"],
      claim: () => true,
      api: { method: "POST", path: "/api/orders", status: 200, requires },
      status: (value) => seen.push(value),
    });
  expect((await run("readback")).result?.steps_completed).toBe(0);
  expect(seen[0]).toMatchObject({ gap: expect.stringMatching(/disabled/) });
  const status = await run("status");
  expect(status.result?.ok, JSON.stringify([status, seen])).toBe(true);
  expect(seen[1]).toEqual({ status: 200 });
});
test("a conflict while waiting for a covered API control stops the gesture before hover", async () => {
  const { image, snapshot_id, run_id } = await order();
  const target = image.match(/((?:f\d+)?e\d+) button Submit/)?.[1];
  const cmd = v.parse(act, { run_id, snapshot_id, steps: [{ op: "click", target }] });
  await page.locator("h1").click();
  await page.evaluate(() => {
    const cover = document.createElement("div");
    cover.style.cssText = "position:fixed;inset:0";
    cover.id = "cover";
    document.body.append(cover);
    document.addEventListener("mouseover", (event) => {
      if (event.target instanceof HTMLButtonElement) {
        document.title = "hovered";
        void fetch("/api/orders", { method: "POST" });
      }
    });
  });
  const seen: unknown[] = [];
  const before = hits;
  const result = await afterClaim(
    (claim) =>
      live.executeRecorded(cmd, {
        id: run_id,
        pages: ["/orders"],
        claim,
        api: { method: "POST", path: "/api/orders", status: 200 },
        status: (value) => seen.push(value),
      }),
    () =>
      page.evaluate(async () => {
        await fetch("/api/orders?before").then((r) => r.text());
        document.getElementById("cover")?.remove();
      }),
  );
  expect(seen).toEqual([{ gap: "ambiguous" }]);
  expect(result).toMatchObject({ ok: false, steps_completed: 0 });
  expect(await page.title()).toBe("");
  expect(hits - before).toBe(1);
});
test("a recorded check binds a scan to the selected page without evidence from another frame", async () => {
  const { image, snapshot_id, run_id } = await order();
  const target = image.match(/((?:f\d+)?e\d+) button Add/)?.[1];
  const seen: unknown[] = [];
  const result = await live.executeRecorded(
    v.parse(act, {
      run_id,
      snapshot_id,
      snapshot: false,
      steps: [{ op: "check", target, value: "visible" }],
    }),
    {
      id: run_id,
      pages: ["/orders"],
      claim: () => true,
      accessibility: { required: "button-name" },
      scanned: (value) => seen.push(value),
    },
  );
  expect(result.result?.ok, JSON.stringify([result, seen])).toBe(true);
  expect(seen[0]).toMatchObject({ gap: "" });
  const failed = await live.executeRecorded(
    v.parse(act, { run_id, snapshot_id, steps: [{ op: "check", target, value: "disabled" }] }),
    {
      id: run_id,
      pages: ["/orders"],
      claim: () => true,
      accessibility: { required: "button-name" },
      scanned: (value) => seen.push(value),
    },
  );
  expect(failed.result?.ok).toBe(false);
  expect(seen[1]).toMatchObject({ gap: "changed state", rules: [] });
});
test("a field state check accepts a short Ref with its Snapshot ID and withholds the number", async () => {
  const { image, snapshot_id } = await order();
  const target = image.match(/((?:f\d+)?e\d+) spinbutton Count/)?.[1];
  const result = await live.execute(v.parse(act, { steps: [{ op: "field_state", target }], snapshot_id }));
  expect(result.result?.field_state, JSON.stringify(result)).toMatchObject({
    type: "number",
    editable: true,
  });
  expect(JSON.stringify([result, image])).not.toContain("8231");
});
test("a malformed later selector refuses the entire batch before the first click", async () => {
  await order();
  for (const target of ["css:#", "css:.", "css:button,,input", "css:[id", "css:[id="]) {
    for (const op of ["check", "wait"]) {
      const later = op === "wait" ? { op, target } : { op, target, value: "visible" };
      const result = await live.execute(
        v.parse(act, { steps: [{ op: "click", target: "role:button:Add" }, later] }),
      );
      expect(result.result?.steps_completed, JSON.stringify(result)).toBe(0);
      expect(result.result?.screenshot_path).toBeNull();
    }
  }
});
test("a recorded browser diagnostic is available to the journal without returning message text to MCP", async () => {
  const { run_id } = await order();
  const rows: unknown[] = [];
  const result = await live.executeRecorded(
    v.parse(act, { run_id, steps: [{ op: "click", target: "role:button:Warn" }] }),
    { id: run_id, pages: ["/orders"], claim: () => true, diagnostics: (observed) => rows.push(observed) },
  );
  expect(result.result?.evidence?.console).toBe(1);
  expect(rows).toMatchObject([{ details: [{ kind: "console" }], dropped: 0, raw: false }]);
  expect(JSON.stringify([rows, result])).not.toContain("unprinted");
});

test.each(["stale", "unknown"])(
  "a %s result at the final claim withholds private details and never suggests replay",
  async (kind) => {
    const { run_id, snapshot_id } = await order();
    const cmd = v.parse(act, { run_id, snapshot_id, steps: [{ op: "click", target: "role:button:Add" }] });
    const refused = await live.executeRecorded(cmd, {
      id: run_id,
      pages: ["/orders"],
      claim() {
        if (kind === "stale") return false;
        throw new Error("Private storage failure /private/run");
      },
    });
    expect(refused.result).toMatchObject({
      ok: false,
      steps_completed: 0,
      error: expect.stringMatching(/Never replay/),
    });
    if (kind === "stale") expect(refused.result?.error).toMatch(/run changed.*report RUN/i);
    expect(JSON.stringify(refused)).not.toMatch(/private|send it again|Nothing was sent/i);
    const count = await live.execute(
      v.parse(act, { steps: [{ op: "check", target: "css:#count", value: "text=0" }] }),
    );
    expect(count.result?.ok).toBe(true);
  },
);
