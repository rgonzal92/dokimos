import { hash } from "node:crypto";
import { basename, join } from "node:path";
import { MAX_ENTRY } from "../core/files.ts";
import { readPng } from "../core/png.ts";
import type { Observation } from "../core/report/index.ts";
import { compareTransition, runImage } from "../core/visual.ts";

export type Capture = { result: object; path: string; digest: string };

function liveDigest(capture: Capture | null | undefined, result: object, path: string) {
  if (capture === undefined) return;
  if (!capture || capture.result !== result || capture.path !== path || !capture.digest) throw new Error();
  return capture.digest;
}

export function fitsReceipt(item: object, reserve = 1024) {
  return Buffer.byteLength(JSON.stringify(item)) <= MAX_ENTRY - reserve;
}

function compactReceipt(item: Observation) {
  if (fitsReceipt(item, 0)) return item;
  if (item.diagnostics.length) {
    item.dropped += item.diagnostics.length;
    item.diagnostics = [];
    if (fitsReceipt(item, 0)) return item;
  }
  if (item.screenshot_sha256) {
    delete item.screenshot_sha256;
    item.image_gap = true;
    if (fitsReceipt(item, 0)) return item;
  }
  const { diagnostics, ...rest } = item;
  const compact = {
    ...rest,
    raw_console: item.raw_console || undefined,
    generation: item.generation || undefined,
  };
  if (compact.visual_gap && !fitsReceipt(compact, 0)) {
    delete compact.visual_gap;
    compact.image_gap = true;
  }
  return compact;
}

export function bindImage(
  workspace: string,
  run: string,
  item: Observation,
  result: object,
  capture?: Capture | null,
  transition?: Observation[],
) {
  const path = item.screenshot;
  if (path === null) return item;
  try {
    if (!runImage(run, path) || /^(stop|tab)-/.test(basename(path))) throw new Error();
    const after = liveDigest(capture, result, path);
    if (transition && !fitsReceipt(item)) throw new Error();
    const first = transition?.[0];
    if (first) {
      if (!first.screenshot || !first.before_sha256) throw new Error();
      const visual = compareTransition(workspace, run, first.screenshot, path, Date.now, {
        before: first.before_sha256,
        after,
      });
      return { ...item, ...visual };
    }
    const digest = hash("sha256", readPng(join(workspace, path), { private: true }));
    if (after !== undefined && after !== digest) throw new Error();
    return transition
      ? { ...item, before_sha256: digest }
      : compactReceipt({ ...item, screenshot_sha256: digest });
  } catch {
    return compactReceipt(transition ? { ...item, visual_gap: true } : { ...item, image_gap: true });
  }
}

export function proofReader(workspace: string, run: string) {
  const answers = new Map<string, string>();
  return (path: string, expected?: string) => {
    if (!runImage(run, path)) return false;
    if (!answers.has(path)) {
      try {
        const data = readPng(join(workspace, path), { private: true });
        answers.set(path, hash("sha256", data));
      } catch {
        answers.set(path, "");
      }
    }
    return !!answers.get(path) && (!expected || answers.get(path) === expected);
  };
}
