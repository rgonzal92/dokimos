import { hash } from "node:crypto";
import { realpathSync } from "node:fs";
import { homedir } from "node:os";
import { resolve } from "node:path";
import type { loadConfig } from "../src/core/config.ts";

export function profileId(cfg: ReturnType<typeof loadConfig>, workspace = process.cwd()) {
  const app = new URL(cfg.app.base_url);
  const target = cfg.browser.executable_path;
  let executable: string | null = null;
  if (target) {
    const path = resolve(workspace, target.replace(/^~(?=\/|$)/, homedir()));
    try {
      executable = realpathSync(path);
    } catch {
      executable = path;
    }
  }
  const id = [
    realpathSync(workspace),
    app.protocol.slice(0, -1),
    app.hostname.replace(/^\[|\]$/g, ""),
    Number(app.port) || (app.protocol === "https:" ? 443 : 80),
    cfg.browser.channel,
    executable,
  ];
  if (cfg.browser.shared) id.push("shared");
  return hash("sha256", JSON.stringify(id));
}
