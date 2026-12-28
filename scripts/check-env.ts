import { execFileSync } from "node:child_process";
import { accessSync, constants, realpathSync } from "node:fs";
import { delimiter, join, resolve } from "node:path";
import { verifyRuntime } from "../src/store/runtime.ts";
import { read, readVersion } from "./release.ts";

function available(path: string) {
  try {
    accessSync(path, constants.X_OK);
    return true;
  } catch {
    return false;
  }
}
function check() {
  const root = resolve(import.meta.dirname, "..");
  if (root !== process.cwd()) throw Error("Run scripts/check-env from this checkout.");
  if (Number(process.versions.node.split(".")[0]) < 24) throw Error("Use Node.js 24 or newer.");
  for (const cmd of ["git", "npm"]) execFileSync(cmd, ["--version"], { timeout: 5000, stdio: "pipe" });
  const browsers = ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser"];
  const paths = (process.env.PATH ?? "").split(delimiter);
  if (!browsers.some((cmd) => paths.some((dir) => available(join(dir, cmd)))))
    throw Error("Install Chrome or Chromium.");
  readVersion(read);
  const modules = `${resolve("node_modules")}/`;
  const lock = JSON.parse(read("package-lock.json"));
  for (const [path, item] of Object.entries(
    lock.packages as Record<string, { optional?: boolean; version: string }>,
  )) {
    if (!path || item.optional) continue;
    if (
      !realpathSync(path).startsWith(modules) ||
      JSON.parse(read(join(path, "package.json"))).version !== item.version
    )
      throw Error("Check locked dependencies.");
  }
  for (const tool of ["biome", "vitest", "tsc", "knip", "depcruise", "jscpd"]) {
    const path = join(modules, ".bin", tool);
    if (!available(path) || !realpathSync(path).startsWith(modules))
      throw Error(`Check the installed ${tool} command.`);
  }
  verifyRuntime(root);
  execFileSync(process.execPath, ["src/surface/cli.ts", "--help"], { timeout: 10000, stdio: "pipe" });
  console.log(`${root} is ready.`);
}
try {
  check();
} catch (error) {
  console.error(error instanceof Error ? error.message : "Environment check failed.");
  console.error("Check the Node version and run npm ci --ignore-scripts in this checkout.");
  process.exitCode = 1;
}
