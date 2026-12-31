import { type EventEmitter, once } from "node:events";
import { mkdirSync, mkdtempSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { setImmediate } from "node:timers/promises";
import { type Browser, chromium, type Page } from "playwright-core";
import { PNG } from "pngjs";
import * as v from "valibot";
import { afterAll, beforeAll, expect, onTestFinished, test } from "vitest";
import { LivePage } from "../src/browser/session.ts";
import { loadConfig } from "../src/core/config.ts";
import { trustWorkspace } from "../src/core/files.ts";
import { act } from "../src/core/models.ts";
import { readPng } from "../src/core/png.ts";
import { connectMap } from "../src/store/db.ts";
import { browserPath } from "./browser-path.ts";

const pages = new Map<string, string>();
const app = createServer((req, res) => {
  const path = req.url ?? "";
  if (path === "/hang") return;
  if (path === "/expired") return res.writeHead(302, { location: "/login" }).end();
  res.writeHead(200, { "content-type": "text/html" }).end(pages.get(path) ?? "<title>ready</title>");
});
let port = 0,
  browser: Browser;
const base = () => `http://127.0.0.1:${port}`;
const other = () => `http://localhost:${port}`;
beforeAll(async () => {
  app.listen(0);
  await once(app, "listening");
  const address = app.address();
  if (!address || typeof address === "string") throw new Error();
  port = address.port;
  browser = await chromium.launch({ executablePath: browserPath, headless: true });
}, 20000);
afterAll(async () => {
  await browser.close();
  app.closeAllConnections();
  app.close();
});
const block = (attrs: string) =>
  `<div ${attrs} style="width:100px;height:40px;background:rgb(0,160,0)">x</div>`;
const frame = (src: string, attrs = "") =>
  `<iframe ${attrs} src="${src}" style="display:block;width:200px;height:80px;border:0;background:rgb(0,0,200)"></iframe>`;
const shell = (body: string) => `<!doctype html><style>*{margin:0}</style>${body}`;
async function live(clock: { now?: () => number } = {}) {
  const root = mkdtempSync(join(tmpdir(), "pictures-"));
  mkdirSync(join(root, ".dokimos"), { mode: 0o700 });
  const path = join(root, ".dokimos/config.toml");
  writeFileSync(
    path,
    `[policy]\nenvironment="isolated"\n[app]\nbase_url="${base()}"\n[browser]\nsettle_timeout_seconds=2\nmask_selectors=[".customer"]\n`,
    {
      mode: 0o600,
    },
  );
  const db = connectMap(join(root, ".dokimos/map.db"));
  const context = await browser.newContext({ viewport: { width: 400, height: 300 } });
  let id = 0;
  const page = await context.newPage();
  trustWorkspace(root);
  const view = new LivePage(page, loadConfig(path), db, () => ++id, root, { clock });
  onTestFinished(async () => {
    await view.close();
    await context.close();
    db.close();
    rmSync(root, { recursive: true, force: true });
  });
  const run = async (steps: v.InferInput<typeof act>["steps"], more = {}) => {
    const out = await view.execute(v.parse(act, { run_id: "demo", steps, screenshot: true, ...more }));
    if (!out.result) throw new Error(out.error);
    return out.result;
  };
  const pixel = (file: string | null | undefined, x: number, y: number) => {
    const image = PNG.sync.read(readPng(join(root, file ?? "missing")));
    return [...image.data.subarray((y * image.width + x) * 4).subarray(0, 3)].join();
  };
  const colors = (file: string | null | undefined) => {
    const { data } = PNG.sync.read(readPng(join(root, file ?? "missing")));
    let red = 0,
      green = 0;
    for (let i = 0; i < data.length; i += 4) {
      if ((data[i] ?? 0) > 150 && (data[i + 1] ?? 0) < 80 && (data[i + 2] ?? 0) < 80) red++;
      if (data[i] === 0 && data[i + 1] === 160 && data[i + 2] === 0) green++;
    }
    return { red, green };
  };
  return { page, run, pixel, colors, root, leaks: (file: string) => colors(file).red > 0 };
}
const covered = "255,0,255",
  green = "0,160,0";

test("private fields and configured selectors are covered, and other content stays visible", async () => {
  const { run, pixel } = await live();
  const marked = ["data-pii", 'class="customer"', 'autocomplete="cc-number"', ""];
  pages.set("/mix", shell(`${marked.map(block).join("")}<input type="password" value="hidden">`));
  const seen = await run([{ op: "goto", target: "/mix" }]);
  expect(seen.ok, seen.error ?? "").toBe(true);
  expect(marked.map((_, i) => pixel(seen.screenshot_path, 60, 20 + i * 40))).toEqual([
    covered,
    covered,
    covered,
    green,
  ]);
  expect(pixel(seen.screenshot_path, 60, 170)).toBe(covered);
  expect(seen.covered).toBeUndefined();
  pages.set("/none", shell(`${block("")}<input autocomplete="name" style="background:rgb(0,160,0)">`));
  const none = await run([{ op: "goto", target: "/none" }]);
  expect([20, 50].map((y) => pixel(none.screenshot_path, 60, y))).toEqual([green, green]);
});

const artwork = (paint: string) =>
  `<i style="position:absolute;left:50px;top:30px;width:80px;height:30px;${paint}"></i>`;
const panel = `<div data-pii style="display:contents">${artwork("background:red")}</div>`;
const neighbour = artwork("left:300px;top:240px;background:#00a000");
const generated = (extra = "") =>
  `<style>b::after{color:red;position:absolute;left:90px;content:"Label"}</style><div data-pii style="width:40px;height:40px;overflow:hidden;${extra}"><b></b></div>`;
test.each([
  ["a generated label", generated()],
  ["a label outside a size container", generated("contain:size")],
  ["an offset shadow", '<span class="customer"><b style="text-shadow:90px 0 red">Name</b></span>'],
  ...["first-letter", "first-line", "marker"].map((part) => [
    `a ${part} shadow`,
    `<style>li::${part}{text-shadow:130px 0 red}</style><ol><li data-pii style="width:40px">Name</li></ol>`,
  ]),
])("a picture is withheld if %s escapes the mask", async (_, html) => {
  const { run } = await live();
  pages.set("/unbounded", shell(html));
  const seen = await run([{ op: "goto", target: "/unbounded" }], { snapshot: false });
  expect(seen).toMatchObject({ ok: false, screenshot_path: null, halted: "cropped" });
  expect(seen.error).toBe("Screenshot unavailable. Never replay an action.");
});
test("uncertain lettering in a frame covers just that frame", async () => {
  const { run, pixel, colors } = await live();
  pages.set("/child", shell(generated()));
  pages.set("/host", shell(frame("/child") + neighbour));
  const seen = await run([{ op: "goto", target: "/host" }]);
  expect(seen).toMatchObject({ ok: true, covered: "frame" });
  expect(pixel(seen.screenshot_path, 190, 70)).toBe(covered);
  expect(colors(seen.screenshot_path)).toEqual({ red: 0, green: 2400 });
});

test.each([
  ["same site", () => "/child", ""],
  ["another site", () => `${other()}/child`, ""],
  ["a sandbox", () => "/child", "sandbox"],
])("a frame from %s is covered only where it is private", async (_, src, attrs) => {
  const { run, pixel } = await live();
  pages.set("/child", shell(block("data-pii") + block("")));
  pages.set("/host", shell(frame(src(), attrs)));
  const { screenshot_path, covered: whole } = await run([{ op: "goto", target: "/host" }]);
  expect([20, 60].map((y) => pixel(screenshot_path, 60, y))).toEqual([covered, green]);
  expect(whole).toBeUndefined();
});

test("a frame that never answers is covered whole, and its neighbours are not", async () => {
  const { run, pixel } = await live();
  pages.set("/child", shell(block("")));
  pages.set("/host", shell(frame("/child") + frame("/hang") + block("")));
  const start = Date.now();
  const seen = await run([{ op: "goto", target: "/host" }]);
  expect(Date.now() - start).toBeLessThan(12000);
  expect(seen.screenshot_path, seen.error ?? "").toBeTruthy();
  expect([20, 120, 180].map((y) => pixel(seen.screenshot_path, 60, y))).toEqual([green, covered, green]);
  expect(seen.covered).toBe("frame");
}, 20000);

test("a frame that appears during the picture is covered", async () => {
  const { page, run, pixel } = await live();
  pages.set("/child", shell(block("data-pii")));
  pages.set("/late", shell("<main></main>"));
  await run([{ op: "goto", target: "/late" }], { screenshot: false });
  const take = page.screenshot.bind(page);
  let added = false;
  page.screenshot = async (options) => {
    if (!added) {
      added = true;
      await page.locator("main").evaluate((el, html) => {
        el.innerHTML = html;
      }, frame("/child"));
      await page.waitForEvent("framenavigated");
    }
    return take(options);
  };
  const seen = await run([{ op: "wait", target: "css:html" }]);
  expect(pixel(seen.screenshot_path, 150, 60)).toBe(covered);
  expect(seen.covered).toBe("frame");
});

test("a checked control inside a covered frame is reported as hidden proof", async () => {
  const { page, run } = await live();
  pages.set("/child", shell(block('data-testid="total"')));
  pages.set("/host", shell(frame("/child")));
  const opened = await run([{ op: "goto", target: "/host" }]);
  const [, snapshot_id] = opened.snapshot?.match(/snapshot=(s\d+)/) ?? [];
  const [, scope] = opened.snapshot?.match(/ (f\d+) iframe/) ?? [];
  const take = page.screenshot.bind(page);
  let failed = false;
  page.screenshot = async (options) => {
    if (!failed) {
      failed = true;
      throw new Error("timeout");
    }
    return take(options);
  };
  const seen = await run([{ op: "check", scope, target: "testid:total", value: "visible" }], { snapshot_id });
  expect(seen.ok, seen.error ?? "").toBe(true);
  expect(seen.covered).toBe("proof");
});

test("a picture that cannot be masked is not saved, and the finished step stays certain", async () => {
  const { page, run } = await live();
  pages.set("/mix", shell(block("data-pii")));
  await run([{ op: "goto", target: "/mix" }], { screenshot: false });
  page.screenshot = async () => {
    throw new Error("timeout");
  };
  const seen = await run([{ op: "wait", target: "css:div" }]);
  expect(seen).toMatchObject({ ok: false, screenshot_path: null, halted: "cropped", steps_completed: 1 });
  expect(seen.error).toContain("Screenshot unavailable");
});

test.each([
  ["lost sign-in", "/expired", true],
  ["leaving for another site", "/leave", false],
])("%s leaves one stop picture with every field covered", async (_, target, expired) => {
  const { page, run, pixel, colors } = await live();
  const form = shell(
    `<input style="display:block;width:100px;height:40px" value="ann@example.test">${panel}${neighbour}`,
  );
  pages.set("/login", form);
  pages.set("/plain", form);
  pages.set("/leave", shell(`<script>setTimeout(()=>{location="${other()}/plain"},200)</script>`));
  const stopped = await run([
    { op: "goto", target },
    { op: "wait", target: "role:textbox:Never" },
  ]);
  expect(stopped).toMatchObject({ ok: false, auth_expired: expired, screenshot_path: null });
  expect(stopped.stop_screenshot).toMatch(/^\.dokimos\/runs\/demo\/stop-[\w-]+\.png$/);
  expect(pixel(stopped.stop_screenshot, 60, 20)).toBe(covered);
  expect(colors(stopped.stop_screenshot)).toEqual({ red: 0, green: 2400 });
  expect(stopped.snapshot).toBeUndefined();
  expect((await run([{ op: "goto", target: "/" }])).stop_screenshot).toBeUndefined();
  await page.close();
});

const secret = "color:rgb(200,0,0);background:rgb(200,0,0);font-size:30px";
const card = (name: string) => `<input autocomplete="${name}" style="background:red">`;
const slotted = (content: string) =>
  `<x-card>${content}</x-card><script>document.querySelector("x-card").attachShadow({mode:"open"}).innerHTML="<slot data-pii></slot>"</script>`;
test.each([
  ["has capitalized card fields", card("CC-NAME") + card("billing Cc-Number")],
  ["contains a background but has no box", panel],
  [
    "has a border outside a configured mask",
    `<div class="customer" style="width:10px;height:10px">${artwork("border-bottom:8px solid red")}</div>`,
  ],
  ["holds a gradient through a slot", slotted(artwork("background:linear-gradient(red,red)"))],
  [
    "contains a clipped shadow and generated label",
    '<style>b::before{content:"Label";color:red}</style><div data-pii style="overflow:hidden;width:100px;height:60px;text-shadow:120px 0 red"><b>Name</b></div>',
  ],
  ["has generated lettering under display:none", generated("display:none")],
  ["is inside a hidden ancestor", `<div style="display:none">${generated()}</div>`],
  ["has empty generated content", '<style>b:before{content:""}</style><b data-pii>Name</b>'],
  [
    "has a clipped shadow in a boxless wrapper",
    '<div data-pii style="display:contents;text-shadow:25px 0 red"><div style="width:100px;overflow:hidden">Name</div></div>',
  ],
  [
    "contains a clipped background",
    `<div data-pii style="position:relative;overflow:hidden;width:100px;height:100px">${artwork("background:red;height:300px;width:350px")}</div>`,
  ],
  ["has no box of its own", `<p><span data-pii style="display:contents;${secret}">Ann Example</span></p>`],
  [
    "has text outside a flat box",
    `<p style="height:50px"><b data-pii style="display:block;height:0;${secret}">Ann</b></p>`,
  ],
  ["wraps floated content", `<div data-pii><div style="float:left;${secret}">Ann Example</div></div>`],
  ["has a very tight line", `<h1 data-pii style="line-height:0.4;${secret}">Ann</h1>`],
  [
    "is cut off with dots",
    `<p data-pii style="width:150px;overflow:hidden;white-space:nowrap;text-overflow:ellipsis;${secret}">${"Ann Example ".repeat(20)}</p>`,
  ],
  [
    "sits in a sideways scroller",
    `<div style="width:150px;overflow-x:auto"><p data-pii style="white-space:nowrap;${secret}">${"Ann Example ".repeat(20)}</p></div>`,
  ],
  [
    "holds text in a shadow root",
    `<x-name data-pii style="display:contents;${secret}"></x-name><script>document.querySelector("x-name").attachShadow({mode:"open"}).innerHTML="Ann <b>Example</b>"</script>`,
  ],
  [
    "contains a spinner",
    `<style>@keyframes s{to{rotate:360deg}}</style><div data-pii style="width:120px;height:60px;${secret}"><i style="display:block;width:30px;height:30px;border:3px dashed gray;animation:s .5s linear infinite"></i></div>`,
  ],
  [
    "sits in a scaled frame",
    `<iframe srcdoc="<p data-pii style='margin:0;${secret}'>Ann</p>" style="border:9px solid;padding:7px;width:300px;height:100px;transform:scale(.5);transform-origin:0 0"></iframe>`,
  ],
  ["is slotted into a component", slotted(`<b style="${secret}">Ann</b> <i style="${secret}">Example</i>`)],
  [
    "sits in a mirrored frame",
    `<iframe srcdoc="<body style='margin:0'><b data-pii style='${secret}'>Ann</b>" style="width:250px;height:60px;transform:scaleX(-1)"></iframe>`,
  ],
  [
    "scrolls past in a ticker",
    `<style>@keyframes t{to{transform:translateX(-300px)}}</style><div style="width:260px;overflow:hidden"><p data-pii style="width:600px;white-space:nowrap;animation:t 6s linear infinite;${secret}">Ann Example</p></div>`,
  ],
  [
    "holds an empty layer over the page",
    `<div data-pii style="width:150px;height:40px;${secret}"><i style="position:fixed;inset:0;pointer-events:none"></i>Ann</div>`,
  ],
  [
    "pulses",
    `<style>@keyframes p{50%{transform:scale(1.08)}}</style><div data-pii style="margin:20px;width:150px;height:60px;animation:p .8s infinite;${secret}">Ann</div>`,
  ],
  [
    "sits in a turned frame",
    `<iframe srcdoc="<p data-pii style='margin:0;${secret}'>Ann</p>" style="margin:90px;width:150px;height:60px;rotate:30deg"></iframe>`,
  ],
])("a marked element that %s is covered, and the rest of the page is not", async (_, html) => {
  const { run, colors } = await live();
  pages.set("/odd", shell(html + neighbour));
  const seen = await run([{ op: "goto", target: "/odd" }]);
  expect(seen.screenshot_path, seen.error ?? "").toBeTruthy();
  expect(colors(seen.screenshot_path)).toEqual({ red: 0, green: 2400 });
});
test.each([150, 250, 600])("a panel that slides in for %i ms is covered where it stops", async (ms) => {
  const { run, leaks, pixel } = await live();
  pages.set(
    "/panel",
    shell(
      `<style>#p{position:fixed;left:400px;top:60px;transition:left ${ms}ms;${secret}}#p.on{left:20px}</style><button onclick="p.className='on'">Open</button><div id=p data-pii>Ann Example</div><div style="position:absolute;left:300px;top:240px">${block("")}</div>`,
    ),
  );
  await run([{ op: "goto", target: "/panel" }], { screenshot: false });
  const seen = await run([{ op: "click", target: "role:button:Open" }]);
  expect(seen.ok, seen.error ?? "").toBe(true);
  expect(leaks(seen.screenshot_path ?? "")).toBe(false);
  expect([pixel(seen.screenshot_path, 60, 75), pixel(seen.screenshot_path, 340, 260)]).toEqual([
    covered,
    green,
  ]);
});
test("rows scrolled out of a virtual list do not cover what lies below it", async () => {
  const { run, leaks, pixel } = await live();
  const rows = Array.from(
    { length: 30 },
    (_, i) =>
      `<div data-pii style="position:absolute;top:${i * 30}px;height:30px;width:200px;${secret}">Ann</div>`,
  );
  const list = `<div style="position:relative;height:90px;width:200px;overflow:auto"><div style="position:relative;height:900px">${rows.join("")}</div></div>`;
  pages.set("/list", shell(list + block("")));
  const seen = await run([{ op: "goto", target: "/list" }]);
  expect(leaks(seen.screenshot_path ?? "")).toBe(false);
  expect(pixel(seen.screenshot_path, 60, 45)).toBe(covered);
  expect(pixel(seen.screenshot_path, 60, 115)).toBe(green);
});
test("text that is cut off leaves its neighbour on the same line visible", async () => {
  const { run, leaks, pixel } = await live();
  const name = `<p data-pii style="width:150px;overflow:hidden;white-space:nowrap;text-overflow:ellipsis;${secret}">${"Ann Example ".repeat(20)}</p>`;
  pages.set("/line", shell(`<div style="display:flex">${name}${block("")}</div>`));
  const seen = await run([{ op: "goto", target: "/line" }]);
  expect(leaks(seen.screenshot_path ?? "")).toBe(false);
  expect(pixel(seen.screenshot_path, 200, 20)).toBe(green);
});
test("thousands of cut-off cells are covered without slowing the picture down", async () => {
  const { run, leaks } = await live();
  const cell = `<td><div data-pii style="width:40px;overflow:hidden;white-space:nowrap;${secret}">Ann Example Longname</div></td>`;
  pages.set("/table", shell(`<table>${`<tr>${cell.repeat(8)}</tr>`.repeat(1200)}</table>`));
  await run([{ op: "goto", target: "/table" }], { screenshot: false, snapshot: false });
  const start = Date.now();
  const seen = await run([{ op: "wait", target: "css:html" }], { snapshot: false });
  expect(Date.now() - start).toBeLessThan(3000);
  expect(leaks(seen.screenshot_path ?? "")).toBe(false);
});
test("a checked control under a covered area is reported as hidden proof", async () => {
  const { run } = await live();
  pages.set("/under", shell(`<button data-pii>Ann</button><button>Save</button>`));
  await run([{ op: "goto", target: "/under" }], { screenshot: false });
  const hidden = await run([{ op: "check", target: "role:button:Ann", value: "visible" }]);
  expect(hidden).toMatchObject({ ok: true, covered: "proof" });
  for (const target of ["role:button:Save", "css:body"]) {
    const shown = await run([{ op: "check", target, value: "visible" }]);
    expect(shown.covered, target).toBeUndefined();
  }
});

const hide = `<div data-pii style="width:100px;height:40px;${secret}">Ann</div>`;
test.each([
  ["an object", '<object data="/child" style="display:block;width:200px;height:80px"></object>'],
  [
    "a hidden shadow root",
    '<div id=box></div><script>box.attachShadow({mode:"closed"}).innerHTML=`<iframe src="/child"></iframe>`</script>',
  ],
])("private content in %s is never saved, also when the first picture fails", async (_, html) => {
  const { page, run, leaks } = await live();
  pages.set("/child", shell(hide));
  pages.set("/host", shell(html));
  const first = await run([{ op: "goto", target: "/host" }]);
  expect(first.screenshot_path, first.error ?? "").toBeTruthy();
  expect(leaks(first.screenshot_path ?? "")).toBe(false);
  const take = page.screenshot.bind(page);
  let failed = false;
  page.screenshot = async (options) => {
    if (failed) return take(options);
    failed = true;
    throw new Error("timeout");
  };
  const { screenshot_path } = await run([{ op: "wait", target: "css:html" }]);
  expect(screenshot_path).toBeTruthy();
  expect(leaks(screenshot_path ?? "")).toBe(false);
});

test.each([
  ["frames reload", frame("/reload") + frame("/reload")],
  [
    "the page moves the value",
    `<main></main><script>let n=0;setInterval(()=>{document.querySelector("main").innerHTML='<p style="height:'+(n++%5)*30+'px"></p>'+${JSON.stringify(hide)}},90)</script>`,
  ],
])(
  "no picture leaks a value while %s",
  async (_, html) => {
    const { run, leaks } = await live();
    pages.set("/reload", shell(`${hide}<script>setTimeout(()=>location.reload(),350)</script>`));
    pages.set("/busy", shell(html));
    await run([{ op: "goto", target: "/busy" }], { screenshot: false, snapshot: false });
    const found: boolean[] = [];
    for (let i = 0; i < 15; i++) {
      const seen = await run([{ op: "wait", target: "css:html" }], { snapshot: false });
      if (seen.screenshot_path) found.push(leaks(seen.screenshot_path));
    }
    expect(found.length).toBeGreaterThan(0);
    expect(found).not.toContain(true);
  },
  60000,
);

test.each([
  ["a little further than measured", 35, 20, 1],
  ["much further than measured", 350, 100, 2],
])("a value that moved %s during the picture stays covered", async (_, during, after, shots) => {
  const { page, run, leaks } = await live();
  pages.set("/jump", shell(`<div id=v style="position:absolute;left:0">${hide}</div>`));
  await run([{ op: "goto", target: "/jump" }], { screenshot: false });
  const move = (left: number) =>
    page.locator("#v").evaluate((el, left) => {
      (el as HTMLElement).style.left = `${left}px`;
    }, left);
  const take = page.screenshot.bind(page);
  let count = 0;
  page.screenshot = async (options) => {
    if (count++) return take(options);
    await move(during);
    const bytes = await take(options);
    await move(after);
    return bytes;
  };
  const seen = await run([{ op: "wait", target: "css:html" }]);
  expect(seen.screenshot_path, seen.error ?? "").toBeTruthy();
  expect(leaks(seen.screenshot_path ?? "")).toBe(false);
  expect(count).toBe(shots);
});
test("a picture taken while a frame reloaded is thrown away", async () => {
  const { page, run, leaks } = await live();
  pages.set("/child", shell(hide));
  pages.set("/host", shell(frame("/child")));
  await run([{ op: "goto", target: "/host" }], { screenshot: false });
  const take = page.screenshot.bind(page);
  let shots = 0;
  page.screenshot = async (options) => {
    if (shots++) return take(options);
    await page.frames()[1]?.goto(`${base()}/child`);
    return take({ type: "png" });
  };
  const seen = await run([{ op: "wait", target: "css:html" }]);
  expect(shots).toBe(2);
  expect(leaks(seen.screenshot_path ?? "")).toBe(false);
  expect(seen.covered).toBe("frame");
});

test("a failed action stays uncertain when its picture fails too", async () => {
  const { page, run } = await live();
  pages.set("/ask", shell(`<button onclick="confirm('Delete order?')">Delete</button>`));
  await run([{ op: "goto", target: "/ask" }], { screenshot: false });
  page.screenshot = async () => {
    throw new Error("timeout");
  };
  const seen = await run([{ op: "click", target: "role:button:Delete", dialog: "accept=archive" }]);
  expect(seen).toMatchObject({ ok: false, screenshot_path: null });
  expect(seen.error).toContain("did not contain the expected text");
  expect(seen.halted).toBeUndefined();
});

test("a closed window stops without a picture", async () => {
  const { page, run } = await live();
  await run([{ op: "goto", target: "/" }]);
  await page.close();
  const stopped = await run([{ op: "goto", target: "/" }]);
  expect(stopped.ok).toBe(false);
  expect(stopped.stop_screenshot).toBeUndefined();
});

function stallPicture(page: Page) {
  const pending = Promise.withResolvers<Buffer>();
  const listeners = () =>
    ["framenavigated", "frameattached", "framedetached"].flatMap((event) =>
      (page as Page & EventEmitter).listeners(event),
    );
  const before = listeners();
  const main = page.mainFrame();
  const locator = main.locator.bind(main);
  const late: string[] = [];
  let released = false;
  let started = false;
  main.locator = (...args) => {
    if (released) late.push("read");
    return locator(...args);
  };
  page.screenshot = () => {
    started = true;
    if (released) late.push("screenshot");
    return pending.promise;
  };
  return async (outcome: "success" | "failure") => {
    const remaining = listeners().filter((listener) => !before.includes(listener));
    released = true;
    expect(started).toBe(true);
    if (outcome === "success") pending.resolve(PNG.sync.write(new PNG({ width: 400, height: 300 })));
    else pending.reject(new Error("late failure"));
    await setImmediate();
    expect(late).toEqual([]);
    expect(remaining).toEqual([]);
  };
}

test.each([
  ["stop", "success"],
  ["stop", "failure"],
  ["tab", "success"],
  ["tab", "failure"],
] as const)(
  "an expired %s picture releases its listeners and stops work after a late %s",
  async (kind, outcome) => {
    const { page, run, root } = await live({ now: () => 0 });
    pages.set("/tabs", shell('<script>window.open("/help")</script>'));
    let finish: ReturnType<typeof stallPicture> | undefined;
    if (kind === "stop") finish = stallPicture(page);
    else
      page.once("popup", (tab) => {
        finish = stallPicture(tab);
      });
    const target = kind === "stop" ? "/expired" : "/tabs";
    const seen = await run([{ op: "goto", target }], { screenshot: false, snapshot: false });
    if (!finish) throw new Error("No diagnostic page");
    await finish(outcome);
    expect(seen.stop_screenshot).toBeUndefined();
    if (kind === "tab") expect(seen.tabs?.join()).toMatch(/^tab \/help 200$/m);
    expect(
      readdirSync(join(root, ".dokimos"), { recursive: true, encoding: "utf8" }).filter((name) =>
        name.endsWith(".png"),
      ),
    ).toEqual([]);
  },
  10000,
);

test.each(["finding", "placing"])(
  "a stop picture that expires while %s a frame reads no more of it",
  async (stage) => {
    let expired = false;
    let late = 0;
    const { page, run } = await live({ now: () => (expired ? 1500 : 0) });
    pages.set("/login", shell(frame("/child")));
    pages.set("/child", shell(block("data-pii")));
    page.once("frameattached", (child) => {
      const element = child.frameElement.bind(child);
      child.frameElement = async () => {
        const owner = await element();
        if (stage === "finding") expired = true;
        owner.evaluate = new Proxy(owner.evaluate, {
          apply(target, self, args) {
            if (expired) late++;
            else expired = true;
            return Reflect.apply(target, self, args);
          },
        });
        return owner;
      };
    });
    const seen = await run([{ op: "goto", target: "/expired" }]);
    expect(expired).toBe(true);
    expect(seen.stop_screenshot).toBeUndefined();
    expect(late).toBe(0);
  },
);

test.each(["lettering", "a mirror transform"])(
  "a frame covered in full after the picture because of %s is reported",
  async (reason) => {
    const { page, run, pixel } = await live();
    pages.set(
      "/child",
      shell('<b data-pii style="display:block;width:180px;height:60px;background:red"></b>'),
    );
    pages.set("/host", shell(frame("/child") + block("")));
    await run([{ op: "goto", target: "/host" }], { screenshot: false });
    const take = page.screenshot.bind(page);
    page.screenshot = async (options) => {
      const bytes = await take(options);
      if (reason === "lettering")
        await page.frames()[1]?.addStyleTag({ content: "b::after {content:'Label'}" });
      else await page.addStyleTag({ content: "iframe {transform:scaleX(-1)}" });
      return bytes;
    };
    const seen = await run([{ op: "wait", target: "css:html" }]);
    expect(seen).toMatchObject({ ok: true, covered: "frame" });
    expect(pixel(seen.screenshot_path, 190, 70)).toBe(covered);
  },
);

test.each([
  [900, [1200, 600]],
  [1490, [1200]],
] as const)(
  "a failed stop picture after %i ms may retry only with time for the next sample",
  async (elapsed, expected) => {
    let now = 0;
    const { page, run, pixel } = await live({ now: () => now });
    pages.set("/login", shell('<input style="width:100px;height:40px">'));
    const take = page.screenshot.bind(page);
    const timeouts: (number | undefined)[] = [];
    page.screenshot = async (options) => {
      timeouts.push(options?.timeout);
      if (timeouts.length > 1) return take(options);
      now = elapsed;
      throw new Error("slow failure");
    };
    const seen = await run([{ op: "goto", target: "/expired" }]);
    expect(timeouts).toEqual(expected);
    if (elapsed === 900) expect(pixel(seen.stop_screenshot, 60, 20)).toBe(covered);
    else expect(seen.stop_screenshot).toBeUndefined();
  },
);

test("a dense styled iframe grid records DOM checks and screenshots despite clipping and overlays", async () => {
  const { run } = await live();
  const rows = Array.from(
    { length: 400 },
    (_, i) =>
      `<tr style="transform:translateY(0px)"><td><span>Row ${i}</span></td><td><button><span>Act ${i}</span></button></td><td><b>Val</b></td></tr>`,
  ).join("");
  const grid = `<style>th{position:sticky;top:0;box-shadow:0 2px 4px #0002}th::before{content:"*"}#wrap{filter:drop-shadow(0 0 0 #000)}</style><div id=wrap><button style="position:relative;padding:0;border:0"><span>Order Ready</span><span style="position:absolute;inset:0;pointer-events:none"></span></button><table><thead><tr><th>H</th><th>A</th><th>B</th></tr></thead><tbody>${rows}</tbody></table></div>`;
  pages.set("/grid-child", shell(grid));
  pages.set(
    "/grid-host",
    shell(`<iframe src="/grid-child" style="width:360px;height:260px;border:0"></iframe>`),
  );
  pages.set(
    "/grid-clipped",
    shell('<div style="width:20px;overflow:hidden"><button style="width:100px">Order Ready</button></div>'),
  );
  pages.set(
    "/grid-clipped-host",
    shell(`<iframe src="/grid-clipped" style="width:360px;height:260px;border:0"></iframe>`),
  );
  pages.set(
    "/grid-covered-host",
    shell(
      `<iframe src="/grid-child" style="width:360px;height:260px;border:0"></iframe><div style="position:fixed;inset:0;pointer-events:none;background:rgba(0,0,0,0.5)"></div>`,
    ),
  );
  const opened = await run([{ op: "goto", target: "/grid-host" }], { screenshot: false });
  const sid1 = opened.snapshot?.match(/snapshot=(s\d+)/)?.[1];
  const ref = opened.snapshot?.match(/(f\d+e\d+) button Order Ready/)?.[1];
  const byRef = await run([{ op: "check", target: ref, value: "visible" }], { snapshot_id: sid1 });
  expect(byRef.ok, byRef.error ?? "").toBe(true);
  const sid2 = byRef.snapshot?.match(/snapshot=(s\d+)/)?.[1];
  const fref = byRef.snapshot?.match(/ (f\d+) iframe/)?.[1];
  const byText = await run([{ op: "check", scope: fref, target: "text:Order Ready", value: "visible" }], {
    snapshot_id: sid2,
  });
  expect(byText.ok, byText.error ?? "").toBe(true);
  for (const path of ["/grid-clipped-host", "/grid-covered-host"]) {
    const bad = await run([{ op: "goto", target: path }], { screenshot: false });
    const sid = bad.snapshot?.match(/snapshot=(s\d+)/)?.[1];
    const target = bad.snapshot?.match(/(f\d+e\d+) button Order Ready/)?.[1];
    const failed = await run([{ op: "check", target, value: "visible" }], { snapshot_id: sid });
    expect(failed, path).toMatchObject({ ok: true, screenshot_path: expect.any(String) });
  }
}, 20000);
