import { existsSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { type Browser, chromium } from "playwright-core";
import { PNG } from "pngjs";
import { parse } from "valibot";
import { beforeAll, expect, onTestFinished, test } from "vitest";
import { execute } from "../src/browser/recorded.ts";
import { LivePage } from "../src/browser/session.ts";
import { loadConfig } from "../src/core/config.ts";
import { act } from "../src/core/models.ts";
import { connectMap } from "../src/store/db.ts";
import { evaluateRun, readRun, record } from "../src/store/report.ts";
import { browserPath } from "./browser-path.ts";
import { recordedRun } from "./run-client.ts";

let browser: Browser;
beforeAll(async () => {
  browser = await chromium.launch({ executablePath: browserPath, headless: true });
  return () => browser.close();
});

async function trial(transition = false) {
  const pages = ["/items"];
  const item = {
    id: "C1",
    intent: "CHECK BEHAVIOR",
    criteria: ["Shown"],
    pages,
    prerequisites: [],
    transition,
  };
  const { workspace, db, decision, batch } = await recordedRun(
    (_, res) => res.writeHead(200, { "content-type": "text/html" }).end("<button id='ok'>Shown</button>"),
    { pages, start: { cases: [item] } },
  );
  const folder = join(workspace, ".dokimos/runs/trial");
  const cfg = loadConfig(join(workspace, ".dokimos/config.toml"));
  const map = connectMap(join(workspace, ".dokimos/map.db"));
  const page = await browser.newPage({ viewport: { width: 200, height: 120 } });
  let id = 0;
  const seen = new Set<string>();
  let afterSave: ((path: string) => void) | undefined;
  const live = new LivePage(page, cfg, map, () => ++id, workspace, {
    active() {
      if (existsSync(folder)) {
        for (const name of readdirSync(folder)) {
          if (!name.endsWith(".png") || seen.has(name)) continue;
          seen.add(name);
          afterSave?.(join(folder, name));
        }
      }
      return true;
    },
  });
  onTestFinished(async () => {
    await live.close();
    await page.close();
    map.close();
  });
  await page.goto(`${cfg.app.base_url}/items`);
  live.boot();
  const append = (data: unknown) => record(db, "trial", data, { workspace });
  const run = async (onSave?: (path: string) => void, fail = false) => {
    afterSave = onSave;
    const { batch: run_id } = append(seen.size ? batch() : [decision(), batch()]);
    const steps = [{ op: "check", target: "css:#ok", value: fail ? "disabled" : "visible" }];
    const cmd = parse(act, { steps, run_id, screenshot: !fail, snapshot: false });
    const out = await execute(live, cmd, workspace);
    expect(JSON.stringify(out)).not.toMatch(/sha256|digest|image_gap/);
    expect(out.result?.batch, JSON.stringify(out)).toBe(run_id);
    return out.result;
  };
  const grade = () => evaluateRun(db, "trial", workspace).results[0]?.verdict;
  const assess = (batch: string, fail = false) =>
    append({
      kind: "assessment",
      case: "C1",
      attempt: 1,
      batch,
      actual: "Shown",
      decisive: true,
      conclusion: fail ? "contradiction" : "match",
      viewed: true,
    });
  return { page, run, grade, assess, journal: () => readRun(db, "trial"), workspace };
}

test.each([false, true])(
  "replacing a captured picture before recording blocks credit (automatic failure %s)",
  async (fail) => {
    const t = await trial();
    let restore: (() => void) | undefined;
    const result = await t.run((path) => {
      const original = readFileSync(path);
      const other = PNG.sync.read(original);
      other.data.writeUInt32BE(0x00ff00ff, 0);
      writeFileSync(path, PNG.sync.write(other));
      restore = () => writeFileSync(path, original);
    }, fail);
    expect(result?.ok).toBe(!fail);
    expect(result?.screenshot_path).toMatch(fail ? /\/fail-.*\.png$/ : /\.png$/);
    t.assess(result?.batch ?? "", fail);
    expect(t.grade()).toBe("BLOCKED");
    expect(restore).toBeDefined();
    restore?.();
    expect(t.grade()).toBe("BLOCKED");
  },
);

test.each(["first", "second", "resize"])(
  "a transition distinguishes %s checkpoint replacement from a resize",
  async (change) => {
    const t = await trial(true);
    const replace = (path: string) => {
      writeFileSync(path, PNG.sync.write(new PNG({ width: 240, height: 150 })));
    };
    await t.run(change === "first" ? replace : undefined);
    if (change === "resize") await t.page.setViewportSize({ width: 240, height: 150 });
    const result = await t.run(change === "second" ? replace : undefined);
    const last = t.journal().at(-1);
    expect(last?.diff_path).toBeUndefined();
    if (change === "resize") expect(last?.dimension_mismatch).toBe(true);
    else {
      expect(last?.dimension_mismatch).toBeUndefined();
      expect(last?.visual_gap).toBe(true);
    }
    t.assess(result?.batch ?? "");
    expect(t.grade()).toBe("BLOCKED");
  },
);

test("a sign-in stop after capture drops the original result and keeps only diagnostic evidence", async () => {
  const t = await trial();
  const login = new URL("/login", t.page.url()).href;
  let saved = "";
  const result = await t.run((path) => {
    saved ||= path;
    t.page.url = () => login;
  });
  expect(saved).toMatch(/\.png$/);
  expect(result).toMatchObject({ ok: false, auth_expired: true, screenshot_path: null });
  expect(result?.stop_screenshot).toMatch(/\/stop-.*\.png$/);
  const entries = t.journal().slice(-2);
  expect(entries).toMatchObject([
    { kind: "observation", error: "safety", screenshot: null, stop_screenshot: result?.stop_screenshot },
    { kind: "fault", category: "safety" },
  ]);
  expect(JSON.stringify(entries)).not.toMatch(/sha256|image_gap|visual_gap/);
});
