import { once } from "node:events";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { type Browser, chromium, type Page } from "playwright-core";
import { afterAll, beforeAll, beforeEach, expect, test } from "vitest";
import { Monitor } from "../src/browser/passive/index.ts";
import { loadConfig } from "../src/core/config.ts";
import { browserPath } from "./browser-path.ts";

let browser: Browser, page: Page, monitor: Monitor;
const server = createServer((req, res) =>
  res
    .writeHead(200, { "content-type": "text/html" })
    .end(
      req.url === "/nested"
        ? `<iframe width="740" height="535" srcdoc='${panel.replace("main", "token-932")} '></iframe>`
        : "<!doctype html><title>Fixture</title>",
    ),
);
beforeAll(async () => {
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  browser = await chromium.launch({ executablePath: browserPath, headless: false });
});
afterAll(async () => {
  await browser.close();
  server.closeAllConnections();
  server.close();
});
beforeEach(async () => {
  const address = server.address();
  if (!address || typeof address === "string") throw new Error();
  const base = `http://127.0.0.1:${address.port}`;
  const dir = mkdtempSync(join(tmpdir(), "stability-"));
  mkdirSync(join(dir, ".dokimos"), { mode: 0o700 });
  const path = join(dir, ".dokimos/config.toml");
  writeFileSync(path, `[app]\nbase_url="${base}"\n`, { mode: 0o600 });
  page = await browser.newPage({ viewport: { width: 800, height: 600 } });
  await page.goto(base);
  monitor = new Monitor(page, loadConfig(path), dir);
  monitor.begin("review");
  return async () => {
    await monitor.close();
    await page.close();
    rmSync(dir, { recursive: true, force: true });
  };
});

const panel =
  '<div id="token-1294" role="main" style="position:relative;height:300px;background:navy">Private name</div>';
async function show(html: string) {
  await page.setContent(`<!doctype html>${html}`);
  await page.evaluate(
    () => new Promise<void>((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))),
  );
}
test("an unexpected jump exposes only a safe layout hint, without leaking previous shifts", async () => {
  await show(`${panel}<script>window.PerformanceObserver=class {constructor(){throw Error()}}</script>`);
  const result = await monitor.stability(async () => {
    await page.locator("div").evaluate((el) => {
      el.style.top = "250px";
    });
  });
  expect(result).toMatchObject({ gap: "", shift_count: 1, roles: ["main"] });
  expect(result.cls_score).toBeGreaterThan(0.1);
  expect(JSON.stringify(result)).not.toMatch(/Private|token|1294/);
  expect(await monitor.stability(async () => {})).toMatchObject({
    gap: "",
    cls_score: 0,
    shift_count: 0,
    roles: [],
  });
});

async function freeze(child: boolean) {
  const target = child ? page.frames()[1] : page.mainFrame();
  if (!target) throw new Error();
  await target.evaluate(
    () =>
      new Promise<void>((resolve) =>
        setTimeout(() => {
          const end = performance.now() + 550;
          while (performance.now() < end) {}
          resolve();
        }, 0),
      ),
  );
}
test.each([true, false])(
  "one main-thread freeze counts once when the child is responsible %s",
  async (child) => {
    await show("<iframe srcdoc='<p>Ready</p>'></iframe>");
    const result = await monitor.stability(() => freeze(child));
    expect(result).toMatchObject({ gap: "", freeze_count: 1 });
    expect(result.max_blocking_ms).toBeGreaterThan(500);
  },
);

test.each(["none", "opaque", "cross-origin"])(
  "a nested shift uses a safe tag when the role is private and flags any frame gap (%s sibling)",
  async (sibling) => {
    const other =
      sibling === "opaque"
        ? '<iframe sandbox srcdoc="opaque"></iframe>'
        : sibling === "cross-origin"
          ? `<iframe src="${page.url().replace("127.0.0.1", "localhost")}"></iframe>`
          : "";
    await show(`<iframe width="780" height="570" src="/nested"></iframe>${other}`);
    const result = await monitor.stability(async () => {
      await page
        .frameLocator("iframe:first-child")
        .frameLocator("iframe")
        .locator("div")
        .evaluate((el) => {
          el.style.top = "215px";
        });
    });
    expect(result).toMatchObject({ gap: other ? "frames omitted" : "", shift_count: 1, roles: ["div"] });
    expect(result.cls_score).toBeGreaterThan(0.1);
  },
);

test("a transient frame cannot support a complete observation", async () => {
  await show(panel);
  const result = await monitor.stability(async () => {
    await page.evaluate(() => {
      const frame = document.createElement("iframe");
      document.body.append(frame);
      frame.remove();
    });
  });
  expect(result.gap).toBe("changed state");
});

test("an interrupted observation never retries an action or taints the next sample", async () => {
  await show(panel);
  let ran = 0;
  await expect(
    monitor.stability(async () => {
      ran++;
      await page.locator("div").evaluate((el) => {
        el.style.top = "210px";
      });
      throw new Error("stopped");
    }),
  ).rejects.toThrow("stopped");
  expect(ran).toBe(1);
  await show(panel);
  expect(await monitor.stability(async () => {})).toMatchObject({ gap: "", shift_count: 0, freeze_count: 0 });
});

test("a click that moves a control is expected input, never an unexpected jump", async () => {
  await show(
    `<button>Move</button>${panel}<script>document.querySelector('button').onclick=()=>{document.querySelector('div').style.top='215px'}</script>`,
  );
  const result = await monitor.stability(() => page.getByRole("button").click());
  expect(result).toMatchObject({ gap: "", shift_count: 0, cls_score: 0 });
  expect(await page.locator("div").evaluate((el) => el.style.top)).toBe("215px");
});

test("a long animation frame can exceed the paint deadline and still prove a freeze", async () => {
  await show(panel);
  const result = await monitor.stability(() =>
    page.evaluate(() => {
      requestAnimationFrame(() => {
        const end = performance.now() + 1700;
        while (performance.now() < end) {}
      });
    }),
  );
  expect(result.freeze_count).toBeGreaterThan(0);
  expect(result.max_blocking_ms).toBeGreaterThan(1500);
});

test("navigation while the observer starts stops dispatch on the new Page", async () => {
  await show('<button onclick="this.remove()">Save</button>');
  const moving = page.evaluate(() => history.pushState(null, "", "/other"));
  let clicks = 0;
  const attempt = monitor.stability(async () => {
    clicks++;
    await page.locator("button").click();
  });
  await expect(attempt).rejects.toThrow(/changed/);
  await moving;
  expect(clicks).toBe(0);
  expect(await page.locator("button").count()).toBe(1);
});
