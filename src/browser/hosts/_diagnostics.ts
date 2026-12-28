import { accessSync, closeSync, constants, statSync } from "node:fs";
import { proc, requireDisplay } from "./_native.ts";
import { type Config, code, executable, exists, hold, ProfileError } from "./_profile.ts";
import { current, Registry } from "./_registry.ts";

function available(path: string) {
  try {
    accessSync(path, constants.X_OK);
    return statSync(path).isFile();
  } catch {
    return false;
  }
}

function offline(cfg: Config) {
  try {
    const profile = hold(cfg, process.cwd());
    profile.close();
    return profile.stale ? "stale" : "unchecked";
  } catch (error) {
    return error instanceof ProfileError ? error.state : "uncertain";
  }
}
function sharedOwner(cfg: Config) {
  const workspace = process.cwd();
  let reg: Registry;
  try {
    reg = new Registry(workspace, false);
  } catch (error) {
    return code(error) === "ENOENT" ? "none" : "uncertain";
  }
  try {
    if (!exists(reg.lock)) return exists(reg.socket) || exists(reg.record) ? "uncertain" : "none";
    const gate = reg.gate(false);
    if (gate !== undefined) {
      closeSync(gate);
      return "none";
    }
    reg.socketInfo();
    const { identity, owner } = reg.read();
    if (identity.project !== workspace || proc(owner.pid).start !== owner.start) return "uncertain";
    return JSON.stringify(identity) === JSON.stringify(current(cfg, workspace)) ? "registered" : "mismatch";
  } catch {
    return "uncertain";
  }
}
export function browsers(cfg?: Config) {
  let sharedAvailable = false;
  try {
    requireDisplay();
    sharedAvailable = true;
  } catch {}
  const channels = {
    chrome: available("/opt/google/chrome/chrome"),
    msedge: available("/opt/microsoft/msedge/msedge"),
  };
  const custom = cfg && executable(cfg, process.cwd());
  return {
    sharedOwner: cfg?.browser.shared ? sharedOwner(cfg) : undefined,
    profile: cfg ? offline(cfg) : "skipped",
    browsers: {
      ...channels,
      configured: cfg && (custom ? available(custom) : channels[cfg.browser.channel]),
      display: !!(process.env.DISPLAY || process.env.WAYLAND_DISPLAY),
      sharedAvailable,
    },
  };
}
