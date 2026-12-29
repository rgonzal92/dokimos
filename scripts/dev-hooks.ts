import { spawnSync } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import { basename, resolve } from "node:path";
import { budget, edits, type HookEvent } from "./budget.ts";
import { review } from "./review.ts";

const root = resolve(import.meta.dirname, "..");

function run(command: string, args: string[], input?: string) {
  const result = spawnSync(command, args, {
    cwd: root,
    encoding: "utf8",
    input,
    timeout: 120000,
    stdio: "pipe",
  });
  if (result.status !== 0) {
    console.error(`${command} failed. Fix this before finishing.`);
    console.error((result.stdout + result.stderr).trim().split("\n").slice(-25).join("\n"));
    process.exitCode = 2;
  }
  return result.stdout;
}
function lint(event: HookEvent) {
  const paths = new Set<string>();
  const files: Record<string, string> = {},
    production: Record<string, string> = {};
  for (const { name } of edits(root, event)) {
    const path = resolve(root, name);
    if (name.startsWith("../") || !/[.](?:[cm]?ts|[cm]?js)$/.test(name) || !existsSync(path)) continue;
    paths.add(path);
    if (!name.endsWith(".ts")) continue;
    const text = readFileSync(path, "utf8");
    files[name] = text;
    if (name.startsWith("src/")) production[name] = text;
  }
  if (!paths.size) return;
  run("node_modules/.bin/biome", ["check", "--error-on-warnings", ...paths]);
  if (Object.keys(files).length)
    run(process.execPath, ["scripts/check-budgets.ts", "--inspect-files"], JSON.stringify(files));
  if (Object.keys(production).length)
    run(process.execPath, ["scripts/check-source.ts", "--inspect-files"], JSON.stringify(production));
}
function stop(event: HookEvent) {
  if (event.stop_hook_active || !run("git", ["status", "--porcelain"])?.trim()) return;
  run("scripts/check", []);
}
try {
  const event: HookEvent = JSON.parse(readFileSync(0, "utf8"));
  switch (basename(process.argv[1] ?? "")) {
    case "budget-guard":
      budget(root, event);
      break;
    case "check-before-review":
      await review(root, event);
      break;
    case "check-before-stop":
      stop(event);
      break;
    case "lint-edited":
      lint(event);
      break;
    default:
      throw Error("Unknown project hook");
  }
} catch (error) {
  console.error(error instanceof Error && !(error instanceof SyntaxError) ? error.message : "Hook failed.");
  process.exitCode = 2;
}
