import { hash } from "node:crypto";
import { basename, join } from "node:path";
import { readPng } from "../core/png.ts";
import type { Observation } from "../core/report/index.ts";
import { compareTransition, runImage } from "../core/visual.ts";

export type Capture = { result: object; path: string; digest: string };

function expected(capture: Capture | null | undefined, result: object, path: string) {
  if (capture === undefined) return;
  if (!capture || capture.result !== result || capture.path !== path || !capture.digest) throw new Error();
  return capture.digest;
}

function fitReceipt(item: Observation) {
  const tooLarge = () => Buffer.byteLength(JSON.stringify(item)) > 65536;
  if (!tooLarge()) return item;
  if (item.diagnostics.length) {
    item.dropped += item.diagnostics.length;
    item.diagnostics = [];
    if (!tooLarge()) return item;
  }
  if (item.screenshot_sha256) {
    delete item.screenshot_sha256;
    item.image_gap = true;
    if (!tooLarge()) return item;
  }
  const { diagnostics, ...rest } = item;
  return { ...rest, raw_console: item.raw_console || undefined };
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
    const after = expected(capture, result, path);
    if (transition && Buffer.byteLength(JSON.stringify(item)) > 65536 - 1024) throw new Error();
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
      : fitReceipt({ ...item, screenshot_sha256: digest });
  } catch {
    return fitReceipt(transition ? { ...item, visual_gap: true } : { ...item, image_gap: true });
  }
}
