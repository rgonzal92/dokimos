import * as v from "valibot";
import { knownId } from "../config.ts";
import { fence } from "../sanitize.ts";
import { HUNT_PAGE_LIMIT, huntPage } from "./_hunt.ts";
import { identifier } from "./_scope.ts";
import { deployment, ensure, intent, parse } from "./_types.ts";

const text = v.string(),
  blank = v.optional(text, "");
const check = { page: text, risk: text, conditions: text, checkpoint: text };
const assertion = v.strictObject({
  ...check,
  file: text,
  line: v.number(),
  revision: text,
  declaration: v.optional(v.number(), 0),
  check: blank,
});
const candidate = v.strictObject({
  ...check,
  id: text,
  priority: v.picklist(["P0", "P1", "P2", "P3"]),
  source: text,
  basis: v.picklist(["rule", "symptom", "unknown"]),
  deployment: v.nullish(deployment),
  deployment_fix: blank,
  goal: v.nullish(intent),
  assertion: v.nullish(assertion),
  outside: v.nullish(v.picklist(["unit", "API", "manual"])),
  expand: blank,
  required: v.optional(v.boolean(), false),
});
const plan = v.strictObject({
  kind: v.literal("plan"),
  mode: v.picklist(["regression", "smoke", "bug-hunt"]),
  cases: v.array(candidate),
  progress: v.optional(v.record(text, text), () => ({})),
  stop: v.nullish(v.picklist(["equivalent", "unrelated", "limit", "safety"])),
});
type Plan = v.InferOutput<typeof plan>;
type Candidate = v.InferOutput<typeof candidate>;
type Preview = {
  environment: string;
  revision: string;
  build: string;
  now: number;
  verify: (p: v.InferOutput<typeof assertion>) => boolean;
};
const limits = { smoke: [7, 7], regression: [20, 24], "bug-hunt": [10, HUNT_PAGE_LIMIT] } as const;
function slot(p: Plan, c: Candidate, key: string, slots: Map<string, string>, progress: boolean) {
  const found = slots.get(key);
  if (found) return found;
  if (p.mode === "smoke" && c.priority > "P1") return "Gap smoke priority";
  const [initial, maximum] = limits[p.mode];
  if (slots.size >= maximum) return "Gap cap";
  if (slots.size >= initial) {
    if (p.stop) return `Gap ${p.stop}`;
    if (!progress) return "Gap no progress";
    if (!c.expand.trim()) return "Gap reason";
  }
  const label = slots.size < initial ? "selected" : "expanded";
  slots.set(key, label);
  return label;
}
function coverage(c: Candidate, ctx: Preview, files: Set<string>, page: string, hunt: boolean) {
  const p = c.assertion;
  if (!p) return ["unknown", ""] as const;
  if (!files.has(p.file) && files.size >= 20) return ["unknown", " | Citation not checked"] as const;
  files.add(p.file);
  if (!ctx.verify(p) || !p.revision.trim() || p.line < 1)
    return ["unknown", " | No direct assertion in cited test"] as const;
  if ((hunt ? huntPage(p.page) : p.page) !== page || p.risk !== c.risk) return ["unrelated", ""] as const;
  return [p.conditions === c.conditions && p.checkpoint === c.checkpoint ? "full" : "partial", ""] as const;
}
function goal(c: Candidate, ctx: Preview, hunt: boolean) {
  if (hunt && !c.goal) return { intent: "CHECK BEHAVIOR", blocked: false };
  const d = c.deployment;
  const deployed =
    d &&
    knownId(d.revision) &&
    d.revision !== ctx.build &&
    knownId(d.component) &&
    d.environment === ctx.environment &&
    d.observed_ms <= ctx.now &&
    knownId(c.deployment_fix) &&
    d.correction === c.deployment_fix;
  const fallback = { rule: "CHECK BEHAVIOR", symptom: "REPRODUCE", unknown: "UNCONFIRMED" };
  const intent = c.goal ?? (deployed ? "VERIFY FIX" : fallback[c.basis]);
  const configured = ctx.revision && ctx.revision !== ctx.build && !d;
  return { intent, blocked: intent === "VERIFY FIX" && !deployed && !configured };
}
export function preview(data: unknown, ctx: Preview) {
  const p = parse(plan, data),
    files = new Set<string>(),
    ids = new Set<string>(),
    seen = new Map<string, string>(),
    slots = new Map<string, string>();
  const hunt = p.mode === "bug-hunt";
  const cases = p.cases.map((c) => {
    identifier(c.id);
    ensure(
      !ids.has(c.id) && [c.source, c.page, c.risk, c.conditions, c.checkpoint].every((x) => x.trim()),
      "Use unique case IDs and nonblank check details.",
    );
    ids.add(c.id);
    const page = hunt ? huntPage(c.page) : c.page;
    const [rating, note] = coverage(c, ctx, files, page, hunt);
    return { c, page, rating, note, rank: c.priority + Number(!c.required) + Number(rating === "full") };
  });
  let progress = false;
  const rows = [];
  for (const { c, page, rating, note } of cases.sort((a, b) => a.rank.localeCompare(b.rank))) {
    const { intent, blocked } = goal(c, ctx, hunt);
    const key = JSON.stringify([intent, page, c.risk, c.conditions, c.checkpoint, c.outside ?? ""]);
    const first = seen.get(key);
    const label = first
      ? `duplicate ${first}`
      : c.outside
        ? `outside ${c.outside}`
        : slot(p, c, hunt ? page : c.id, slots, progress);
    if (!first && (!hunt || c.outside || slots.has(page))) seen.set(key, c.id);
    if (label === "selected" && p.progress[c.id]?.trim()) progress = true;
    rows.push(`${c.id} | ${intent} | ${rating} | ${label}${blocked ? " | BLOCKED deployment" : ""}${note}`);
  }
  if (p.mode === "smoke" && slots.size < 3) rows.push("Gap fewer than 3 distinct smoke checks");
  return fence(rows.join("\n"), { maxChars: 65536, maxLines: 65536 });
}
