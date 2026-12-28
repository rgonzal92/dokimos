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
