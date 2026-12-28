import { spawnSync } from "node:child_process";
import { closeSync, constants, existsSync, fstatSync, lstatSync, readFileSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { loadConfig } from "../core/config.ts";
import { openRegular, readRegular, safeFile } from "../core/files.ts";
import { privateFolder } from "../core/private.ts";
import { installed } from "../core/remote.ts";
import { authStatus } from "../jira/client.ts";
import { migrate } from "../store/migrate.ts";
import { buildInfo } from "./_protocol.ts";

function git(...args: string[]) {
  return spawnSync("git", ["-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", ...args], {
    encoding: "utf8",
    env: { PATH: process.env.PATH, HOME: process.env.HOME, XDG_CONFIG_HOME: process.env.XDG_CONFIG_HOME },
    timeout: 3000,
    stdio: ["ignore", "pipe", "ignore"],
  });
}
function exclude() {
  if (git("rev-parse", "--is-inside-work-tree").stdout?.trim() !== "true")
    throw new Error("Open a Git repository or run git init yourself before setup.");
  const tracked = git("ls-files", "--", ".dokimos");
  if (tracked.status !== 0 || tracked.stdout.trim())
    throw new Error("Check tracked workspace files before setup.");
  const ignored = () => git("check-ignore", "-q", "--", ".dokimos/").status === 0;
  if (!ignored()) {
    const root = git("rev-parse", "--show-toplevel").stdout.trim();
    const file = git("rev-parse", "--git-path", "info/exclude").stdout.trim();
    if (root !== process.cwd() || !file) throw new Error("Check Git ignores and tracked files before setup.");
    const fd = openRegular(resolve(file), constants.O_APPEND | constants.O_WRONLY | constants.O_CREAT);
    try {
      if (!safeFile(fstatSync(fd), { private: false, limit: 1048576 }))
        throw new Error("Check Git exclude file protection.");
      writeFileSync(fd, "\n/.dokimos/\n");
    } finally {
      closeSync(fd);
    }
    if (!ignored()) throw new Error("Check Git ignores before setup.");
  }
  return "Git ignores .dokimos.";
}
export function initializeWorkspace() {
  const dir = resolve(".dokimos");
  if (lstatSync(dir, { throwIfNoEntry: false })) privateFolder(dir);
  const message = exclude();
  privateFolder(dir, true);
  const path = join(dir, "config.toml");
  if (existsSync(path)) readRegular(path, { limit: 1048576, private: false });
  else {
    const template = readFileSync(resolve(import.meta.dirname, "../../config.example.toml"));
    const fd = openRegular(path, constants.O_WRONLY | constants.O_EXCL | constants.O_CREAT);
    try {
      writeFileSync(fd, template);
    } finally {
      closeSync(fd);
    }
  }
  for (const name of ["plans", "runs"]) privateFolder(join(dir, name), true);
  const runs = migrate(process.cwd());
  const sealedRuns = runs.slice(0, 20);
  const moreSealedRuns = runs.length > sealedRuns.length;
  const warnings = sealedRuns.map(
    (run) =>
      `Imported run ${run} is sealed. Review report ${run} and manually run report ${run} --finish before browser work. Never replay an action.`,
  );
  if (moreSealedRuns) warnings.push("More sealed runs remain. Rerun setup after reviewing this group.");
  return {
    moreSealedRuns,
    message: [`${message} Review .dokimos/config.toml before connecting to the app.`, ...warnings].join("\n"),
    sealedRuns,
  };
}
export function init() {
  return initializeWorkspace().message;
}
export function doctor(live: boolean) {
  const cfg = loadConfig(undefined, { safe: true, diagnose: true });
  const lines = [buildInfo(), `Node.js ${process.versions.node}`, authStatus(live, cfg.jira)];
  if (cfg.gitlab.components.length)
    lines.push(installed("glab") ? "OK  glab present" : "WARN  Missing glab.");
  lines.push(`Sources ${cfg.repos.length}, browser ${cfg.browser.shared ? "shared" : "default"}`);
  return lines.join("\n");
}
