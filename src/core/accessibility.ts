import axe from "axe-core";
import * as v from "valibot";
import { isPrivate } from "./sanitize.ts";

const known = new Set(axe.getRules().map((rule) => rule.ruleId));
const accessibilityRule = v.pipe(
  v.string(),
  v.check((id) => known.has(id)),
);
export const accessibilityCheck = v.nullish(
  v.strictObject({
    region: v.optional(v.string(), ""),
    frames: v.optional(v.array(v.string()), () => []),
    required: v.nullish(accessibilityRule),
  }),
);
export const accessibilityRules = ["button-name", "label", "image-alt", "color-contrast"] as const;
export type AccessibilityCheck = {
  required?: string | null;
  region?: string;
  frames?: readonly string[];
};
const maxFrames = 4;
const separator = " > ";
export function publicScanScope({ frames = [], region = "" }: AccessibilityCheck) {
  if (frames.length > maxFrames) return false;
  const selectors = region && region !== "dialog" ? [...frames, region] : frames;
  return selectors.every((key) => /^(?:[#.]?[a-z][a-z0-9_-]{0,63})$/i.test(key) && !isPrivate(key));
}
export function scanScope({ frames = [], region }: AccessibilityCheck) {
  return [...frames, region || "document"].join(separator);
}
function validScope(scope: string) {
  const frames = scope.split(separator, maxFrames + 2);
  const region = frames.pop();
  return !!region && publicScanScope({ frames, region: region === "document" ? "" : region });
}
export function scanExpectation(check: AccessibilityCheck) {
  return `Accessibility ${check.required} in ${scanScope(check)}`;
}

const integer = (min: number, max: number) =>
  v.pipe(v.number(), v.safeInteger(), v.minValue(min), v.maxValue(max));
export const scanLimits = { sampleSize: 32, maxCount: 999, maxPosition: 99999 } as const;
const row = v.strictObject({
  rule: accessibilityRule,
  outcome: v.picklist(["violation", "manual review", "passed", "inapplicable"]),
  impact: v.picklist(["critical", "serious", "moderate", "minor", "none"]),
  count: integer(0, scanLimits.maxCount),
  hint: v.pipe(v.string(), v.regex(/^(document|element [1-9][0-9]{0,4})$/)),
  targets: v.pipe(v.array(integer(1, scanLimits.maxPosition)), v.maxLength(scanLimits.sampleSize)),
});
function validPositions({ targets, count, outcome, hint }: v.InferOutput<typeof row>, complete: boolean) {
  if (targets.length > count || new Set(targets).size !== targets.length) return false;
  if (complete && outcome === "violation" && targets.length !== count) return false;
  if (hint === "document") return !count || targets.length < Math.min(count, scanLimits.sampleSize);
  return hint === `element ${targets[0]}`;
}
const summary = v.strictObject({
  version: v.pipe(v.string(), v.regex(/^(?:\d+\.\d+\.\d+|unavailable)$/)),
  gap: v.picklist(["", "frames omitted", "unavailable", "truncated", "timeout", "changed state"]),
  rules: v.pipe(v.array(row), v.maxLength(20)),
});
export const scanSummary = v.pipe(
  summary,
  v.check(({ rules, gap, version }) => {
    if (!gap && version === "unavailable") return false;
    const found = new Set(rules.map((r) => r.rule));
    const keys = new Set(rules.map((r) => `${r.rule}:${r.outcome}`));
    if (keys.size !== rules.length || (!gap && accessibilityRules.some((rule) => !found.has(rule))))
      return false;
    for (const item of rules) {
      if ((item.outcome === "inapplicable") !== (item.count === 0)) return false;
      if (!validPositions(item, !gap)) return false;
      if (item.count && keys.has(`${item.rule}:inapplicable`)) return false;
    }
    return true;
  }),
);
const count = v.pipe(v.number(), v.safeInteger(), v.minValue(0));
const historicalRow = v.strictObject({
  ...row.entries,
  impact: v.string(),
  count,
  hint: v.string(),
  targets: v.optional(v.array(count)),
});
export const savedScan = v.pipe(
  v.strictObject({
    scope: v.optional(v.string()),
    version: v.optional(summary.entries.version),
    gap: v.string(),
    rules: v.optional(v.array(historicalRow)),
  }),
  v.transform(({ scope, ...report }) => {
    if (scope && validScope(scope) && v.is(scanSummary, report)) return { scope, ...report };
    return { gap: "unavailable" as const, rules: [], scope: undefined };
  }),
);
