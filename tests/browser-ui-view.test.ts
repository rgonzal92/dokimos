import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { type Browser, chromium } from "playwright-core";
import * as v from "valibot";
import { afterAll, beforeAll, expect, onTestFinished, test } from "vitest";
import { View } from "../src/browser/ui/index.ts";
import { loadConfig } from "../src/core/config.ts";
import { trustWorkspace } from "../src/core/files.ts";
import { act, qualify, snapshot } from "../src/core/models.ts";
import { connectMap } from "../src/store/db.ts";
import { intentNames, pageHints, pageId, rememberControl, visit } from "../src/store/navigation.ts";
import { browserPath } from "./browser-path.ts";

let browser: Browser;
const server = createServer((_, res) => {
  res.writeHead(200, { "Content-Type": "text/html" });
  res.end("<body>Home</body>");
});
let base: string;
beforeAll(async () => {
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const address = server.address();
  if (!address || typeof address === "string") throw new Error();
  base = `http://127.0.0.1:${address.port}`;
  browser = await chromium.launch({
    headless: false,
    executablePath: browserPath,
  });
  // A click waits for redraws. On a cold machine Chrome can take seconds to draw its first frame.
  const page = await browser.newPage();
  await page.evaluate(() => new Promise(requestAnimationFrame));
  await page.close();
}, 30000);
afterAll(async () => {
  server.close();
  await browser?.close();
});
async function live(
  html: string,
  extra = "",
  settle = async () => {},
  check = async () => {},
  clock?: { sleep: (ms: number) => Promise<void> },
) {
  const root = mkdtempSync(join(tmpdir(), "ui-view-"));
  mkdirSync(join(root, ".dokimos"), { mode: 0o700 });
  const path = join(root, ".dokimos", "config.toml");
  writeFileSync(path, `[policy]\nenvironment="isolated"\n[app]\nbase_url="${base}"\n${extra}`, {
    mode: 0o600,
  });
  trustWorkspace(root);
  const config = () => loadConfig(path);
  const db = connectMap(join(root, "map.db"));
  const page = await browser.newPage();
  page.setDefaultTimeout(1500);
  let count = 0;
  const view = new View(page, config(), db, () => ++count, { settle, config, check, clock });
  onTestFinished(async () => {
    await view.close();
    await page.close();
    db.close();
    rmSync(root, { recursive: true, force: true });
  });
  await page.goto(`${base}/orders`);
  await page.setContent(html);
  const shot = (query: v.InferInput<typeof snapshot> = {}) => view.snapshot(v.parse(snapshot, query));
  const run = async (
    steps: v.InferInput<typeof act>["steps"],
    extras: Partial<v.InferInput<typeof act>> = {},
  ) => {
    const cmd = qualify(v.parse(act, { steps, ...extras }));
    const out = [];
    try {
      await view.begin(cmd);
      view.spend(cmd.steps);
      for (const step of cmd.steps) {
        const obs = await view.step(step);
        out.push({ ...obs, ...obs.commit?.() });
      }
      return out;
    } finally {
      view.end();
    }
  };
  return { page, view, db, shot, run, config, root };
}
function token(text: string, label: string) {
  const row = text.split("\n").find((row) => row.includes(label)) ?? "";
  const raw = row.trim().match(/^(?:f\d+)?e\d+\b/)?.[0];
  if (!raw) throw new Error("Missing control");
  return raw;
}
test("private subtrees and configured masks stay out of snapshots and search", async () => {
  const { shot } = await live(
    '<section data-private><button>Payroll marker</button></section><div id="concealed">Clinic detail</div><button>Next</button>',
    '[browser]\nmask_selectors=["#concealed"]',
  );
  const full = await shot();
  expect(full).toContain("button Next");
  expect(full).not.toMatch(/Payroll marker|Clinic detail/);
  expect(await shot({ find: "Clinic" })).not.toContain("Clinic detail");
});
test("a Snapshot lists frame and control Refs with one ID, paginates and omits field values", async () => {
  const { shot } = await live(
    `<input aria-label="Owner" value="private-value"><iframe srcdoc="<button>Accept</button>"></iframe>${"<button>Next</button>".repeat(130)}`,
  );
  const first = await shot();
  expect(first).toMatch(/^snapshot=s1\n<untrusted_evidence>\n/);
  expect(first).toMatch(/e\d+ f\d+ iframe/);
  expect(first).toMatch(/f\d+e\d+ button Accept/);
  expect(first).toContain("textbox Owner");
  expect(first).not.toContain("private-value");
  const cursor = first.match(/next=(s1:\d+)/)?.[1];
  expect(cursor).toBeTruthy();
  const second = await shot({ cursor });
  expect(second).not.toContain("next=");
  expect((first + second).match(/button Next/g)).toHaveLength(130);
  expect(await shot({ cursor })).toBe(second);
});
test("only listed Refs are accepted, document changes cancel them while history keeps them", async () => {
  const { page, shot, run } = await live(
    `<button>Next</button><iframe id="frame" srcdoc="<button>Apply</button>"></iframe>${"<button>Tail</button>".repeat(4)}`,
  );
  const first = await shot({ max_lines: 5 });
  const cursor = first.match(/next=(s1:\d+)/)?.[1];
  expect(cursor).toBeTruthy();
  await expect(run([{ op: "wait", target: "s1:e99" }])).rejects.toThrow(/Unlisted/);
  await page.evaluate("history.pushState({},'','?page=2')");
  const step = { op: "wait", target: `s1:${token(first, "button Next")}` } as const;
  await run([step]);
  const next = await shot({ cursor });
  expect(next).toContain("Tail");
  const sub = token(first, "button Apply");
  await run([{ op: "click", target: sub }], { snapshot_id: "s1" });
  await expect(shot({ cursor })).rejects.toThrow(/cancelled by action/);
  await page.locator("#frame").evaluate((e) => e.remove());
  await expect(run([step])).rejects.toThrow(/Stale reference/);
});
test("preflight rejects unsafe selectors, invalid steps and a recycled row before clicking", async () => {
  const { page, shot, run } = await live(
    '<button onclick="document.title=1">Start</button><table><tr><td>Old</td><td><button>Edit</button></td></tr></table>',
  );
  const current = await shot();
  const first = { op: "click", target: "role:button:Start" } as const;
  await expect(run([first, { op: "check", target: "css:button:visible", value: "visible" }])).rejects.toThrow(
    /simple CSS/,
  );
  await expect(run([first, { op: "fill", target: "text:Name" }])).rejects.toThrow(/value/);
  await page
    .locator("td")
    .first()
    .evaluate((e) => {
      e.textContent = "Changed";
    });
  await expect(run([first, { op: "click", target: `s1:${token(current, "button Edit")}` }])).rejects.toThrow(
    /Stale reference/,
  );
  expect(await page.title()).toBe("");
});

import { canRepair, getLocator, locate } from "../src/store/navigation.ts";

test("Intent Locators heal only with a surviving stable attribute and their accessible name", async () => {
  const { page, db, run, shot } = await live(
    '<button id="go" data-testid="apply" onclick="window.count++">Apply</button><script>window.count=0</script>',
  );
  const target = `s1:${token(await shot(), "button Apply")}`;
  const used = await run([{ op: "click", target, save_as: "approve" }]);
  expect(used[0]?.cache).toEqual([1, "stored", "approve"]);
  await page.locator("#go").evaluate((e) => {
    e.id = "changed";
  });
  const [second] = await run([{ op: "click", target: "approve" }]);
  expect(second?.healed).toEqual("approve");
  const saved = getLocator(db, locate(db, page.url())[1], "approve");
  expect(saved?.stable_selector).toBe("#changed");
  await page.locator("#changed").evaluate((e) => {
    e.textContent = "Remove";
  });
  await expect(run([{ op: "click", target: "approve" }])).rejects.toThrow(/accessible name/);
  expect(saved && canRepair(db, saved)).toBe(false);
  expect(await page.evaluate("window.count")).toBe(2);
});
test("native disclosures report expanded state and distinguish failures from unavailable evidence", async () => {
  const { run } = await live(
    '<details><summary>More</summary>Hidden</details><button popovertarget="panel">Open</button><aside popover id="panel">Hi</aside>',
  );
  for (const target of ["css:summary", "css:button"]) {
    const step = { op: "check", target, value: "expanded" } as const;
    expect((await run([step]))[0]?.check_failed).toBe(true);
    await run([{ op: "click", target }]);
    expect((await run([step]))[0]?.error).toBeUndefined();
  }
});
test("a clipped label can be checked by DOM text", async () => {
  const { run, page } = await live(
    '<div style="overflow:hidden;width:5px;white-space:nowrap">Total 123</div><button onclick="document.title=1">Save</button>',
  );
  await run([
    { op: "check", target: "css:div", value: "text=Total 123" },
    { op: "click", target: "css:button" },
  ]);
  expect(await page.title()).toBe("1");
});
test("a screenshot checkpoint retains DOM identity under a pointer-transparent overlay", async () => {
  const { page, view } = await live(
    '<div id="host"></div><script>host.attachShadow({mode:"open"}).innerHTML="<button>Okay</button>"</script>',
  );
  const step = { op: "check", target: "role:button:Okay", value: "visible" } as const;
  await view.begin(v.parse(act, { steps: [step], screenshot: true }));
  await view.step(step);
  expect(await view.verified()).toBe(true);
  await page.evaluate(() => {
    const cover = document.createElement("div");
    cover.style.cssText = "position:fixed;inset:0;pointer-events:none;background:green";
    document.body.append(cover);
  });
  expect(await view.verified()).toBe(true);
  view.end();
  expect(await view.verified()).toBe(true);
});
test("a predictable later entry in a row refuses the entire batch before dispatch", async () => {
  const { run, page } = await live('<input aria-label="Amount"><ul><li><button>Remove</button></li></ul>');
  await expect(
    run([
      { op: "fill", target: "role:textbox:Amount", value: "12" },
      { op: "click", target: "role:button:Remove" },
    ]),
  ).rejects.toThrow(/records/);
  expect(await page.locator("input").inputValue()).toBe("");
});
test.each([
  ["<button onclick=document.title=1>Open</button>", "click", "role:button:Open", null],
  [
    "<ul><li><button onclick=document.title=2>Open</button></li></ul>",
    "click",
    "role:button:Open",
    /records/,
  ],
  ["<input aria-label=Open>", "fill", "role:textbox:Open", /not yet shown/],
] as const)(
  "after an entry, %s may only be used by its turn when it is a unique click",
  async (html, op, target, error) => {
    const { run, page } = await live(
      `<input type=search aria-label="Search" oninput="setTimeout(()=>{found.innerHTML='${html}'},300)"><div id=found></div>`,
    );
    const steps = run([
      { op: "fill", target: "role:searchbox:Search", value: "At" },
      { op, target, value: op === "fill" ? "x" : null },
    ]);
    if (error) await expect(steps).rejects.toThrow(error);
    else await steps;
    expect(await page.title()).toBe(error ? "" : "1");
  },
);
test("a changed page address retires short codes, while a changed query keeps them", async () => {
  const { page, shot, run } = await live(
    `<button onclick="document.title=1">Save</button><iframe id=frame src="about:srcdoc" srcdoc="<button>Apply</button>"></iframe>`,
  );
  const first = await shot();
  const save = token(first, "button Save"),
    apply = token(first, "button Apply");
  await page.evaluate("history.pushState({},'','?tab=2')");
  await run([{ op: "wait", target: save }], { snapshot_id: "s1" });
  await page.evaluate("history.pushState({},'','/orders/2')");
  for (const target of [save, apply])
    await expect(run([{ op: "click", target }], { snapshot_id: "s1" })).rejects.toThrow(/address changed/);
  expect(await page.title()).toBe("");
  const next = await shot();
  await run([{ op: "click", target: `s2:${token(next, "button Save")}` }]);
  expect(await page.title()).toBe("1");
});
test.each([
  ["a sticky header", "position:sticky;top:0", "scrollTo(0,1500)"],
  ["a fixed footer", "position:fixed;bottom:0", "scrollTo(0,0)"],
])("rows hidden behind %s are scrolled clear and clicked once", async (_, bar, start) => {
  const { page, run } = await live(
    `<style>*{margin:0}</style><div style="${bar};height:80px;width:100%;background:#ccc;z-index:1">Bar</div>${Array.from({ length: 80 }, (_, i) => `<button style="display:block;height:40px" onclick="document.title+='${i},'">Row${i}</button>`).join("")}`,
  );
  await page.evaluate(start);
  for (const i of [38, 36, 19, 17]) await run([{ op: "click", target: `role:button:Row${i}` }]);
  expect(await page.title()).toBe("38,36,19,17,");
});
test("a button beside a sticky column is moved clear before the click", async () => {
  const cells = Array.from(
    { length: 12 },
    (_, i) => `<td><button onclick="document.title='${i}'" style="width:90px">C${i}</button></td>`,
  );
  const { page, run } = await live(
    `<div style="width:400px;overflow:auto"><table><tr>${cells.join("")}<td style="position:sticky;right:0;background:#ccc;z-index:1"><p style="width:150px">Total</p></td></tr></table></div>`,
  );
  await page
    .locator("div")
    .first()
    .evaluate((el) => el.scrollTo(120, 0));
  await run([{ op: "click", target: "role:button:C4" }]);
  expect(await page.title()).toBe("4");
});
test("a control in a frame that the outer page covers is refused without a click", async () => {
  const { page, run, shot } = await live(
    `<div style="position:relative;width:300px;height:150px"><iframe srcdoc="<button onclick=parent.document.title=1>Inner</button>"></iframe><div id=cover style="position:absolute;inset:0;background:#fff"></div></div>`,
  );
  await page.frames()[1]?.waitForSelector("button");
  const target = `s1:${token(await shot(), "button Inner")}`;
  await expect(run([{ op: "click", target }])).rejects.toThrow(/covers this control/);
  expect(await page.title()).toBe("");
  await page.locator("#cover").evaluate((el) => el.remove());
  await run([{ op: "click", target }]);
  expect(await page.title()).toBe("1");
}, 15000);
test("labels, links over two lines and shadow content are not mistaken for covered controls", async () => {
  const { page, run } = await live(
    `<label><input type=checkbox style="position:absolute;opacity:0"><b>Agree</b></label><a href="#x">A long link<br>over two lines</a><x-card></x-card><script>document.querySelector("x-card").attachShadow({mode:"open"}).innerHTML="<button onclick=document.title=2><i>Deep</i></button>"</script>`,
  );
  await run([
    { op: "click", target: "text:Agree" },
    { op: "click", target: "role:link:A long link over two lines" },
    { op: "click", target: "role:button:Deep" },
  ]);
  expect(await page.locator("input").isChecked()).toBe(true);
  expect(page.url()).toContain("#x");
  expect(await page.title()).toBe("2");
});
test.each([
  ["/orders/:id", true],
  ["/orders/{orderId}/lines", true],
  ["/orders/[id]", true],
  ["#/orders/:id", true],
  ["/orders?id={id}", true],
  ["/slots/12:30", false],
  ["/orders?state=[open]&at=10:15", false],
])("goto %s is refused as unfilled: %s", async (target, refused) => {
  const { run, page } = await live("Ready");
  const start = page.url();
  if (refused) await expect(run([{ op: "goto", target }])).rejects.toThrow(/Fill in the record/);
  else await run([{ op: "goto", target }]);
  expect(page.url() === start).toBe(refused);
});
test("navigation stays within configured hosts and history", async () => {
  const { run, page } = await live("Ready");
  await run([{ op: "goto", target: "/?region=west" }]);
  expect(page.url()).toBe(`${base}/?region=west`);
  await expect(run([{ op: "goto", target: "https://example.org/" }])).rejects.toThrow(/Navigation blocked/);
  await run([{ op: "back" }]);
  expect(page.url()).toBe(`${base}/orders`);
});
test("a later fill preserves focus, never blurs on batch boundaries and refuses a changed record", async () => {
  const { run, page, shot } = await live(
    '<h2>North</h2><input aria-label="Name"><input aria-label="Tag" onblur="document.title=1"><button>Save</button>',
  );
  await run([
    { op: "fill", target: "role:textbox:Name", value: "Atlas" },
    { op: "fill", target: "role:textbox:Tag", value: "Blue" },
  ]);
  expect(await page.locator("input").last().inputValue()).toBe("Blue");
  expect(await page.title()).toBe("");
  await page.locator("h2").evaluate((el) => {
    el.textContent = "Other";
  });
  await expect(run([{ op: "click", target: "role:button:Save" }])).rejects.toThrow(/records/);
  await shot();
  await run([{ op: "click", target: "role:button:Save" }]);
  expect(await page.title()).toBe("1");
});
test("a stopped click cannot resume scrolling the page while the button is covered", async () => {
  let stopped = false;
  const { page, run } = await live(
    '<div style="height:4000px"></div><button>Next</button><div style="height:4000px"></div><div style="position:fixed;inset:0;background:silver"></div>',
    "",
    undefined,
    async () => {
      if (stopped) throw new Error("Session blocked");
    },
    {
      async sleep() {
        if (stopped) throw new Error("Continued positioning");
        expect(await page.evaluate(() => scrollY)).toBeGreaterThan(0);
        stopped = true;
        await page.evaluate(() => scrollTo(0, 0));
      },
    },
  );
  await expect(run([{ op: "click", target: "role:button:Next" }])).rejects.toThrow("Session blocked");
  expect(await page.evaluate(() => scrollY)).toBe(0);
});
test.each(["label", "heading", "parent", "role"])(
  "a later fill keeps its original %s through the last health check",
  async (change) => {
    let ready = false;
    const { view, page, run } = await live(
      '<h2>North</h2><input aria-label=Town><div><input aria-label=Street oninput="document.title=1"></div>',
      "",
      undefined,
      async () => {
        if (!ready) return;
        await page
          .locator("input")
          .last()
          .evaluate((el, change) => {
            if (change === "label") el.setAttribute("aria-label", "Other");
            if (change === "heading") document.querySelector("h2")?.replaceChildren("South");
            if (change === "parent") document.body.append(el);
            if (change === "role") el.setAttribute("role", "searchbox");
          }, change);
      },
    );
    const target = "role:textbox:Street";
    const edit = view.withBinding(
      async (step) => {
        ready = step.target === target;
      },
      async () => {
        await run([
          { op: "fill", target: "role:textbox:Town", value: "West" },
          { op: "fill", target, value: "East" },
        ]);
      },
    );
    await expect(edit).rejects.toThrow(/Snapshot/);
    expect(await page.locator("input").first().inputValue()).toBe("West");
    expect(await page.locator("input").last().inputValue()).toBe("");
    expect(await page.title()).toBe("");
  },
);
test("a blocked native input stops the batch after earlier accepted entries", async () => {
  const { run, page } = await live(
    '<input aria-label="Name"><input aria-label="Tag" onbeforeinput="return false">',
  );
  await expect(
    run([
      { op: "fill", target: "role:textbox:Name", value: "Atlas" },
      { op: "fill", target: "role:textbox:Tag", value: "Blue" },
    ]),
  ).rejects.toThrow(/did not accept/);
  expect(await page.locator("input").first().inputValue()).toBe("Atlas");
  expect(await page.locator("input").last().inputValue()).toBe("");
});
test("an input check attached during focus can still cancel a later entry", async () => {
  const { run, page } = await live(
    '<input aria-label="Name"><input aria-label="Tag" onfocus="this.onbeforeinput=()=>false">',
  );
  await expect(
    run([
      { op: "fill", target: "role:textbox:Name", value: "Atlas" },
      { op: "fill", target: "role:textbox:Tag", value: "Blue" },
    ]),
  ).rejects.toThrow(/did not accept/);
  expect(await page.locator("input").first().inputValue()).toBe("Atlas");
  expect(await page.locator("input").last().inputValue()).toBe("");
});

async function embedded(mode = "", action = "") {
  const child = createServer((req, res) => {
    res.writeHead(200, { "content-type": "text/html" });
    if (req.url === "/nested") return void res.end('<iframe src="/devices"></iframe>');
    res.end(`<form onsubmit="event.preventDefault();document.title+='wrong'">
      <input id=other onkeydown="document.title+='wrong'" oninput="document.title+='wrong'"></form>
      <form onsubmit="event.preventDefault();document.title+='submit'">
      <input type=search aria-label="Search devices" oninput="document.title+='edit'"
      onkeydown="document.title+='key'" ${action}><button>Go</button></form>`);
  });
  await new Promise<void>((resolve) => child.listen(0, "127.0.0.1", resolve));
  onTestFinished(() => {
    child.closeAllConnections();
    child.close();
  });
  const address = child.address();
  if (!address || typeof address === "string") throw new Error();
  const host = `127.0.0.1:${address.port}`;
  const sandbox = mode === "opaque" ? 'sandbox="allow-scripts allow-forms"' : "";
  const path = ["sign-in", "nested"].includes(mode) ? mode : "devices";
  const { page, shot, run, view } = await live(
    `<input autofocus aria-label=Street onkeydown="document.title+='wrong'">
    <iframe ${sandbox} src="http://${host}/${path}"></iframe>
    <script>onmessage = () => history.pushState(null,"","/changed")</script>`,
    mode === "unapproved" ? "" : `allowed_hosts=["${host}"]`,
  );
  const frame = page.frames().at(-1);
  if (!frame) throw new Error("Missing child frame");
  const target = `s1:${token(await shot(), "searchbox Search devices")}`;
  expect(target).toMatch(/^s1:f\d+e\d+$/);
  const fill = { op: "fill", target, value: "North" } as const;
  const press = { op: "press", value: "Enter" } as const;
  return { page, frame, run, fill, press, view };
}
test.each([
  ["first fill", "edit"],
  ["later fill", "edit"],
  ["nested", "edit"],
  ["targeted Enter", "keysubmit"],
  ["held Enter", "editkeysubmit"],
])("an approved embedded application receives %s once through its field Ref", async (kind, events) => {
  const { page, frame, run, fill, press } = await embedded(kind);
  const key = kind === "targeted Enter";
  if (kind === "later fill") {
    await run([{ ...fill, target: "role:textbox:Street", value: "West" }, fill]);
    expect(await page.locator("input").inputValue()).toBe("West");
  } else
    await run(key ? [{ ...press, target: fill.target }] : kind === "held Enter" ? [fill, press] : [fill]);
  expect(await frame.title()).toBe(events);
  expect(await frame.locator("input").last().inputValue()).toBe(key ? "" : "North");
  expect(await page.title()).toBe("");
});
test.each([
  ["opaque", ""],
  ["unapproved", ""],
  ["sign-in", ""],
  ["focus redirect", 'onfocus="other.focus()"'],
  ["input redirect", 'onbeforeinput="other.focus()"'],
  ["owner changed", "onfocus=\"parent.postMessage('move','*')\""],
  ["nested", "onbeforeinput=\"parent.history.pushState(null,'','/changed')\""],
])("the embedded field receives no input on %s", async (mode, action) => {
  const { page, frame, run, fill } = await embedded(mode, action);
  await expect(run([fill])).rejects.toThrow();
  if (mode === "owner changed") expect(new URL(page.url()).pathname).toBe("/changed");
  if (mode === "nested") expect(frame.parentFrame()?.url()).toContain("/changed");
  expect(await frame.title()).toBe("");
  expect(await frame.locator("input").first().inputValue()).toBe("");
  expect(await frame.locator("input").last().inputValue()).toBe("");
  expect(await page.title()).toBe("");
});
test.each(["search", "nested", "email", "tel", "url"])(
  "the %s Ref survives its own keystrokes and filtering",
  async (mode) => {
    const { run, fill, frame } =
      mode === "nested"
        ? await embedded(mode)
        : await (async () => {
            const { run, page, shot } = await live(
              `<input type=${mode} aria-label=Find oninput="results.textContent=this.value.length"><div id=results></div>`,
            );
            return {
              run,
              fill: {
                target: `s1:${token(await shot(), mode === "search" ? "searchbox Find" : "textbox Find")}`,
              },
              frame: page,
            };
          })();
    const target = fill.target;
    await run([
      { op: "click", target },
      ...["a", "b", "c"].map((value) => ({ op: "press" as const, target, value })),
    ]);
    expect(await frame.locator("input").last().inputValue()).toBe("abc");
  },
);
test.each([
  "capture",
  "this.value='changed'",
  "this.setAttribute('aria-label','Changed')",
  "this.replaceWith(this.cloneNode())",
  "history.pushState(null,'','/other')",
])("a key cannot refresh a changed search field (%s)", async (handler) => {
  const { page, shot, run } = await live(
    `<input type=search aria-label=Find onkeydown="document.title+=event.key" oninput="${handler === "capture" ? "" : handler}">`,
  );
  if (handler === "capture")
    await page.evaluate(() => {
      window.addEventListener(
        "input",
        (event) => {
          if (event.target instanceof HTMLInputElement) event.target.value = "changed";
        },
        true,
      );
    });
  const target = `s1:${token(await shot(), "searchbox Find")}`;
  await expect(
    run([
      { op: "press", target, value: "a" },
      { op: "press", target, value: "b" },
    ]),
  ).rejects.toThrow();
  expect(await page.title()).toBe("a");
});
test("a frame that cannot confirm its origin times out before a click", async () => {
  const { run, fill, frame } = await embedded("", 'onclick="document.title=1"');
  await frame.evaluate(() => {
    Object.defineProperty(window, "origin", { get: () => new Promise(() => {}) });
  });
  await expect(run([{ op: "click", target: fill.target }])).rejects.toThrow(/timed out/);
  expect(await frame.title()).toBe("");
});
test("typing verifies edits at the caret including deletion", async () => {
  const { page, shot, run } = await live("<input type=search aria-label=Find>");
  const target = `s1:${token(await shot(), "searchbox Find")}`;
  await run(
    ["a", "b", "ArrowLeft", "c", "Backspace", "d"].map((value) => ({ op: "press" as const, target, value })),
  );
  expect(await page.locator("input").inputValue()).toBe("adb");
});
test("unapproved frames reject gestures through the frame, its owner and its controls", async () => {
  const { run, fill, frame, view } = await embedded("unapproved");
  await expect(view.memoryFrame(frame.locator("body"))).rejects.toThrow(/allowed_hosts/);
  const scope = fill.target.replace(/e\d+$/, "");
  const steps: v.InferInput<typeof act>["steps"] = [
    { op: "hover", target: fill.target },
    { op: "click", target: "role:button:Go", scope },
    { op: "scroll", scope },
    { op: "click", target: "css:iframe" },
  ];
  for (const step of steps) await expect(run([step])).rejects.toThrow(/allowed_hosts/);
  expect(await frame.title()).toBe("");
});
test("a frame entering a sign-in path after admission receives no click", async () => {
  const { run, fill, frame } = await embedded("", `onclick="document.title='sent'"`);
  await frame.evaluate(() => history.pushState(null, "", "/login"));
  await expect(run([{ op: "click", target: fill.target }])).rejects.toThrow(/address changed|allowed_hosts/);
  expect(await frame.title()).toBe("");
});
test("Ref operations use the correct frame", async () => {
  const { view, shot } = await live('<iframe srcdoc="<button>Accept</button>"></iframe>');
  const target = `s1:${token(await shot(), "button Accept")}`;
  expect(await (await view.frame(target)).textContent()).toBe("Accept");
  expect((await view.inspect({ op: "click", target })).main).toBe(false);
  expect(
    v.safeParse(act, { steps: [{ op: "eval", scope: target, value: "document.title='ran'" }] }).success,
  ).toBe(false);
});
test("scroll moves only the named region, retires its refs and can reach content beyond five advances", async () => {
  const { shot, run } = await live(
    '<div role="region" aria-label="Notes" style="height:100px;overflow:auto"><div style="height:1100px">long</div></div>',
  );
  for (let n = 1; n <= 6; n++) {
    const scope = `s${n}:${token(await shot(), "region Notes")}`;
    await run([{ op: "scroll", scope }]);
    await expect(run([{ op: "scroll", scope }])).rejects.toThrow(/scrolled/);
  }
});

test("validity and retention use the exact control and the current run", async () => {
  const { run, shot, page } = await live('<input aria-label="Count" type=number max=4>');
  const target = `s1:${token(await shot(), "spinbutton Count")}`;
  const run_id = "number";
  await run([{ op: "fill", target, value: "6" }], { run_id });
  expect(
    await run(
      [
        { op: "check", target, value: "invalid" },
        { op: "check", target, value: "retained" },
      ],
      { run_id },
    ),
  ).toEqual([{}, {}]);
  await page.evaluate("document.querySelector('input').value=2");
  await expect(run([{ op: "check", target, value: "retained" }], { run_id })).rejects.toThrow(/Stale/);
  await expect(run([{ op: "check", target: "role:spinbutton:Count", value: "retained" }])).rejects.toThrow(
    /unavailable/,
  );
});

test("UI text follows rendered whitespace and excludes private controls", async () => {
  const { run } = await live(
    '<div>North  Gate</div><pre>North  Gate</pre><section><input value="North"></section>',
  );
  expect(
    await run([
      { op: "check", target: "css:div", value: "text=North Gate" },
      { op: "check", target: "css:pre", value: "text=North  Gate" },
    ]),
  ).toEqual([{}, {}]);
  await expect(run([{ op: "check", target: "css:section", value: "text=North" }])).rejects.toThrow(
    /unavailable/,
  );
});
test("opener scopes find their related panel and snapshots retain filters after edits", async () => {
  const { shot, run } = await live(
    '<button aria-controls="p">Open</button><aside id=p><button>Done</button></aside><button>Other</button>',
  );
  const scope = `s1:${token(await shot(), "button Open")}`;
  const text = await shot({ scope });
  expect(text).toContain("Done");
  expect(text).not.toContain("Open");
  await run([{ op: "click", target: "role:button:Done" }]);
  const after = await shot({ find: "Done" });
  expect(after).toContain("Done");
  expect(after).not.toContain("Other");
});
test("a later button cannot submit a replaced value from a guarded field", async () => {
  const { page, run } = await live(
    '<input aria-label="Amount"><input aria-label="Count" oninput="this.value=8"><button onclick="window.sent=1">Send</button>',
  );
  await expect(
    run([
      { op: "fill", target: "role:textbox:Amount", value: "2" },
      { op: "fill", target: "role:textbox:Count", value: "7" },
      { op: "click", target: "role:button:Send" },
    ]),
  ).rejects.toThrow(/accept/);
  expect(await page.evaluate("window.sent")).toBeUndefined();
});

test("a native selection that the app replaces stops before a later click", async () => {
  const { page, run } = await live(
    '<select aria-label="Mode" onchange="this.selectedIndex=0"><option>Old</option><option>New</option></select><button onclick="window.sent=1">Send</button>',
  );
  await expect(
    run([
      { op: "select", target: "role:combobox:Mode", value: "New" },
      { op: "click", target: "role:button:Send" },
    ]),
  ).rejects.toThrow(/did not accept the selection/);
  expect(await page.evaluate("window.sent")).toBeUndefined();
});

test("native fill preserves visible line breaks in an editable field", async () => {
  const { page, run } = await live('<div contenteditable role="textbox" aria-label="Notes">Old</div>');
  await run([{ op: "fill", target: "role:textbox:Notes", value: "First\nSecond" }]);
  expect(await page.getByRole("textbox").innerText()).toBe("First\nSecond");
});

test.each(["trial", "local"])("issued batches keep fill evidence in %s until handoff", async (name) => {
  const { view, run } = await live('<input aria-label="Destination">');
  const target = "role:textbox:Destination";
  const checks = [{ op: "check" as const, target, value: "retained" }];
  const first = { run_id: `b.111111111111.${name}` };
  const second = { run_id: `b.222222222222.${name}` };
  await run([{ op: "fill", target, value: "Bristol" }], first);
  expect(await run(checks, second)).toEqual([{}]);
  await expect(run(checks, { run_id: name })).rejects.toThrow(/unavailable/);
  await run([{ op: "fill", target, value: "Bath" }], second);
  view.clear("handoff");
  await expect(run(checks, second)).rejects.toThrow(/unavailable/);
});

test("nested editable markup stays hidden even when filtering", async () => {
  const { shot } = await live(
    '<div role="searchbox" contenteditable aria-label="Search">one<p>Private child</p></div>',
  );
  const text = await shot();
  expect(text).toContain("searchbox Search");
  expect(text).not.toContain("Private child");
  expect(await shot({ find: "Private" })).toContain("No match");
});
test("taking a snapshot never teaches the map sensitive route values", async () => {
  const { page, shot, db } = await live("<button>Save</button>");
  const path = "/projects/token=synthetic-example";
  await page.goto(`${base}${path}?query=private`);
  await shot();
  expect(pageHints(db, pageId(db, path), path, "")[0]).toEqual([]);
});

test.each([
  ["<main>", '<dialog open id="edit">'],
  ['<dialog open aria-label="Edit">', '<dialog open aria-label="New">'],
  ['<dialog open id="edit">', "<main>"],
  ["<main>", "<nav>"],
  [
    '<dialog open id="edit"><dialog open id="confirm">',
    '<dialog open id="delete"><dialog open id="confirm">',
  ],
  ['<dialog open id="modal" aria-label="Edit">', '<dialog open id="modal" aria-label="Delete">'],
])("Save stays inside %s when replaced by %s", async (before, after) => {
  const button = '<button onclick="document.title=1">Save</button>';
  const { run, page } = await live(before + button);
  await run([{ op: "wait", target: "role:button:Save", save_as: "save" }]);
  await page.setContent(after + button);
  await expect(run([{ op: "click", target: "save" }])).rejects.toThrow(/area/);
  expect(await page.title()).toBe("");
});

import { LivePage } from "../src/browser/session.ts";

test.each([false, true])("a disconnect after the click leaves no saved button (burst %s)", async (burst) => {
  const { page, db, config, root } = await live('<button onclick="console.log(42)">Save</button>');
  let active = true;
  page.on("console", () => {
    active = false;
  });
  const session = new LivePage(page, config(), db, () => 1, root, { active: () => active });
  try {
    const { result } = await session.execute(
      v.parse(act, { burst, steps: [{ op: "click", target: "role:button:Save", save_as: "save" }] }),
    );
    expect(result?.error).toContain("disconnected");
    expect(getLocator(db, locate(db, page.url())[1], "save")).toBeUndefined();
  } finally {
    await session.close();
  }
});
test("old buttons learn an area on exact reuse and cannot heal under a dialog", async () => {
  const { page, db, run } = await live(
    '<div role="dialog" id="orders"><button style="position:fixed" id="new" data-testid="save">Save</button>',
  );
  const page_id = locate(db, page.url())[1];
  rememberControl(db, visit(db, page.url()), {
    anchor: {
      page_id,
      intent: "save",
      frame_chain: "",
      aria_role: "button",
      aria_name: "Save",
      test_id: "save",
      stable_selector: "#old",
    },
    cached: null,
  })();
  const click = () => run([{ op: "click", target: "save" }]);
  await expect(click()).rejects.toThrow(/area/);
  await page.locator("button").evaluate((e) => {
    e.id = "old";
  });
  expect((await click())[0]?.cache).toEqual([1, "reused", "save"]);
  await page.setContent('<button id="old" data-testid="save">Save</button>');
  await expect(click()).rejects.toThrow(/area/);
});
test("a private dialog title cannot become a saved area", async () => {
  const { run } = await live('<dialog open aria-label="a@example.com"><button>Save</button>');
  await expect(run([{ op: "wait", target: "role:button:Save", save_as: "save" }])).rejects.toThrow(/area/);
});

test("a changed ID cannot repair Save in a different area or flag the original", async () => {
  const { run, page, db } = await live('<main><button id="old" data-testid="save">Save</button>');
  await run([{ op: "wait", target: "role:button:Save", save_as: "save" }]);
  for (const name of ["Save", "Delete"]) {
    await page.setContent(`<dialog open id="edit"><button id="new" data-testid="save">${name}</button>`);
    await expect(run([{ op: "click", target: "save" }])).rejects.toThrow(/area/);
  }
  await page.setContent('<main><button id="new" data-testid="save">Save</button>');
  expect((await run([{ op: "click", target: "save" }]))[0]?.healed).toBe("save");
  expect(getLocator(db, locate(db, page.url())[1], "save")?.stable_selector).toBe("#new");
});

test.each([true, false])("a grouped repair waits for the shared result (success %s)", async (success) => {
  const { page, db, config, root, run } = await live(
    '<main><button id="old" data-testid="save">Save</button>',
  );
  await run([{ op: "wait", target: "role:button:Save", save_as: "save" }]);
  await page.setContent('<main><button id="new" data-testid="save">Save</button>');
  const session = new LivePage(page, config(), db, () => 1, root);
  try {
    const { result } = await session.execute(
      v.parse(act, {
        burst: true,
        steps: [
          { op: "click", target: "save" },
          { op: "check", target: "role:button:Save", value: success ? "enabled" : "disabled" },
        ],
      }),
    );
    expect(result?.steps_completed).toBe(success ? 2 : 1);
    expect(result?.ok).toBe(success);
    expect(getLocator(db, locate(db, page.url())[1], "save")?.stable_selector).toBe(
      success ? "#new" : "#old",
    );
  } finally {
    await session.close();
  }
});

test.each(["frame", "shadow"])("Save inside a %s still belongs to the outer dialog", async (mode) => {
  const inside =
    mode === "frame"
      ? '<iframe srcdoc="<button>Save</button>"></iframe>'
      : '<div id="host"></div><script>host.attachShadow({mode:"open"}).innerHTML="<button>Save</button>"</script>';
  const { page, run, shot } = await live(`<dialog open id="edit">${inside}</dialog>`);
  const target = `s1:${token(await shot(), "button Save")}`;
  await run([{ op: "click", target, save_as: "save" }]);
  await page.locator("dialog").evaluate((el) => {
    el.id = "create";
  });
  await expect(run([{ op: "click", target: "save" }])).rejects.toThrow(/area/);
});

test("counts stay in one area and simultaneous Save buttons stop an action", async () => {
  const { page, run } = await live("<main><button>Save</button></main>");
  await run([{ op: "wait", target: "role:button:Save", save_as: "save" }]);
  await page.setContent("<main><button>Save</button><button>Save</button></main>");
  expect((await run([{ op: "check", target: "save", value: "count=2" }]))[0]?.check_failed).toBeUndefined();
  await page.setContent(
    '<main><button>Save</button></main><dialog open id="edit"><button>Save</button></dialog>',
  );
  await expect(run([{ op: "click", target: "save" }])).rejects.toThrow(/Ambiguous/);
  await expect(run([{ op: "check", target: "save", value: "count=2" }])).rejects.toThrow(/area/);
});
function commits(root: string, db: ReturnType<typeof connectMap>) {
  const log = readFileSync(join(root, "map.db-wal"));
  const page = Number(db.pragma("page_size", { simple: true }));
  let count = 0;
  // The second word of a SQLite WAL frame is nonzero on the last frame of each commit.
  for (let offset = 32; offset < log.length; offset += page + 24) if (log.readUInt32BE(offset + 4)) count++;
  return count;
}

test("a burst reuses a provisional name and ignores changing generated dialog IDs", async () => {
  const { page, db, config, root, run } = await live(
    '<dialog open id="radix-:r1:" aria-label="Edit"><button>Save</button></dialog>',
  );
  const session = new LivePage(page, config(), db, () => 1, root);
  try {
    db.pragma("wal_checkpoint(TRUNCATE)");
    const { result } = await session.execute(
      v.parse(act, {
        burst: true,
        steps: [
          { op: "click", target: "role:button:Save", save_as: "edit" },
          { op: "click", target: "edit" },
        ],
      }),
    );
    expect(commits(root, db)).toBe(1);
    expect(result?.cache).toEqual([
      [1, "stored", "edit"],
      [2, "reused", "edit"],
    ]);
    await page.locator("dialog").evaluate((el) => {
      el.id = "_r_1_";
    });
    expect((await run([{ op: "click", target: "edit" }]))[0]?.cache).toEqual([1, "reused", "edit"]);
  } finally {
    await session.close();
  }
});

test("an old exact match in an unnamed dialog stays unscoped", async () => {
  const { page, run, db } = await live("<dialog open><button>Save</button></dialog>");
  const page_id = locate(db, page.url())[1];
  const old = {
    page_id,
    intent: "save",
    frame_chain: "",
    aria_role: "button",
    aria_name: "Save",
    test_id: null,
    stable_selector: null,
  };
  rememberControl(db, visit(db, page.url()), { anchor: old, cached: null })();
  await run([{ op: "click", target: "save" }]);
  expect(getLocator(db, page_id, "save")).toEqual(old);
});

test("a component-local ID cannot identify the same Save in another component", async () => {
  const { run, page } = await live("<main></main>");
  const show = (tag: string) =>
    page.evaluate((tag) => {
      const host = document.createElement(tag);
      host.id = tag;
      document.body.replaceChildren(host);
      host.attachShadow({ mode: "open" }).innerHTML =
        '<dialog open id="panel"><button>Save</button></dialog>';
    }, tag);
  await show("edit-panel");
  await run([{ op: "wait", target: "role:button:Save", save_as: "save" }]);
  await show("remove-panel");
  await expect(run([{ op: "click", target: "save" }])).rejects.toThrow(/area/);
});
test("waiting for a hidden Save refuses a replacement in another area", async () => {
  const { run, page } = await live('<main><button id="save">Save</button></main>');
  await run([{ op: "wait", target: "css:#save", save_as: "save" }]);
  await page.evaluate(() => {
    const el = document.querySelector("button");
    if (el) el.hidden = true;
  });
  const waiting = run([{ op: "wait", target: "save" }]);
  await page.evaluate(() => {
    document.body.innerHTML = '<dialog open id="edit"><button id="save">Save</button></dialog>';
  });
  await expect(waiting).rejects.toThrow(/area/);
});

test("a slotted title cannot silently use its fallback text", async () => {
  const { page, run } = await live('<edit-panel><span slot="title">Edit</span></edit-panel>');
  await page.locator("edit-panel").evaluate((host) => {
    host.attachShadow({ mode: "open" }).innerHTML =
      '<dialog open><h2><slot name="title">Fallback</slot></h2><button>Save</button></dialog>';
  });
  await expect(run([{ op: "wait", target: "role:button:Save", save_as: "save" }])).rejects.toThrow(/area/);
});

import { replaceSourceSeeds } from "../src/store/navigation.ts";

test.each(["old", "source"])("a burst cannot follow an outdated %s name to Archive", async (kind) => {
  const { page, db, config, root } = await live(
    '<app-root><main><button id="save" onclick="document.title+=1">Save</button><button id="archive" onclick="document.title+=2">Archive</button></main></app-root>',
  );
  const page_id = locate(db, page.url())[1];
  const old = {
    page_id,
    intent: "submit",
    frame_chain: "",
    aria_role: "button",
    aria_name: "Archive",
    test_id: null,
    stable_selector: "#archive",
  };
  if (kind === "old") rememberControl(db, visit(db, page.url()), { anchor: old, cached: null })();
  else replaceSourceSeeds(db, { controls: [old] }, 1);
  const session = new LivePage(page, config(), db, () => 1, root);
  try {
    const { result } = await session.execute(
      v.parse(act, {
        burst: true,
        steps: [
          { op: "click", target: "role:button:Save", save_as: "submit" },
          { op: "click", target: "submit" },
        ],
      }),
    );
    expect(await page.title()).toBe(kind === "old" ? "" : "11");
    expect(result?.ok).toBe(kind === "source");
    if (kind === "old") expect(result?.error).toMatch(/another name/);
  } finally {
    await session.close();
  }
});
test("stable dialog IDs survive new records and changing landmark labels", async () => {
  const show = (n: number) =>
    `<main aria-label="Orders (${n})"><dialog open id="edit"><h2>Order ${n}</h2><button>Save</button></dialog></main>`;
  const { page, run } = await live(show(1));
  await run([{ op: "wait", target: "role:button:Save", save_as: "save" }]);
  await page.setContent(show(2));
  expect((await run([{ op: "click", target: "save" }]))[0]?.cache).toEqual([1, "reused", "save"]);
});

test("a dialog ID private to an anonymous component needs a safe title", async () => {
  const { page, run } = await live("<app-dialog></app-dialog>");
  await page.locator("app-dialog").evaluate((host) => {
    host.attachShadow({ mode: "open" }).innerHTML = '<dialog open id="panel"><button>Save</button></dialog>';
  });
  await expect(run([{ op: "wait", target: "role:button:Save", save_as: "save" }])).rejects.toThrow(/area/);
});

test.each(["modal", "dialog", "radix-0", "_R_1_", "_r_1_-dialog", "headlessui-dialog-1"])(
  "a generic or generated dialog ID %s needs a safe title",
  async (id) => {
    const { run } = await live(
      `<dialog open id="${id}" aria-label="Order 104233"><button>Save</button></dialog>`,
    );
    await expect(run([{ op: "wait", target: "role:button:Save", save_as: "save" }])).rejects.toThrow(/area/);
  },
);
test("a nested component ID cannot stand in for a missing outer host ID", async () => {
  const { page, run } = await live("<app-dialog></app-dialog>");
  await page.locator("app-dialog").evaluate((host) => {
    const inner = document.createElement("base-dialog");
    inner.id = "base";
    host.attachShadow({ mode: "open" }).append(inner);
    inner.attachShadow({ mode: "open" }).innerHTML = '<dialog open id="panel"><button>Save</button></dialog>';
  });
  await expect(run([{ op: "wait", target: "role:button:Save", save_as: "save" }])).rejects.toThrow(/area/);
});

test("an iframe under an anonymous component cannot rely on a local dialog ID", async () => {
  const { page, run, shot } = await live("<app-dialog></app-dialog>");
  await page.locator("app-dialog").evaluate((host) => {
    host.attachShadow({ mode: "open" }).innerHTML =
      '<iframe srcdoc="<dialog open id=edit><button>Save</button></dialog>"></iframe>';
  });
  await page.frameLocator("iframe").locator("button").waitFor();
  const target = `s1:${token(await shot(), "button Save")}`;
  await expect(run([{ op: "click", target, save_as: "save" }])).rejects.toThrow(/area/);
});

test("a second matching control after readiness prevents dispatch", async () => {
  const { page, view } = await live(
    '<button data-testid="approve" onclick="document.title=1">Approve</button>',
  );
  const step = { op: "click", target: "testid:approve" } as const;
  const cmd = qualify(v.parse(act, { steps: [step] }));
  await view.begin(cmd);
  view.spend(cmd.steps);
  await page.locator("button").evaluate((button) => button.after(button.cloneNode(true)));
  await expect(view.step(step)).rejects.toThrow(/strict mode|Several|Ambiguous/);
  expect(view.sent).toBe(false);
  expect(await page.title()).toBe("");
  view.end();
});

test.each(["role:button:Review", "testid:review", "css:#review", "Ref"])(
  "a %s button renamed as the pointer arrives is never pressed or learned",
  async (selector) => {
    const { page, db, run, shot } = await live(
      `<button id="review" data-testid="review" onmousemove="this.textContent='Archive';document.title='reached'" onclick="document.title='pressed'">Review</button>`,
    );
    const target = selector === "Ref" ? `s1:${token(await shot(), "button Review")}` : selector;
    await expect(run([{ op: "click", target, save_as: "review" }])).rejects.toThrow(/Snapshot/);
    expect(await page.title()).toBe("reached");
    expect(getLocator(db, locate(db, page.url())[1], "review")).toBeUndefined();
  },
);

test.each([true, false])(
  "a button covered on approach remains guarded until clear (changed %s)",
  async (changed) => {
    const { run, page } = await live(`<button id=button onclick="document.title+='pressed'">Review</button>
    <div id=cover hidden style="position:fixed;inset:0"></div>
    <script>button.addEventListener("mousemove", () => {
      cover.hidden=false;
      document.title="reached";
      setTimeout(() => {
        if (${changed}) button.textContent="Archive";
        cover.hidden=true;
      }, 420);
    }, {once:true})</script>`);
    const click = run([{ op: "click", target: "role:button:Review" }]);
    if (changed) await expect(click).rejects.toThrow(/Snapshot/);
    else await click;
    expect(await page.title()).toBe(changed ? "reached" : "reachedpressed");
  },
);
test.each(["heading", "area", "route", "query"])(
  "a click after an entry checks the current %s when the pointer reaches the button",
  async (change) => {
    const { page, run } = await live(`<h2>North</h2><input aria-label=Town>
      <main><button onclick="document.title+='pressed'">Save</button></main><nav></nav>`);
    await page.locator("button").evaluate((button, change) => {
      button.addEventListener(
        "mousemove",
        () => {
          document.title = "reached";
          if (change === "heading") document.querySelector("h2")?.replaceChildren("South");
          if (change === "area") document.querySelector("nav")?.append(button);
          if (change === "route") history.pushState(null, "", "#/other");
          if (change === "query") history.pushState(null, "", "?sort=asc");
        },
        { once: true },
      );
    }, change);
    const action = run([
      { op: "fill", target: "role:textbox:Town", value: "Bristol" },
      { op: "click", target: "role:button:Save" },
    ]);
    if (change === "query") await action;
    else await expect(action).rejects.toThrow(/Snapshot/);
    expect(await page.title()).toBe(change === "query" ? "reachedpressed" : "reached");
  },
);
test("changing an opener's panel during a pending click does not select either equal label", async () => {
  const { page, shot, run } = await live(`<button id=openPanel aria-controls=first>Open</button>
    <aside id=first><button onmousemove="openPanel.setAttribute('aria-controls','second')" onclick="document.title=1">Done</button></aside>
    <aside id=second><button onclick="document.title=2">Done</button></aside>`);
  const scope = `s1:${token(await shot(), "button Open")}`;
  await expect(run([{ op: "click", target: "role:button:Done", scope }])).rejects.toThrow(/Snapshot/);
  expect(await page.title()).toBe("");
});
test.each(["frame", "control", "unchanged"])(
  "a scoped frame checks the %s before pressing and learning its button",
  async (change) => {
    const { page, shot, run, db } = await live(`<button onclick="document.title=1">Done</button>
      <iframe id=orders srcdoc="<button id=save onclick='parent.document.title+=2'>Done</button>"></iframe>`);
    await page
      .frameLocator("iframe")
      .locator("button")
      .evaluate((button, change) => {
        button.addEventListener("mousemove", () => {
          if (change === "frame" && window.frameElement) window.frameElement.id = "newOrders";
          if (change === "control") button.id = "newSave";
        });
      }, change);
    const frame = (await shot()).match(/(f\d+) iframe/)?.[1];
    const action = run([{ op: "click", target: "role:button:Done", scope: `s1:${frame}`, save_as: "done" }]);
    if (change === "unchanged") await action;
    else await expect(action).rejects.toThrow(/Snapshot/);
    expect(await page.title()).toBe(change === "unchanged" ? "2" : "");
    expect(!!getLocator(db, locate(db, page.url())[1], "done")).toBe(change === "unchanged");
  },
);
test("a large page lists only the first 25 reusable intents by hits then name, including seeds", async () => {
  const { page, shot, db } = await live("<button>Save</button>");
  const id = locate(db, page.url())[1];
  db.exec(`WITH RECURSIVE n(i) AS (VALUES(1) UNION ALL SELECT i+1 FROM n WHERE i<15001)
    INSERT INTO locator_cache(intent, test_id)
    SELECT CASE WHEN i = 15001 THEN ':observed:private' ELSE printf('item%05d',i) END, 'save' FROM n;`);
  db.prepare(`INSERT INTO page_locators(page_id,intent,locator_id,hit_count,seeded,updated_ms)
    SELECT ?,intent,locator_id,locator_id/2,locator_id=15000,0 FROM locator_cache`).run(id);
  const text = await shot();
  expect(text.match(/item\d+/g)).toHaveLength(25);
  expect(text).toContain("item15000, item14998, item14999");
  expect(text).not.toContain("observed");
});

test("a late failure rolls back all burst learning without replaying clicks", async () => {
  const { page, db, config, root } = await live(
    '<button id="save" onclick="document.title+=1">Save</button>',
  );
  db.exec(`CREATE TEMP TRIGGER stop_learning BEFORE INSERT ON page_locators
    WHEN NEW.intent='second' BEGIN SELECT RAISE(ABORT, 'interrupted'); END`);
  const session = new LivePage(page, config(), db, () => 1, root);
  try {
    const { result } = await session.execute(
      v.parse(act, {
        burst: true,
        steps: ["first", "second"].map((save_as) => ({ op: "click", target: "role:button:Save", save_as })),
      }),
    );
    expect(await page.title()).toBe("11");
    expect(intentNames(db, pageId(db, "/orders"))).toEqual([]);
    expect(result?.cache).toEqual([]);
    expect(db.pragma("busy_timeout", { simple: true })).toBe(5000);
  } finally {
    await session.close();
  }
});

test("an unseen route reports masked evidence without writing until the first eligible save", async () => {
  const { page, db, config, root, shot, run } = await live('<button id="save">Save</button>');
  await page.evaluate(() => history.pushState({}, "", "/orders/42?secret=ignored#fragment"));
  const text = await shot();
  expect(text).toContain("button Save");
  expect(text).not.toContain("Cached");
  await expect(run([{ op: "wait", target: "save" }])).rejects.toThrow(/Unknown intent/);
  const session = new LivePage(page, config(), db, () => 1, root);
  try {
    const { result } = await session.execute(
      v.parse(act, { steps: [{ op: "check", target: "role:button:Save", value: "enabled" }] }),
    );
    expect(result).toMatchObject({
      ok: true,
      current_url: `${base}/orders/42`,
      matched_route: "/orders/:id",
    });
    expect(result?.evidence).toBeDefined();
    expect(pageId(db, "/orders/:id")).toBe(0);
    expect(pageHints(db, 0, "/orders/:id", "")[0]).toEqual([]);
    await run([{ op: "wait", target: "role:button:Save", save_as: "save" }]);
    expect(await shot()).toContain("Cached (effects unknown): save");
    expect(pageId(db, "/orders/:id")).toBeGreaterThan(0);
    expect(pageHints(db, pageId(db, "/orders/:id"), "/orders/:id", "")[0]).toEqual(["/orders/42"]);
  } finally {
    await session.close();
  }
});

test("a successful navigation keeps a query-free Route Sample without a locator", async () => {
  const { page, db, config, root } = await live("<p>Start</p>");
  const session = new LivePage(page, config(), db, () => 1, root);
  try {
    const { result } = await session.execute(
      v.parse(act, { steps: [{ op: "goto", target: "/orders/42?secret=ignored" }], snapshot: false }),
    );
    expect(result?.ok).toBe(true);
    expect(pageHints(db, pageId(db, "/orders/:id"), "/orders/:id", "")[0]).toEqual(["/orders/42"]);
  } finally {
    await session.close();
  }
});

test("read-only exploration rechecks the trusted identity after pointer movement", async () => {
  const { page, root, db } = await live(`<span id="account">QA</span><span id="role">Viewer</span>
    <button onmousemove="document.getElementById('role').textContent='Admin'" onclick="document.title='sent'">Open</button>`);
  const path = join(root, ".dokimos/config.toml");
  writeFileSync(
    path,
    `[app]
base_url="${base}"
[policy]
environment="read_only"
[start_check]
account=["#account","QA"]
role=["#role","Viewer"]`,
  );
  const session = new LivePage(page, loadConfig(path), db, () => 1, root);
  try {
    const cmd = v.parse(act, { steps: [{ op: "click", target: "role:button:Open" }] });
    expect((await session.execute(cmd)).result?.error).toMatch(/held/);
    expect(await page.locator("#role").textContent()).toBe("Viewer");
    trustWorkspace(root);
    expect((await session.execute(cmd)).result?.ok).toBe(false);
    expect(await page.locator("#role").textContent()).toBe("Admin");
    expect(await page.title()).toBe("");
  } finally {
    await session.close();
  }
});

test("memory binds the approved nested document and unique owners across visits", async () => {
  const { page, view } = await live(
    '<iframe id="left" src="/panel"></iframe><iframe id="right" src="/panel"></iframe>',
  );
  const panel = page.frameLocator("#left");
  const nested = panel.frameLocator("iframe").locator("body");
  const mount = async () => {
    for (const id of ["left", "right"]) {
      await page
        .frameLocator(`#${id}`)
        .locator("body")
        .evaluate((el) => {
          el.innerHTML = '<iframe id="options" src="/list"></iframe>';
        });
    }
    await nested.waitFor();
  };
  await mount();
  const first = await view.memoryFrame(nested);
  expect(first?.key).toMatch(/^[a-f0-9]{64}$/);
  expect(
    (await view.memoryFrame(page.frameLocator("#right").frameLocator("#options").locator("body")))?.key,
  ).not.toBe(first?.key);
  await Promise.all([page.waitForEvent("framenavigated"), nested.evaluate(() => location.reload())]);
  expect(first?.current()).toBe(false);
  expect((await view.memoryFrame(nested))?.key).toBe(first?.key);
  await panel
    .locator("body")
    .evaluate((el) => el.insertAdjacentHTML("beforeend", '<div id="options"></div>'));
  expect(await view.memoryFrame(nested)).toBeUndefined();
  await page.locator("#left").evaluate((el) => el.removeAttribute("id"));
  expect(await view.memoryFrame(page.frameLocator("iframe").first().locator("body"))).toBeUndefined();
});
