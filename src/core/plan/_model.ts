import { hash } from "node:crypto";
import * as v from "valibot";
import { accessibilityRules } from "../accessibility.ts";
import { knownId } from "../config.ts";
import { mask } from "../sanitize.ts";

const text = v.string(),
  blank = v.optional(text, ""),
  items = v.array(text),
  list = v.optional(items, () => []);
const required = v.pipe(
    text,
    v.check((x) => !!x.trim()),
  ),
  id = v.pipe(text, v.check(knownId));
const num = v.pipe(v.number(), v.safeInteger(), v.minValue(0));
const flag = v.optional(v.boolean(), false);
const intent = v.picklist(["CHECK BEHAVIOR", "REPRODUCE", "VERIFY FIX", "UNCONFIRMED"]);
const disposition = v.picklist([
  "covered",
  "automated",
  "partial",
  "uncovered",
  "deferred",
  "blocked",
  "needs_confirmation",
  "outside_browser",
  "excluded",
  "unknown",
]);
const line = v.pipe(v.number(), v.safeInteger(), v.minValue(1));
const citation = v.strictObject({
  page: required,
  file: required,
  line,
  revision: required,
  declaration: line,
  check: blank,
});
const gap = v.strictObject({
  text: required,
  advisory: v.optional(v.picklist(["", "mapping", "automation", "lead"]), ""),
});
const claim = { id: required, text: required, page: blank, source: blank };
const ruling = {
  disposition,
  reason: blank,
  citation: v.nullish(citation),
  outside: v.optional(v.picklist(["", "API", "manual", "unit"]), ""),
};
const obligation = v.strictObject({
  ...claim,
  ...ruling,
  origin: v.picklist(["map", "ai", "jira", "user"]),
  disposition: v.optional(disposition, "unknown"),
  kind: v.nullish(text),
  digest: blank,
  also: list,
  parent: blank,
  kept_for_confirmation: flag,
  manual_partial: v.optional(v.literal(true)),
});
const fields = {
  id,
  obligation_ids: v.pipe(items, v.minLength(1)),
  status: v.picklist(["PLANNED", "UNCONFIRMED", "BLOCKED"]),
  intent,
  priority: v.picklist(["P0", "P1", "P2", "P3"]),
  category: blank,
  source: blank,
  pages: list,
  prerequisites: list,
  steps: blank,
  expected: blank,
  proof: blank,
  reason: blank,
  protected: flag,
  visual: v.optional(v.boolean()),
  transition: flag,
  retain_screen: v.optional(v.boolean()),
  shared: list,
  dependencies: list,
  fix_components: list,
  intent_basis: blank,
  infer: flag,
  code: v.nullish(v.strictObject({ file: required, line, text: required })),
  api: v.nullish(
    v.strictObject({
      method: v.picklist(["PATCH", "POST", "PUT", "DELETE"]),
      path: required,
      status: num,
      requires: v.optional(v.picklist(["status", "readback", "json", "graphql"]), "status"),
    }),
  ),
  accessibility: v.nullish(
    v.strictObject({
      region: blank,
      frames: list,
      required: v.nullish(v.picklist(accessibilityRules)),
    }),
  ),
  persistence: v.optional(v.boolean()),
  persistence_target: v.optional(v.pipe(text, v.maxLength(200))),
  persistence_value: v.optional(v.pipe(text, v.maxLength(200))),
  expected_http: v.optional(v.pipe(v.number(), v.safeInteger(), v.minValue(400), v.maxValue(599))),
  expected_http_method: v.optional(v.pipe(text, v.regex(/^[A-Z]{1,16}$/))),
  expected_http_path: v.optional(v.pipe(text, v.regex(/^\/[^?#\s]*$/))),
  required: v.optional(v.boolean()),
};
const planned = v.strictObject({
  ...fields,
  rule_confirmed: flag,
  requested: flag,
  after_runs: v.optional(num, 0),
  edited: flag,
});
const proposed = v.strictObject({
  case: required,
  value: blank,
  measure: blank,
  status: v.optional(v.literal("UNCONFIRMED")),
});
const fact = v.object({
  id: required,
  kind: text,
  text: required,
  digest: required,
  source: blank,
  also: list,
  seeds: v.optional(v.array(proposed), () => []),
});
const page = v.object({
  route: required,
  component: blank,
  location: blank,
  reason: blank,
  views: list,
  tests: v.optional(v.array(v.unknown()), () => []),
  findings: v.optional(v.array(v.unknown()), () => []),
  obligations: v.optional(v.array(fact), () => []),
});
const pages = v.optional(v.array(page), () => []);
export const inventory = v.object({
  shared_leads: v.optional(items),
  generation: blank,
  pages,
  general: v.optional(v.array(fact), () => []),
  gaps: list,
  omitted_routes: list,
  omitted: v.optional(v.record(text, v.union([num, v.record(text, num)])), () => ({})),
});
const detailsFacts = v.array(
  v.strictObject({
    ...fact.entries,
    source: text,
    also: v.optional(items),
    seeds: v.optional(v.array(proposed)),
  }),
);
export const existingTests = v.array(
  v.strictObject({
    file: text,
    title: text,
    line,
    revision: text,
    checks: items,
    link: v.optional(text),
  }),
);
export const activeFindings = v.array(
  v.strictObject({ id: text, title: text, severity: text, status: text }),
);
const detailPage = v.strictObject({
  route: required,
  component: text,
  location: v.optional(text),
  reason: text,
  views: items,
  tests: existingTests,
  candidate_tests: v.optional(existingTests),
  findings: activeFindings,
  obligations: detailsFacts,
  samples: items,
  controls: items,
  frame: text,
});
export const dossier = v.strictObject({
  schema_version: v.literal(1),
  generation: required,
  pages: v.pipe(v.array(detailPage), v.maxLength(1)),
  general: detailsFacts,
  gaps: items,
  omitted_routes: items,
  omitted: v.strictObject({ pages: num, obligations: v.record(text, num), tests: num, findings: num }),
});
export const publicInventory = v.object({
  ...dossier.entries,
  pages: v.array(v.omit(detailPage, ["samples", "controls", "frame"])),
});
const schema = v.strictObject({
  schema_version: v.literal(1),
  plan_id: id,
  ticket: text,
  request: blank,
  target: text,
  dokimos_build: text,
  generation: blank,
  created_ms: v.optional(num, 0),
  base: blank,
  pasted: flag,
  final: flag,
  pages,
  obligations: v.optional(v.array(obligation), () => []),
  cases: v.optional(v.array(planned), () => []),
  gaps: v.optional(v.array(gap), () => []),
  notes: list,
  run_ids: list,
  run_links: list,
  default_goal: v.nullish(v.strictTuple([intent, text])),
  explicit_goal: flag,
  inferred: v.optional(v.record(text, text), () => ({})),
});
export const edit = v.strictObject({
  obligations: v.optional(
    v.array(v.strictObject({ ...claim, origin: v.picklist(["jira", "ai", "user"]) })),
    () => [],
  ),
  cases: v.optional(v.array(v.strictObject(fields)), () => []),
  dispositions: v.optional(
    v.array(v.strictObject({ ...ruling, ids: v.pipe(items, v.minLength(1)) })),
    () => [],
  ),
  rest: v.optional(
    v.array(
      v.strictObject({
        disposition: v.picklist(["uncovered", "deferred", "blocked", "needs_confirmation"]),
        reason: required,
        kinds: list,
        pages: list,
      }),
    ),
    () => [],
  ),
  gaps: v.optional(v.array(gap), () => []),
  notes: list,
  final: flag,
});
export const answers = v.pipe(
  v.array(
    v.strictObject({
      id,
      source: required,
      expected: blank,
      intent: v.optional(intent),
      pages: v.optional(v.pipe(items, v.minLength(1))),
    }),
  ),
  v.minLength(1),
);
export type Plan = v.InferOutput<typeof schema>;
export type Item = Plan["obligations"][number];
export type Planned = Plan["cases"][number];
export type Citation = v.InferOutput<typeof citation>;
export type Proof = (c: Citation) => boolean;
export function insist(
  value: unknown,
  msg = "Review the plan fields and IDs in skills/run/ledger.md.",
): asserts value {
  if (!value) throw new Error(msg);
}
function formatPath(path: v.BaseIssue<unknown>["path"], unknownKey: boolean) {
  const items = unknownKey ? (path?.slice(0, -1) ?? []) : (path ?? []);
  let out = "";
  for (const item of items) {
    if (typeof item.key === "number") out += `[${item.key}]`;
    else if (typeof item.key === "string") out += out ? `.${item.key}` : item.key;
  }
  return out;
}
function issueHint(issue: v.BaseIssue<unknown>) {
  const unknownKey = issue.type === "strict_object" && issue.expected === "never";
  const where = formatPath(issue.path, unknownKey);
  const reason = unknownKey
    ? "unknown key"
    : issue.type === "min_length"
      ? "must not be empty"
      : issue.type === "max_length"
        ? "exceeds maximum length"
        : issue.expected
          ? `expected ${issue.expected}`
          : "invalid value";
  const target = where ? `Invalid field ${where}` : "Invalid plan record";
  return `${target}: ${reason}. Review the plan fields and IDs in skills/run/ledger.md.`;
}
export function clean<T extends v.GenericSchema>(model: T, value: unknown): v.InferOutput<T> {
  const parsed = v.safeParse(model, value);
  insist(parsed.success, parsed.success ? "" : issueHint(parsed.issues[0]));
  const raw = JSON.stringify(value);
  insist(Buffer.byteLength(raw) <= 1048576 && mask(raw) === raw, "Use redacted plan content of up to 1 MiB.");
  return parsed.output;
}
export function digest(data: unknown) {
  return hash("sha256", JSON.stringify(data)).slice(0, 32);
}
export function checked(value: unknown) {
  const saved = v.safeParse(schema, value);
  insist(saved.success, "Invalid plan. Keep the original.");
  const plan = saved.output;
  const rows = new Set(plan.obligations.map((o) => o.id));
  insist(
    rows.size === plan.obligations.length && new Set(plan.cases.map((c) => c.id)).size === plan.cases.length,
  );
  if (!plan.run_links.length) plan.run_links = plan.run_ids.map(() => "");
  const linked = plan.run_links.filter(Boolean);
  insist(
    plan.run_links.length === plan.run_ids.length &&
      new Set(linked).size === linked.length &&
      new Set(plan.run_ids).size === plan.run_ids.length,
  );
  insist(
    plan.cases.every((c) => c.obligation_ids.every((k) => rows.has(k))) &&
      (!plan.final || plan.obligations.every((o) => o.disposition !== "unknown")),
  );
  return plan;
}
