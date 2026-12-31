import { hash, randomUUID } from "node:crypto";
import { closeSync, constants, fstatSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import type { Page } from "playwright-core";
import { allowed, type loadConfig } from "../core/config.ts";
import { openDirectory } from "../core/files.ts";
import { createDirectoryAt, openAt } from "../core/linux.ts";
import { readPng } from "../core/png.ts";
import { isPrivate, mask } from "../core/sanitize.ts";
import { browserRoute } from "../store/navigation.ts";
import { type Box, shoot } from "./_mask.ts";
import { bounded, type clock, timeLeft } from "./_timeout.ts";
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

function save(workspace: string, run: string, bytes: Buffer, prefix = "") {
  if (!/^[a-zA-Z0-9][\w.-]{0,79}$/.test(run)) throw new Error("Invalid run");
  const path = join(".dokimos", "runs", run, `${prefix + randomUUID()}.png`);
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
  if (!readPng(join(workspace, path), { private: true }).equals(bytes))
    throw new Error("Screenshot changed.");
  return path;
}

export function routeHash(hash: string) {
  return hash.startsWith("#/") ? hash : "";
}
export function pageAddress(cfg: ReturnType<typeof loadConfig>, page: Page | string, variants = false) {
  const value = typeof page === "string" ? page : page.url();
  if (!allowed(cfg.app, value)) return "";
  const url = new URL(value);
  return mask(url.origin + url.pathname) + (variants ? url.search + url.hash : "");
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
  const { route, declared } = browserRoute(map, pageAddress(cfg, page, true));
  result.matched_route = route;
  result.route_status = declared ? undefined : "unmapped";
}
type Target = {
  time: typeof clock;
  active: () => boolean;
  page: Page;
  workspace: string;
  run: string;
  selectors: readonly string[];
};
type Proof = { verify: () => Promise<boolean>; hides: (boxes: Box[]) => Promise<boolean> };
export async function capture(
  { page, workspace, run, selectors, active, time }: Target,
  result: StepResult,
  proof: Proof,
) {
  const url = page.url();
  const certain = !result.error || !!result.check_failed;
  const shot = await shoot(page, { extra: selectors, time }).catch(() => undefined);
  const shown = await proof.verify();
  if (!shot || !shown || page.url() !== url) {
    result.error ||= shot
      ? "Screenshot unverified. Check the control is fully visible. Never replay an action."
      : "Screenshot unavailable. Never replay an action.";
    delete result.check_failed;
    if (page.url() !== url) return;
    if (certain) result.halted ??= "cropped";
  }
  if (!shot) return;
  if (await proof.hides(shot.boxes)) result.covered = "proof";
  else if (shot.hidden) result.covered = "frame";
  if (!active()) return;
  const digest = hash("sha256", shot.bytes);
  const path = save(workspace, run, shot.bytes, result.error ? "fail-" : "");
  result.screenshot_path = path;
  return { result, path, digest };
}
async function diagnostic({ page, selectors: extra, time }: Target, everyField: boolean) {
  const budget = everyField ? 1500 : 2500;
  const left = timeLeft(budget, time);
  const controller = new AbortController();
  const remaining = (max = Infinity) => {
    const ms = Math.floor(left());
    if (ms <= 0 || controller.signal.aborted) throw new Error("timeout");
    return Math.min(max, ms);
  };
  const deadline = { remaining, signal: controller.signal };
  try {
    const task = shoot(page, { extra, everyField, patience: everyField ? 200 : 300, deadline, time });
    const shot = await bounded(task, budget, undefined, time);
    remaining();
    return { bytes: shot.bytes, left };
  } finally {
    controller.abort();
  }
}
export async function tabPicture(target: Target) {
  const { bytes } = await diagnostic(target, false);
  return () => (target.active() ? save(target.workspace, target.run, bytes, "tab-") : "");
}
export async function stopPicture(target: Target) {
  try {
    const { bytes, left } = await diagnostic(target, true);
    if (target.active() && left() > 0) return save(target.workspace, target.run, bytes, "stop-");
  } catch {
    return;
  }
}
