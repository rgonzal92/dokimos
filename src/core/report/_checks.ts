import { hash } from "node:crypto";
import * as v from "valibot";
import type { act } from "../models.ts";
import { request } from "./_admission.ts";
import { checkCase } from "./_evidence.ts";
import { hasCounts } from "./_grade.ts";
import { reviews } from "./_outcomes.ts";
import { activity, type State, selected } from "./_state.ts";
import {
  AdmissionStop,
  type Batch,
  type Decision,
  type Entry,
  ensure,
  parse,
  requireAdmission,
  sampleId,
} from "./_types.ts";

const text = v.string();
const choice = v.strictObject({
  case: text,
  attempt: v.number(),
  expected: text,
  target: text,
  value: text,
  authorized: v.optional(v.literal(true)),
  independent: v.optional(v.literal(true)),
});
const checks = v.strictObject({
  kind: v.literal("checks"),
  batch: v.record(text, v.unknown()),
  items: v.array(choice),
});
const digest = (target: string, value: string, row: string) =>
  hash("sha256", JSON.stringify([target, value, row]));
export function inputs(data: unknown) {
  if (!data || typeof data !== "object" || !("kind" in data) || data.kind !== "checks") return request(data);
  const { batch, items } = parse(checks, data),
    e = request({ ...batch, kind: "batch" })[0];
  requireAdmission(
    e?.kind === "batch" && !batch.kind && !e.visit && items.length >= 2 && items.length <= 20,
    "Group 2 to 20 independent checks.",
  );
  e.checks = items.map(({ target, value, expected, ...item }) => {
    requireAdmission(target && value, "Bind a complete independent check.");
    return { case: item.case, attempt: item.attempt, expected, digest: digest(target, value, e.row) };
  });
  return [e];
}
export function verifyChecks(b: Batch, cmd: v.InferOutput<typeof act>) {
  requireAdmission(
    cmd.steps.length === b.checks.length && !cmd.burst && cmd.screenshot && cmd.snapshot_id === b.snapshot_id,
    "Check the selected row in order with a screenshot.",
  );
  for (const [i, step] of cmd.steps.entries())
    requireAdmission(
      step.op === "check" &&
        step.target &&
        step.value &&
        !step.save_as &&
        step.scope === b.row &&
        b.checks[i]?.digest === digest(step.target, step.value, b.row),
      "Match each authorized check exactly.",
    );
}
function eligible(d: Decision, b: Batch) {
  const first = b.checks[0];
  const { prepare: change } = d.live ?? {};
  return (
    first?.case === d.case &&
    first.attempt === d.attempt &&
    first.expected === d.expected &&
    d.rule === "Current" &&
    !!d.source.trim() &&
    !d.general &&
    !d.confirmed_intent &&
    !d.intermittent &&
    !d.deployment &&
    !d.deployment_fix &&
    d.live?.identity &&
    d.live.release?.[1] === b.revision &&
    !change &&
    (!d.checkpoint || d.checkpoint === d.expected) &&
    b.row
  );
}
function clean(s: State, b: Batch) {
  const ids = new Set(b.checks.map((i) => i.case));
  const issues = reviews(s, () => false);
  if (
    issues.unresolved.some(([key]) => {
      const id = s.start.requirements[key] ?? s.start.observations[key];
      return !id || ids.has(id);
    })
  )
    return false;
  for (const claim of s.claims.values()) {
    if (!ids.has(claim.binding.case) && claim.binding.record !== b.record) continue;
    const o = s.observed.get(claim.binding.batch);
    if (!o || o.error || activity(o).length || o.errors_observed.length) return false;
  }
  return !s.events.some((e) => e.kind === "fault" && e.category === "safety");
}
export function group(s: State, d: Decision, b: Batch, opening = true) {
  if (!b.checks.length) return;
  const hunt = s.start.command === "bug-hunt";
  if (hunt && s.current?.claims.some(({ binding }) => binding.checks.length))
    throw new AdmissionStop("This group already started. Check report RUN. Never replay.");
  requireAdmission(
    eligible(d, b) && (!opening || clean(s, b)),
    "Use independent checks on one verified row with no open decisions.",
  );
  const seen = new Set<string>(),
    steps = new Set<string>(),
    base = selected(s.start, d.case);
  for (const item of b.checks) {
    const c = selected(s.start, item.case);
    if (hunt && c !== base) checkCase(c, d);
    const prior = s.attempts.get(item.case)?.filter((a) => a.decision !== d) ?? [];
    requireAdmission(
      !seen.has(item.case) &&
        !steps.has(item.digest) &&
        c.intent === "CHECK BEHAVIOR" &&
        c.protected &&
        !c.transition &&
        !c.dependencies.length &&
        !c.shared.length &&
        c.criteria.length === 1 &&
        c.criteria[0] === item.expected &&
        c.pages.length === 1 &&
        c.pages[0] === d.live?.route &&
        JSON.stringify(c.prerequisites) === JSON.stringify(base.prerequisites) &&
        prior.every((a) => a.decision.rule === "Prerequisite") &&
        item.attempt === (prior.at(-1)?.decision.attempt ?? 0) + 1,
      "Require distinct checks with common prerequisites.",
    );
    seen.add(item.case);
    steps.add(item.digest);
  }
}
export function continuation(s: State, id: string) {
  const o = s.recent,
    d = s.current?.decision;
  ensure(
    d && o?.kind === "observation" && o.began.binding.batch === id,
    "Check the latest observation. Never replay.",
  );
  const old = o.began.binding;
  if (!o.live_checked || !hasCounts(o) || o.errors_observed.length || activity(o).length || !o.screenshot)
    return;
  const next = { ...old, checks: old.checks.slice(1) };
  const item = next.checks[0];
  const plan = d.intermittent;
  let decision: Decision;
  if (plan) {
    if (
      o.error ||
      d.offset + 1 >= plan.threshold ||
      (o.sample_id ?? String(o.generation)) !== sampleId(plan, d.offset)
    )
      return;
    decision = { ...d, attempt: d.attempt + 1, offset: d.offset + 1 };
  } else if (item && (!o.error || o.error === "check_failed")) {
    decision = {
      ...d,
      case: item.case,
      attempt: item.attempt,
      expected: item.expected,
      checkpoint: d.checkpoint ? item.expected : "",
    };
  } else return;
  return [
    decision,
    { ...next, case: decision.case, attempt: decision.attempt },
  ] as const satisfies readonly Entry[];
}
