import * as v from "valibot";
import { accessibilityRule, savedScan } from "../accessibility.ts";
import { journeyStep } from "../journey.ts";
import { stabilityResult } from "../stability.ts";

const text = v.string(),
  flag = v.optional(v.boolean(), false),
  blank = v.optional(text, "");
const array = v.array(text),
  list = v.optional(array, () => []),
  dict = v.optional(v.record(text, text), () => ({}));
const num = v.pipe(v.number(), v.safeInteger(), v.minValue(0));
const positive = v.pipe(num, v.minValue(1)),
  zero = v.optional(num, 0);
const marker = v.strictTuple([text, text]);
const checks = accessibilityRule;
const api = v.strictObject({
  method: v.picklist(["POST", "PATCH", "PUT", "DELETE"]),
  path: text,
  status: v.pipe(num, v.minValue(100), v.maxValue(599)),
  requires: v.optional(v.picklist(["status", "json", "graphql", "readback"]), "status"),
});
const accessibility = v.strictObject({ required: v.nullish(checks), region: blank, frames: list });
const intent = v.picklist(["REPRODUCE", "VERIFY FIX", "CHECK BEHAVIOR", "UNCONFIRMED"]);
const testCase = v.strictObject({
  id: text,
  intent,
  criteria: array,
  pages: array,
  prerequisites: array,
  transition: flag,
  retain_screen: v.optional(v.boolean()),
  protected: flag,
  shared: v.optional(v.array(v.pipe(text, v.regex(/^[a-z0-9][a-z0-9_.-]{0,63}$/i))), () => []),
  dependencies: list,
  fix_components: list,
  intent_basis: blank,
  plan_digest: blank,
  expectation: v.optional(
    v.strictObject({
      origin: v.picklist(["user", "jira", "request", "pending"]),
      expected: text,
      source: text,
      obligations: array,
    }),
  ),
  blocked: flag,
  persistence: v.optional(v.boolean()),
  persistence_target: v.optional(v.pipe(text, v.maxLength(200))),
  persistence_value: v.optional(v.pipe(text, v.maxLength(200))),
  expected_http: v.optional(v.pipe(v.number(), v.safeInteger(), v.minValue(400), v.maxValue(599))),
  expected_http_method: v.optional(v.pipe(text, v.regex(/^[A-Z]{1,16}$/))),
  expected_http_path: v.optional(v.pipe(text, v.regex(/^\/[^?#\s]*$/))),
  visual: v.optional(v.boolean()),
  api: v.nullish(api),
  accessibility: v.nullish(accessibility),
});
const claim = v.strictObject({ status: text, source: text, expected: text });
const jira = v.strictObject({
  site: blank,
  claims: v.optional(v.array(claim), () => []),
  inferred: v.optional(v.record(text, marker), () => ({})),
});
const deployment = v.strictObject({
  source: v.picklist(["visible", "history", "user"]),
  observed_ms: num,
  environment: text,
  component: text,
  revision: text,
  correction: text,
  links: list,
});
const versions = v.optional(v.array(deployment), () => []);
const start = v.strictObject({
  kind: v.literal("start"),
  command: v.picklist(["test", "run", "bug-hunt"]),
  ticket: text,
  request: blank,
  criteria: array,
  pages: array,
  cases: v.array(testCase),
  selected: array,
  gaps: list,
  questions: list,
  exclusions: list,
  actions: list,
  started_ms: zero,
  observations: dict,
  requirements: dict,
  scoped: flag,
  advisories: v.optional(v.record(text, v.picklist(["mapping", "automation", "lead"])), () => ({})),
  versions,
  unrecorded: dict,
  configured_revision: blank,
  outside_browser: list,
  start_check: v.optional(
    v.strictObject({
      role: v.optional(text),
      context_markers: v.optional(v.record(text, text)),
    }),
  ),
  jira: v.nullish(jira),
  plan_link: blank,
});
export type Start = v.InferOutput<typeof start>;
export type Case = v.InferOutput<typeof testCase>;
export type Deployment = v.InferOutput<typeof deployment>;
export type Ticket = v.InferOutput<typeof jira>;

class AdmissionRefusal extends Error {}
export class AdmissionStop extends AdmissionRefusal {}
export function admissionRefusal(error: unknown) {
  return error instanceof AdmissionRefusal ? error.message : undefined;
}
export function requireAdmission(valid: unknown, reason: string): asserts valid {
  if (!valid) throw new AdmissionRefusal(reason);
}
export function ensure(valid: unknown, reason: string): asserts valid {
  if (!valid) throw new Error(reason);
}
export function parse<T extends v.GenericSchema>(schema: T, data: unknown): v.InferOutput<T> {
  const value = v.safeParse(schema, data, { abortEarly: true });
  ensure(value.success, "Invalid report fields. Check the kind, required fields and types.");
  return value.output;
}
export function parseStart(data: unknown) {
  return parse(start, data);
}

const shared = v.strictObject({
  protection: v.literal("version-cas"),
  version: marker,
  receipt: marker,
  operation: text,
  after_version: v.optional(text),
});
const change = v.strictObject({
  record: text,
  designation: v.picklist(["user", "rule"]),
  button: text,
  control_role: v.optional(v.pipe(text, v.regex(/^[a-z]+$/))),
  effects: v.array(v.picklist(["save", "create", "edit", "delete", "command", "send"])),
  after: text,
  cleanup: v.picklist(["restore", "none", "manual"]),
  restore: v.optional(text),
  shared: v.optional(shared),
  dialog: v.optional(text),
  ownership: v.optional(
    v.variant("kind", [
      v.strictObject({ kind: v.literal("create"), identity: text, version: text, receipt: marker }),
      v.strictObject({
        kind: v.literal("cleanup"),
        protection: v.literal("version-cas"),
        version: marker,
        receipt: marker,
      }),
    ]),
  ),
});
const live = v.strictObject({
  route: text,
  account: marker,
  context: v.optional(v.record(text, marker)),
  role: marker,
  ready: marker,
  identity: v.nullish(marker),
  state: v.nullish(marker),
  frame_origin: blank,
  flags: v.optional(v.array(marker), () => []),
  settings: v.optional(v.array(marker), () => []),
  comparison: v.nullish(v.pipe(v.array(marker), v.minLength(1), v.maxLength(10))),
  prepare: v.nullish(change),
  release: v.nullish(marker),
});
const general = v.strictObject({ application: text, role: text, build: text, prerequisites: array });
const refresh = v.strictObject({ kind: v.literal("refresh-jira"), jira: v.nullish(jira) });
const recheck = v.strictObject({
  source: v.picklist(["visible", "user"]),
  observed_ms: num,
  conditions: text,
  live: v.nullish(live),
});
const rollout = v.strictObject({
  kind: v.literal("deployment"),
  reason: v.picklist(["start", "change", "resume"]),
  components: v.array(deployment),
  checked: v.optional(v.record(text, recheck), () => ({})),
  environment: blank,
  build: blank,
  since: zero,
  at: zero,
  unrecorded: dict,
});
const series = v.strictObject({
  frequency: text,
  trigger: text,
  impact: text,
  independence: text,
  threshold: v.pipe(positive, v.maxValue(100)),
  samples: v.optional(v.pipe(v.array(text), v.maxLength(100))),
  rationale: text,
  generation: marker,
  revision: text,
  target: text,
  value: text,
  visual: v.optional(v.boolean(), true),
});
const resume = v.strictObject({
  path: text,
  needs_record: flag,
  steps: v.optional(
    v.pipe(
      v.array(
        v.strictObject({
          op: v.picklist(["click", "hover", "fill", "select", "press", "wait", "check"]),
          target: text,
          value: v.optional(text),
        }),
      ),
      v.maxLength(20),
    ),
    () => [],
  ),
});
const key = { case: text, attempt: positive };
const decision = v.strictObject({
  kind: v.literal("decision"),
  ...key,
  note: text,
  confirmed_intent: v.nullish(v.picklist(["CHECK BEHAVIOR", "REPRODUCE", "VERIFY FIX"])),
  deployment_fix: blank,
  expected: blank,
  source: blank,
  authorized: flag,
  verified: flag,
  rule: v.optional(
    v.picklist([
      "Current",
      "Ticket + Code",
      "Stale Case",
      "Gap",
      "Suggestion",
      "Prerequisite",
      "Preparation",
    ]),
    "Gap",
  ),
  revision: blank,
  checkpoint: blank,
  conditions: blank,
  general: v.nullish(general),
  deployment: v.nullish(deployment),
  live: v.nullish(live),
  intermittent: v.nullish(series),
  offset: zero,
  resume: v.optional(resume),
});
const confirmation = v.strictObject({
  revision: text,
  checkpoint: text,
  conditions: text,
  expected: text,
  build: blank,
});
const assessment = v.strictObject({
  kind: v.literal("assessment"),
  ...key,
  batch: text,
  actual: text,
  conclusion: v.picklist(["match", "contradiction", "uncertain"]),
  decisive: v.boolean(),
  explanation: blank,
  confirmation: v.nullish(confirmation),
  finding: blank,
  match_basis: blank,
  relevance: v.optional(v.picklist(["in_scope", "unrelated", "unknown"]), "in_scope"),
  incidentals: list,
  exclusion: blank,
  cause: blank,
  independent_evidence: blank,
  viewed: v.optional(v.boolean()),
  general: v.nullish(general),
});
const visitId = v.union([positive, v.pipe(text, v.regex(/^[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}$/))]);
const visit = v.strictObject({
  live,
  number: visitId,
  selector: text,
  example: visitId,
  frame: blank,
  generation: zero,
});
const nav = v.strictObject({
  path: text,
  op: v.picklist(["click", "fill", "select", "press"]),
  target: text,
  code: v.optional(v.strictObject({ file: text, line: positive, text })),
});
const boundCheck = v.strictObject({ ...key, expected: text, digest: text });
const batch = v.strictObject({
  kind: v.literal("batch"),
  ...key,
  revision: text,
  record: text,
  batch: blank,
  build: blank,
  graphql_required: flag,
  visit: v.nullish(visit),
  checks: v.optional(v.array(boundCheck), () => []),
  environment: blank,
  snapshot_id: blank,
  turn: blank,
  row: blank,
  frame: blank,
  grants: dict,
  components: dict,
  revision_source: v.nullish(v.picklist(["observed", "history", "user", "declared", "unknown", "config"])),
  revision_unconfigured: flag,
  navigation: v.nullish(nav),
  verify_api: flag,
  scan: flag,
  stability: v.optional(v.literal(true)),
});
const began = v.strictObject({ kind: v.literal("began"), binding: batch, at: num, ops: array });
const summary = v.record(text, num);
const fingerprint = v.optional(v.pipe(text, v.regex(/^[a-f0-9]{64}$/)));
const observation = v.strictObject({
  kind: v.literal("observation"),
  ownership: v.optional(
    v.strictObject({
      record_id: text,
      version: text,
      operation: text,
      kind: v.picklist(["create", "cleanup"]),
    }),
  ),
  record_match: v.optional(v.boolean()),
  journey: v.optional(v.pipe(v.array(journeyStep), v.maxLength(20))),
  began,
  duration_ms: num,
  completed: num,
  route: v.nullable(text),
  counts: v.nullable(summary),
  screenshot: v.nullable(text),
  diff_path: v.optional(text),
  changed_pixels: v.optional(num),
  total_pixels: v.optional(positive),
  changed_bbox: v.nullish(v.strictObject({ x: num, y: num, width: positive, height: positive })),
  screenshot_sha256: fingerprint,
  image_gap: v.optional(v.literal(true)),
  before_sha256: fingerprint,
  after_sha256: fingerprint,
  diff_sha256: fingerprint,
  dimension_mismatch: v.optional(v.literal(true)),
  visual_gap: v.optional(v.literal(true)),
  error: v.nullable(text),
  errors_observed: list,
  live_checked: flag,
  setting_result: v.optional(v.array(marker), () => []),
  last_clean: v.nullish(marker),
  generation: zero,
  sample_id: v.optional(text),
  diagnostics: v.optional(v.array(v.record(text, v.union([text, v.number()]))), () => []),
  dropped: zero,
  raw_console: flag,
  scan: v.nullish(savedScan),
  stability: v.optional(stabilityResult),
  api: v.nullish(v.strictObject({ status: v.nullish(num), gap: blank })),
  dialogs: v.optional(array),
  tabs: v.optional(array),
  covered: v.optional(v.picklist(["frame", "proof"])),
  stop_screenshot: v.optional(text),
});
const fault = v.strictObject({
  kind: v.literal("fault"),
  ...key,
  category: v.picklist(["automation", "environment", "unknown", "safety", "independent"]),
  cause: text,
  basis: text,
  independent_evidence: blank,
});
const review = v.strictObject({
  kind: v.literal("review"),
  resolved: list,
  acknowledged: list,
  evidence: blank,
  counts: v.optional(summary, () => ({})),
  reset_id: blank,
  item: blank,
  source: v.optional(v.picklist(["", "user", "rule", "observation", "correction"]), ""),
  reference: blank,
  after: zero,
});
const session = v.strictObject({
  kind: v.literal("session"),
  at: num,
  route: v.nullable(text),
  matched: array,
  missing: array,
  labels: dict,
  error: v.nullable(text),
  auth_expired: v.optional(v.literal(true)),
  ...v.pick(observation, [
    "counts",
    "errors_observed",
    "diagnostics",
    "dropped",
    "raw_console",
    "dialogs",
    "tabs",
    "stop_screenshot",
  ]).entries,
});
const finish = v.strictObject({ kind: v.literal("finish"), imported: flag, active: flag });
const all = v.variant("kind", [
  start,
  decision,
  batch,
  began,
  observation,
  assessment,
  review,
  fault,
  rollout,
  refresh,
  session,
  finish,
]);
export function decode(data: unknown) {
  return parse(all, data);
}
export type Entry = v.InferOutput<typeof all>;
export function sampleId(plan: NonNullable<Decision["intermittent"]>, index: number) {
  return plan.samples?.[index] ?? String(Number(plan.generation[1]) + index);
}
export type Decision = v.InferOutput<typeof decision>;
export type Batch = v.InferOutput<typeof batch>;
export type Began = v.InferOutput<typeof began>;
export type Session = v.InferOutput<typeof session>;
export type Observation = v.InferOutput<typeof observation>;
export type Assessment = v.InferOutput<typeof assessment>;
export type Rollout = v.InferOutput<typeof rollout>;
export type Review = v.InferOutput<typeof review>;
export type Fault = v.InferOutput<typeof fault>;
export type Live = v.InferOutput<typeof live>;
