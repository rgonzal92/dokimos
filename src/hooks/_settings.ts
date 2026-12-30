import { closeSync, constants, fstatSync, openSync, readSync, realpathSync } from "node:fs";
import { join } from "node:path";
import { parse } from "smol-toml";
import { record } from "./_policy.ts";

const maxSettings = 1_048_576;

export function settings(cwd: string): Record<string, unknown> {
  try {
    const file = join(realpathSync.native(cwd), ".dokimos/config.toml");
    if (realpathSync.native(file) !== file) return {};
    const fd = openSync(file, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
    try {
      const info = fstatSync(fd);
      if (!info.isFile() || info.nlink !== 1 || info.size > maxSettings || !(info.mode & 0o444)) return {};
      const bytes = Buffer.alloc(info.size + 1);
      if (readSync(fd, bytes) !== info.size) return {};
      return parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes.subarray(0, info.size)));
    } finally {
      closeSync(fd);
    }
  } catch {
    return {};
  }
}

export function allowedHosts(cwd: string) {
  const hosts = new Set(["localhost", "127.0.0.1"]);
  const { app } = settings(cwd);
  if (record(app) && Array.isArray(app.allowed_hosts)) {
    for (const host of app.allowed_hosts) if (typeof host === "string") hosts.add(host.toLowerCase());
  }
  return hosts;
}
