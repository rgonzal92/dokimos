import { randomUUID } from "node:crypto";
import { closeSync, constants, fstatSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import type { Page } from "playwright-core";
import { allowed, type loadConfig } from "../core/config.ts";
import { openDirectory } from "../core/files.ts";
import { createDirectoryAt, openAt } from "../core/linux.ts";
import { readPng } from "../core/png.ts";
import { isPrivate, mask } from "../core/sanitize.ts";
import { locate } from "../store/navigation.ts";
import type { MapDb, StepResult } from "./types.ts";

function safe(fd: number, mode = 0o077) {
  const st = fstatSync(fd);
  if (st.uid !== process.getuid?.() || st.mode & mode) throw new Error("Unsafe evidence folder");
}

function write(folder: number, name: string, bytes: Buffer) {
  const fd = openAt(folder, name, constants.O_WRONLY | constants.O_CREAT | constants.O_EXCL);
  try {
    writeFileSync(fd, bytes);
  } finally {
    closeSync(fd);
  }
}

function save(workspace: string, run: string, bytes: Buffer, failed: boolean) {
  if (!/^[a-zA-Z0-9][\w.-]{0,79}$/.test(run)) throw new Error("Invalid run");
  const path = join(".dokimos", "runs", run, `${(failed ? "fail-" : "") + randomUUID()}.png`);
  const base = openDirectory(join(workspace, ".dokimos"));
  try {
    safe(base, 0o022);
    createDirectoryAt(base, "runs");
    const runs = openAt(base, "runs", constants.O_DIRECTORY);
    try {
      safe(runs);
      createDirectoryAt(runs, run);
      const folder = openAt(runs, run, constants.O_DIRECTORY);
      try {
        safe(folder);
        write(folder, path.split("/").at(-1) ?? "", bytes);
      } finally {
        closeSync(folder);
      }
    } finally {
      closeSync(runs);
    }
  } finally {
    closeSync(base);
  }
  readPng(join(workspace, path));
  return path;
}

export function pageAddress(cfg: ReturnType<typeof loadConfig>, page: Page) {
  if (!allowed(cfg.app, page.url())) return "";
  const url = new URL(page.url());
  return mask(url.origin + url.pathname);
}
export function location(cfg: ReturnType<typeof loadConfig>, map: MapDb, page: Page, result: StepResult) {
  const address = pageAddress(cfg, page);
  if (!address) return;
  const url = new URL(page.url());
  const keys = new Set<string>();
  if (url.search.length <= 8192)
    for (const k of url.searchParams.keys()) {
      if (/^[A-Za-z][\w.-]{0,49}$/.test(k) && !isPrivate(k) && mask(k) === k) keys.add(k);
    }
  if (keys.size) result.query_keys = [...keys].sort();
  result.current_url = address;
  [result.matched_route] = locate(map, result.current_url);
}
export async function capture(
  page: Page,
  workspace: string,
  run: string,
  result: StepResult,
  verify: () => Promise<boolean>,
) {
  const url = page.url();
  const bytes = await page.screenshot({ type: "png" });
  const shown = await verify();
  if (!shown || page.url() !== url) {
    result.error ||= "Screenshot unverified. Check the control is fully visible. Never replay an action.";
    delete result.check_failed;
    if (page.url() !== url) return;
    result.halted ??= "cropped";
  }
  result.screenshot_path = save(workspace, run, bytes, !!result.error);
}
