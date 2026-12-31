import { setTimeout as sleep } from "node:timers/promises";
import type { Page } from "playwright-core";
import { matching } from "./binding.ts";

export type StartCheck = { path: string; fields: { name: string; marker: [string, string] }[] };
export async function differing(page: Page, { fields }: StartCheck, limit: number) {
  const end = performance.now() + limit;
  while (true) {
    const markers = fields.map((field) => field.marker);
    const found = await matching(page.locator("body"), markers).catch(() => [] as boolean[]);
    const missing = fields.filter((_, i) => !found[i]).map((field) => field.name);
    if (!missing.length || performance.now() >= end) return missing;
    await sleep(100);
  }
}

import { reviewedConfig, type workspaceConfig } from "../core/config.ts";
import { factScope } from "../store/facts.ts";
import { hasBrowserScope, navigationScope } from "../store/navigation.ts";
import type { MapDb } from "./types.ts";

export async function checkNavigation(
  db: MapDb,
  page: Page,
  cfg: ReturnType<typeof workspaceConfig>,
  workspace: string,
) {
  if (!cfg.start_check && !hasBrowserScope(db)) return;
  navigationScope(db, "", "");
  const { account, role, context_markers } = cfg.start_check ?? {};
  if (
    !account ||
    !role ||
    !cfg.app.revision ||
    URL.parse(page.url())?.origin !== new URL(cfg.app.base_url).origin
  )
    return;
  try {
    const markers = [account, role, ...Object.values(context_markers ?? {})];
    const seen = await matching(page.locator("body"), markers);
    if (seen.length !== markers.length || !seen.every(Boolean)) return;
    const scope = factScope(cfg, workspace);
    navigationScope(db, scope.context, scope.build, true, () => reviewedConfig(workspace, cfg));
  } catch {
    // Continue with source locators and fresh references only.
  }
}
