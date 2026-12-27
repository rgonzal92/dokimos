import { hash } from "node:crypto";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";
import type { CDPSession, Frame, Page } from "playwright-core";
import * as v from "valibot";
import { readRegular } from "../../core/files.ts";
import { isPrivate } from "../../core/sanitize.ts";
import { evaluate, observe, world } from "./_observe.ts";
import { inside, owner, prepare, rules, scan } from "./_scripts.ts";

const pins = {
  LICENSE: "af175b9d96ee93c21a036152e1b905b0b95304d4ae8c2c921c7609100ba8df7e",
  "LICENSE-3RD-PARTY.txt": "4f8563870d0fca38bbc3e00b6f670cb7fa9f380ba9f26a7f7d1184a6b18b1653",
  "axe.min.js": "29348999450cdf2849a8e70b7912fc2da85a849da39c0d0d5394f51d4a9ed95c",
  "NOTICE.md": "16b2f62db32ec725be549d6c154bf03de5034d321beadde08116d2b182adf5cd",
};

function scanner() {
  let source = "";
  for (const [file, pin] of Object.entries(pins)) {
    const dir =
      file === "NOTICE.md"
        ? import.meta.dirname
        : fileURLToPath(new URL(".", import.meta.resolve("axe-core")));
    const bytes = readRegular(resolve(dir, file), { limit: 700000, private: false });
    if (hash("sha256", bytes) !== pin) throw new Error("Check the installed scanner.");
    if (file === "axe.min.js") source = bytes.toString("utf8");
  }
  return source;
}

type Rule = (typeof rules)[number];
export type AccessibilityCheck = { required?: Rule | null; region?: string; frames?: readonly string[] };
const integer = (min: number, max: number) =>
  v.pipe(v.number(), v.safeInteger(), v.minValue(min), v.maxValue(max));
const row = v.strictObject({
  rule: v.picklist(rules),
  outcome: v.picklist(["violation", "manual review", "passed", "inapplicable"]),
  impact: v.picklist(["critical", "serious", "moderate", "minor", "none"]),
  count: integer(0, 999),
  hint: v.pipe(v.string(), v.regex(/^(document|element [1-9][0-9]{0,4})$/)),
  targets: v.pipe(v.array(integer(1, 99999)), v.maxLength(32)),
});
const report = v.strictObject({
  version: v.optional(v.literal("4.14.1"), "4.14.1"),
  gap: v.picklist(["", "frames omitted", "unavailable", "truncated", "timeout", "changed state"]),
  rules: v.optional(v.pipe(v.array(row), v.maxLength(16)), () => []),
});
export type ScanResult = v.InferOutput<typeof report> & { scope: string };

function stable(value: unknown, scope: string): ScanResult {
  const parsed = v.parse(report, value);
  const found = new Set(parsed.rules.map((r) => r.rule));
  const keys = new Set(parsed.rules.map((r) => `${r.rule}:${r.outcome}`));
  if (keys.size !== parsed.rules.length || (!parsed.gap && found.size !== rules.length)) throw new Error();
  for (const item of parsed.rules) {
    if ((item.outcome === "inapplicable") !== (item.count === 0)) throw new Error();
    if (item.count && keys.has(`${item.rule}:inapplicable`)) throw new Error();
  }
  return { ...parsed, scope };
}

async function contextFor(cdp: CDPSession, frames: readonly string[]) {
  let { frameId, context } = await world(cdp);
  const path = [frameId];
  for (const selector of frames) {
    const element = await evaluate(cdp, context, owner.replace("SELECTOR", JSON.stringify(selector)));
    if (!element.objectId) throw new Error();
    const result = await cdp.send("DOM.describeNode", { objectId: element.objectId });
    if (!result.node.frameId) throw new Error();
    ({ frameId, context } = await world(cdp, result.node.frameId));
    path.push(frameId);
  }
  return { path, context };
}
async function scopeFrame(page: Page, selectors: readonly string[]) {
  let frame = page.mainFrame();
  for (const selector of selectors) {
    const owner = await frame.locator(selector).elementHandle({ timeout: 500 });
    try {
      const nested = await owner.contentFrame();
      if (!nested) throw new Error();
      frame = nested;
    } finally {
      await owner.dispose();
    }
  }
  return frame;
}
async function inventory(cdp: CDPSession, frame: Frame, path: string[]) {
  const children = frame.childFrames();
  if (children.length > 64) throw new Error();
  const { frameTree } = await cdp.send("Page.getFrameTree");
  let level = [frameTree];
  for (const wanted of path) {
    const current = level.find((node) => node.frame.id === wanted);
    if (!current) throw new Error();
    level = current.childFrames ?? [];
    if (level.length > 64) throw new Error();
  }
  const ids = new Set(level.map((child) => child.frame.id));
  for (const child of children) {
    if (ids.size === children.length) break;
    const target = await frame
      .page()
      .context()
      .newCDPSession(child)
      .catch(() => undefined);
    if (!target) continue;
    try {
      const { targetInfo } = await target.send("Target.getTargetInfo");
      if (targetInfo.parentFrameId !== path.at(-1)) throw new Error();
      ids.add(targetInfo.targetId);
    } finally {
      await target.detach();
    }
  }
  if (ids.size !== children.length) throw new Error();
  return ids;
}
async function omitted(cdp: CDPSession, frame: Frame, path: string[], context: number, root: string) {
  for (const frameId of await inventory(cdp, frame, path)) {
    const { backendNodeId } = await cdp.send("DOM.getFrameOwner", { frameId });
    const { object } = await cdp.send("DOM.resolveNode", { backendNodeId, executionContextId: context });
    if (!object.objectId) throw new Error();
    const { result } = await cdp.send("Runtime.callFunctionOn", {
      objectId: object.objectId,
      functionDeclaration: inside,
      arguments: [{ objectId: root }],
    });
    if (typeof result.value !== "boolean") throw new Error();
    if (result.value) return true;
  }
  return false;
}

function valid(region: string, frames: readonly string[]) {
  const selectors = region && region !== "dialog" ? [region, ...frames] : frames;
  return (
    frames.length <= 4 &&
    selectors.every((selector) => /^#[A-Za-z][A-Za-z0-9_-]{0,39}$/.test(selector) && !isPrivate(selector))
  );
}
export async function accessibility(
  page: Page,
  check: AccessibilityCheck,
  action: () => Promise<void>,
): Promise<ScanResult> {
  const { region = "", frames = [] } = check;
  const scope = [...frames, region || "document"].join(" > ");
  const initial = page.url();
  const lost = (gap: ScanResult["gap"]): ScanResult => ({ gap, scope, version: "4.14.1", rules: [] });
  if (!valid(region, frames)) return { ...lost("unavailable"), scope: "document" };
  return observe<ScanResult>(
    page,
    action,
    async (cdp) => {
      const { path, context } = await contextFor(cdp, frames);
      const root = await evaluate(cdp, context, prepare.replace("REGION", JSON.stringify(region)));
      return async (complete) => {
        if (!complete) {
          await evaluate(cdp, context, "takeScope()");
          return;
        }
        if (page.url() !== initial) return lost("changed state");
        const result = await evaluate(cdp, context, `${scanner()}\n${scan}`, true);
        const report = stable(result.value, scope);
        if (frames.length && (await contextFor(cdp, frames)).path.join("/") !== path.join("/"))
          return lost("changed state");
        if (!report.gap && page.mainFrame().childFrames().length) {
          if (!root.objectId) throw new Error();
          if (await omitted(cdp, await scopeFrame(page, frames), path, context, root.objectId))
            report.gap = "frames omitted";
        }
        return page.url() === initial ? report : lost("changed state");
      };
    },
    lost,
  );
}
