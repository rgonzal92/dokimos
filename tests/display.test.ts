import { spawnSync } from "node:child_process";
import { mkdtempSync, rmSync, symlinkSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { expect, onTestFinished, test } from "vitest";
import { findBrowser } from "../scripts/find-browser.ts";

function run(command: string, args: string[], display?: string) {
  const { PATH, HOME } = process.env;
  const env = { PATH, HOME, ...(display && { DISPLAY: display }) };
  const { status, stdout, stderr } = spawnSync(command, args, { encoding: "utf8", timeout: 25000, env });
  return { status, output: stdout + stderr };
}
const vitest = ["node_modules/vitest/vitest.mjs", "run", "--reporter=verbose"];
const message = /Browser tests need a display.*xvfb-run/;

test.each([undefined, ":98765"])(
  "browser tests stop before starting when the display is %s",
  (display) => {
    const files = ["tests/browser-stability-hosts.test.ts", "tests/core-png.test.ts"];
    const { status, output } = run(process.execPath, [...vitest, ...files], display);
    expect(status).toBe(1);
    expect(output).toMatch(message);
    expect(output).not.toMatch(/[✓×]/);
  },
  30000,
);

test("other tests run without a display", () => {
  const { status, output } = run(process.execPath, [...vitest, "tests/core-png.test.ts"]);
  expect(status, output).toBe(0);
  expect(output).toContain("✓");
}, 30000);

test("the environment check reports a missing display without blocking other work", () => {
  const { status, output } = run("scripts/check-env", []);
  expect(status, output).toBe(0);
  expect(output).toMatch(message);
  expect(output).toContain("is ready");
}, 30000);

test("a browser found only on PATH is accepted, and a missing one is named", () => {
  const folder = mkdtempSync(join(tmpdir(), "browser-path-"));
  onTestFinished(() => rmSync(folder, { recursive: true }));
  expect(() => findBrowser([], folder)).toThrow("Install Chrome or Chromium");
  symlinkSync(process.execPath, join(folder, "chromium-browser"));
  expect(findBrowser([], `/missing:${folder}`)).toBe(join(folder, "chromium-browser"));
});
