import { hash } from "node:crypto";
import { closeSync, fstatSync, lstatSync, readlinkSync, realpathSync, type Stats } from "node:fs";
import { homedir, hostname } from "node:os";
import { join, relative, resolve } from "node:path";
import { loadConfig } from "../../core/config.ts";
import { openDirectory, personalStorage } from "../../core/files.ts";
import { createDirectoryAt, flock } from "../../core/linux.ts";

export class HostError extends Error {}
export const SETUP = "Run /dokimos:setup and check .dokimos/config.toml.";
export const BLOCKED =
  "LOCK_PRESENT. Shared owner or exit uncertain. Do not remove locks. Use /dokimos:setup.";
export const MISMATCH = "Shared Browser settings or build changed. Request release via /dokimos:setup.";
export const BUSY = "BUSY. Shared Browser in use. Wait for the current client or operation to finish.";
export const LOST = "Shared connection lost. Outcome unknown. Never replay. Check /dokimos:setup.";
export const LOGIN = "Shared sign-in unverified. Request personal login or release via /dokimos:setup.";
export const STOP =
  "Shared page stopped. Ask before browser_reset closes all managed tabs and discards drafts.";
export const UNRESOLVED = "Shared Browser cleanup unresolved. Do not remove locks. Use /dokimos:setup.";
const unsafe = "Unsafe ownership, type or permissions on the Saved Profile.";
export type Config = ReturnType<typeof loadConfig>;
export const message = (e: unknown, fallback = SETUP) => (e instanceof HostError ? e.message : fallback);
export const code = (e: unknown) => (e as NodeJS.ErrnoException).code;
export function config(workspace: string) {
  return loadConfig(join(workspace, ".dokimos/config.toml"), { safe: true });
}
export function storage(workspace: string) {
  const folder = personalStorage(true);
  if (!relative(workspace, folder).startsWith("../")) throw new HostError(SETUP);
  return folder;
}
export function executable(cfg: Config, workspace: string) {
  const target = cfg.browser.executable_path;
  if (!target) return;
  const path = resolve(workspace, target.replace(/^~(?=\/|$)/, homedir()));
  try {
    return realpathSync(path);
  } catch {
    return path;
  }
}
export function profileId(cfg: Config, workspace = process.cwd()) {
  const app = new URL(cfg.app.base_url);
  const id = [
    realpathSync(workspace),
    app.protocol.slice(0, -1),
    app.hostname.replace(/^\[|\]$/g, ""),
    Number(app.port) || (app.protocol === "https:" ? 443 : 80),
    cfg.browser.channel,
    executable(cfg, workspace) ?? null,
  ];
  if (cfg.browser.shared) id.push("shared");
  return hash("sha256", JSON.stringify(id));
}
export function same({ dev, ino }: Stats, { dev: device, ino: inode }: Stats) {
  return dev === device && ino === inode;
}
function secure(stats: Stats) {
  if (!stats.isDirectory() || stats.uid !== process.getuid?.() || (stats.mode & 0o7777) !== 0o700)
    throw new HostError(unsafe);
}
export function exists(path: string) {
  return !!lstatSync(path, { throwIfNoEntry: false });
}
function checkMarker(path: string, shared: boolean) {
  const marker = join(path, "SingletonLock");
  if (!exists(marker)) return false;
  const unknown = new HostError("LOCK_PRESENT. Owner unknown. Stop and use /dokimos:setup.");
  if (shared) throw unknown;
  let target: string;
  try {
    target = readlinkSync(marker);
  } catch {
    throw unknown;
  }
  const host = `${hostname()}-`;
  if (!target.startsWith(host) || !/^[1-9]\d{0,8}$/.test(target.slice(host.length))) throw unknown;
  try {
    process.kill(Number(target.slice(host.length)), 0);
  } catch (e) {
    if (code(e) === "ESRCH") return true;
  }
  throw new HostError(
    "LOCK_PRESENT. A process with the lock's number is running. Stop and use /dokimos:setup.",
  );
}
function directory(cfg: Config, workspace: string, create: boolean) {
  let path = storage(workspace);
  for (const part of ["profiles", profileId(cfg, workspace)]) {
    if (create) {
      const parent = openDirectory(path);
      try {
        secure(fstatSync(parent));
        createDirectoryAt(parent, part);
      } finally {
        closeSync(parent);
      }
    }
    path = join(path, part);
    secure(lstatSync(path));
  }
  return path;
}
export function hold(cfg: Config, workspace: string, create = false) {
  let path: string;
  try {
    path = directory(cfg, workspace, create);
  } catch (error) {
    if (code(error) === "ENOENT")
      throw new HostError(
        "MISSING. Run /dokimos:setup for personal auth login, then call browser_reset(reload_auth=true).",
      );
    throw error;
  }
  const fd = openDirectory(path);
  try {
    const info = fstatSync(fd);
    secure(info);
    try {
      flock(fd, { nonblocking: true });
    } catch (error) {
      if (code(error) !== "EAGAIN") throw error;
      throw new HostError(
        "BUSY. Dokimos profile is in use. If this session's Info-only Check shows profile=owned, this session holds it. Otherwise ask its owner to release it.",
      );
    }
    const stale = checkMarker(path, cfg.browser.shared);
    const matches = (current: Config) => {
      try {
        return same(info, lstatSync(directory(current, workspace, false)));
      } catch {
        return false;
      }
    };
    if (!matches(cfg)) throw new HostError(unsafe);
    return { path, stale, matches, close: () => closeSync(fd) };
  } catch (error) {
    closeSync(fd);
    throw error;
  }
}
export type Profile = ReturnType<typeof hold>;
