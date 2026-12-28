import { spawnSync } from "node:child_process";
import { closeSync, constants, existsSync, fstatSync, readFileSync, writeFileSync } from "node:fs";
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
    timeout: 3000,
    stdio: ["ignore", "pipe", "ignore"],
  });
}
function exclude() {
  if (git("rev-parse", "--is-inside-work-tree").stdout?.trim() !== "true") return "Local workspace.";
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
export function init() {
  const dir = resolve(".dokimos");
  privateFolder(dir, true);
  const message = exclude();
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
  migrate(process.cwd());
  return `${message} Review .dokimos/config.toml before connecting to the app.`;
}
export function doctor(live: boolean) {
  const cfg = loadConfig(undefined, { safe: true, diagnose: true });
  const lines = [buildInfo(), `Node.js ${process.versions.node}`, authStatus(live, cfg.jira)];
  if (cfg.gitlab.components.length)
    lines.push(installed("glab") ? "OK  glab present" : "WARN  Missing glab.");
  lines.push(`Sources ${cfg.repos.length}, browser ${cfg.browser.shared ? "shared" : "default"}`);
  return lines.join("\n");
}
