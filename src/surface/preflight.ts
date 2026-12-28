import { opendirSync } from "node:fs";
import { browsers } from "../browser/hosts/index.ts";
import { buildHash } from "../core/build.ts";
import { loadConfig, SettingsError } from "../core/config.ts";
import { installed } from "../core/remote.ts";
import { bubblewrap } from "../core/sandbox.ts";
import { mask } from "../core/sanitize.ts";
import { authStatus } from "../jira/client.ts";
import { initializeWorkspace } from "./workspace.ts";

function markers() {
  const result = { tsconfig: false, jsconfig: false, playwright: false, csproj: false, partial: true };
  const dir = opendirSync(".");
  try {
    for (let i = 0; i < 4096; i++) {
      const entry = dir.readSync();
      if (!entry) {
        result.partial = false;
        break;
      }
      if (!entry.isFile()) continue;
      result.tsconfig ||= entry.name === "tsconfig.json";
      result.jsconfig ||= entry.name === "jsconfig.json";
      result.playwright ||= entry.name.startsWith("playwright.config.");
      result.csproj ||= entry.name.endsWith(".csproj");
    }
  } finally {
    dir.closeSync();
  }
  return result;
}
export function preflight(live: boolean) {
  const { sealedRuns, moreSealedRuns } = initializeWorkspace();
  let bwrap = false;
  try {
    bubblewrap();
    bwrap = true;
  } catch {}
  return {
    status: "ready",
    node: process.versions.node,
    build: buildHash(),
    sealedRuns,
    moreSealedRuns,
    markers: markers(),
    integrations: { acli: !!installed("acli"), glab: !!installed("glab"), bwrap },
    ...settings(live),
  };
}

function settings(live: boolean) {
  try {
    const cfg = loadConfig(undefined, { safe: true, diagnose: true });
    if (new URL(cfg.app.base_url).hostname.replace(/\.$/, "") === "app.example.test")
      return { settings: "template", ...browsers() };
    return {
      settings: "configured",
      jira: live ? authStatus(true, cfg.jira) : undefined,
      sources: cfg.repos.length,
      mode: cfg.browser.shared ? "shared" : "default",
      target_agency: cfg.target_agency && mask(cfg.target_agency),
      ...browsers(cfg),
    };
  } catch (error) {
    if (!(error instanceof SettingsError)) throw error;
    return { settings: "invalid", ...browsers(), hints: [...new Set(error.message.split("\n"))] };
  }
}
