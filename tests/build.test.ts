import { execFileSync } from "node:child_process";
import {
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { expect, test } from "vitest";
import { buildHash, shippedFiles } from "../src/core/build.ts";
import { VERSION } from "../src/version.ts";

test("the shipped launcher advertises the same build in a Node-only path with no installation", ({
  onTestFinished,
}) => {
  const temp = mkdtempSync(join(tmpdir(), "node-only-"));
  onTestFinished(() => rmSync(temp, { recursive: true, force: true }));
  const work = join(temp, "a project"),
    data = join(temp, "plugin data");
  mkdirSync(work);
  symlinkSync(process.execPath, join(temp, "node"));
  writeFileSync(join(temp, "npm"), '#!/bin/sh\n[ "$#" = 1 ] && [ "$1" = --version ]\n', { mode: 0o700 });
  const git = execFileSync("/bin/sh", ["-c", "command -v git"], { encoding: "utf8" }).trim();
  symlinkSync(git, join(temp, "git"));
  const run = (args: string[], input = "") =>
    execFileSync(resolve("scripts/dokimos"), [data, work, ...args], {
      input,
      cwd: work,
      encoding: "utf8",
      env: { HOME: temp, PATH: temp },
    });
  expect(run(["--check"])).toMatch(/^APPROVAL_REQUIRED [0-9a-f]{64}/);
  expect(existsSync(data)).toBe(false);
  const rpc = JSON.stringify({
    jsonrpc: "2.0",
    id: 1,
    method: "tools/call",
    params: { name: "browser_snapshot", arguments: { info_only: true } },
  });
  const response = JSON.parse(run(["mcp"], `${rpc}\n`));
  expect(response.result.content[0].text).toContain(`build=${buildHash()}`);
  expect(response.result.content[0].text).toContain("runtime=not_installed");
  expect(shippedFiles(process.cwd())).toContain("config.example.toml");
  expect(shippedFiles(process.cwd()).some((x) => /\.py$|uv\.lock|pyproject/.test(x))).toBe(false);
  for (const path of ["package.json", ".claude-plugin/plugin.json"])
    expect(JSON.parse(readFileSync(path, "utf8")).version).toBe(VERSION);
});
