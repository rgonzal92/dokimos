import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { type Browser, chromium } from "playwright-core";
import * as v from "valibot";
import { afterAll, beforeAll, expect, onTestFinished, test } from "vitest";
import { View } from "../src/browser/ui/index.ts";
import { loadConfig } from "../src/core/config.ts";
import { act, qualify, snapshot } from "../src/core/models.ts";
import { connectMap } from "../src/store/db.ts";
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
  if (!address || typeof address === "string") throw new Error("Server address unavailable");
  base = `http://127.0.0.1:${address.port}`;
  browser = await chromium.launch({ headless: true, executablePath: browserPath });
}, 30000);

afterAll(async () => {
  server.close();
  await browser?.close();
});

async function live(html: string) {
  const root = mkdtempSync(join(tmpdir(), "ui-validation-"));
  mkdirSync(join(root, ".dokimos"), { mode: 0o700 });
  const configPath = join(root, ".dokimos", "config.toml");
  writeFileSync(configPath, `[app]\nbase_url="${base}"\n`, { mode: 0o600 });
  const config = () => loadConfig(configPath);
  const db = connectMap(join(root, "map.db"));
  const page = await browser.newPage();
  page.setDefaultTimeout(2500);
  let count = 0;
  const view = new View(page, config(), db, () => ++count, {
    settle: async () => {},
    config,
    check: async () => {},
  });
  onTestFinished(async () => {
    await view.close();
    await page.close();
    db.close();
    rmSync(root, { recursive: true, force: true });
  });
  await page.goto(`${base}/orders`);
  await page.setContent(html);
  const shot = () => view.snapshot(v.parse(snapshot, {}));
  const run = async (steps: v.InferInput<typeof act>["steps"]) => {
    const cmd = qualify(v.parse(act, { steps }));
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
  return { page, shot, run };
}

function token(text: string, label: string) {
  const row = text.split("\n").find((line) => line.includes(label)) ?? "";
  const ref = row.trim().match(/^(?:f\d+)?e\d+\b/)?.[0];
  if (!ref) throw new Error(`Missing control for ${label}`);
  return ref;
}

test.each([
  [
    "delayed aria-invalid on prefilled number input",
    `<input aria-label="Quantity" type="number" value="8231">
     <script>setTimeout(() => document.querySelector("input").setAttribute("aria-invalid", "true"), 220)</script>`,
    "spinbutton Quantity",
    "8231",
  ],
  [
    "delayed aria-errormessage slot without exposing field value",
    `<input aria-label="Reference" aria-errormessage="ref-err" value="VAL-994411">
     <p id="ref-err" role="alert" hidden></p>
     <script>setTimeout(() => { const p = document.getElementById("ref-err"); p.textContent = "Invalid reference"; p.hidden = false; }, 220)</script>`,
    "textbox Reference",
    "VAL-994411",
  ],
])(
  "UI Check detects %s without exposing the field value",
  async (_kind, html, label, secretValue) => {
    const { shot, run } = await live(html);
    const viewText = await shot();
    expect(viewText).not.toContain(secretValue);
    const target = `s1:${token(viewText, label)}`;

    const passResult = await run([{ op: "check", target, value: "invalid" }]);
    expect(passResult).toEqual([{}]);
    expect(JSON.stringify(passResult)).not.toContain(secretValue);

    const failResult = await run([{ op: "check", target, value: "valid" }]);
    expect(failResult).toEqual([{ error: "UI check failed (valid).", check_failed: true }]);
    expect(JSON.stringify(failResult)).not.toContain(secretValue);
    expect(JSON.stringify(failResult)).not.toContain("Invalid reference");

    await expect(run([{ op: "check", target, value: "retained" }])).rejects.toThrow(/Fill this control/);
  },
  20000,
);

test("UI Check detects delayed recovery back to valid and allows harmless Shipping Address and Card Title fields", async () => {
  const { shot, run } = await live(
    `<input aria-label="Count" type="number" aria-invalid="true" value="5">
     <input aria-label="Shipping Address" type="text" required value="123 Main St">
     <input aria-label="Card Title" type="text" required value="Sprint Goal">
     <script>setTimeout(() => document.querySelector("input").setAttribute("aria-invalid", "false"), 200)</script>`,
  );
  const view = await shot();
  expect(
    await run([{ op: "check", target: `s1:${token(view, "spinbutton Count")}`, value: "valid" }]),
  ).toEqual([{}]);
  expect(
    await run([{ op: "check", target: `s1:${token(view, "textbox Shipping Address")}`, value: "valid" }]),
  ).toEqual([{}]);
  expect(
    await run([{ op: "check", target: `s1:${token(view, "textbox Card Title")}`, value: "valid" }]),
  ).toEqual([{}]);
}, 20000);

test.each([
  [
    "password input",
    `<input type="password" aria-label="Passphrase" value="hunter2-secret">`,
    "textbox Passphrase",
    "hunter2-secret",
  ],
  [
    "data-private wrapper",
    `<div data-private><input aria-label="Account" value="ACCT-8812"></div>`,
    "textbox Account",
    "ACCT-8812",
  ],
  [
    "data-pii input",
    `<input data-pii aria-label="API token" value="tok-554433">`,
    "textbox API token",
    "tok-554433",
  ],
])(
  "UI Check refuses validity probes on %s without leaking values",
  async (_kind, html, label, secret) => {
    const { shot, run } = await live(html);
    const viewText = await shot();
    expect(viewText).not.toContain(secret);
    expect(viewText).not.toContain(label);
    const target = `role:textbox:${label.slice(8)}`;
    let caught = "";
    try {
      await run([{ op: "check", target, value: "invalid" }]);
    } catch (error) {
      caught = error instanceof Error ? error.message : String(error);
    }
    expect(caught).toMatch(/UI check unavailable|Control not yet shown/);
    expect(caught).not.toContain(secret);
  },
  20000,
);
