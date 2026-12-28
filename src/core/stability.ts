import * as v from "valibot";

export const stabilityRoles = [
  "main",
  "banner",
  "navigation",
  "region",
  "article",
  "section",
  "header",
  "footer",
  "aside",
  "div",
  "span",
  "p",
  "img",
  "button",
  "form",
  "dialog",
  "list",
  "listitem",
  "table",
  "row",
  "cell",
  "heading",
  "alert",
  "status",
  "group",
  "complementary",
  "contentinfo",
  "presentation",
  "generic",
] as const;
export const freezeMinimum = 200;
const count = v.pipe(v.number(), v.safeInteger(), v.minValue(0), v.maxValue(999));
export const stabilityResult = v.pipe(
  v.strictObject({
    cls_score: v.pipe(v.number(), v.minValue(0), v.maxValue(1000)),
    shift_count: count,
    roles: v.pipe(v.array(v.picklist(stabilityRoles)), v.maxLength(3)),
    freeze_count: count,
    max_blocking_ms: v.pipe(v.number(), v.minValue(0), v.maxValue(60000)),
    gap: v.picklist(["", "frames omitted", "unavailable", "timeout", "changed state", "truncated"]),
  }),
  v.check((r) => (r.freeze_count ? r.max_blocking_ms >= freezeMinimum : r.max_blocking_ms === 0)),
  v.check((r) => r.shift_count > 0 || (r.cls_score === 0 && !r.roles.length)),
);
export type Stability = v.InferOutput<typeof stabilityResult>;

export function exceeded(result: Stability) {
  return (
    ["", "timeout", "frames omitted"].includes(result.gap) &&
    (result.cls_score > 0.1 || result.max_blocking_ms > 500)
  );
}
