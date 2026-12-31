import { isDeepStrictEqual } from "node:util";
import { scanExpectation } from "../accessibility.ts";
import { knownId, safeMarkerSelector } from "../config.ts";
import { apiExpectation } from "../endpoints.ts";
import { interaction, snapshotId } from "../operations.ts";
import { mask, printable } from "../sanitize.ts";
import { checkDecision, confirmedExpectation, passiveBatch } from "./_evidence.ts";
import { checkFaults, exact, isRead, isSetup, recovery, type State, same, selected } from "./_state.ts";
import {
  AdmissionStop,
  type Assessment,
  type Batch,
  type Case,
  type Decision,
  decode,
  type Entry,
  ensure,
  type Fault,
  type Live,
  requireAdmission,
  sampleId,
} from "./_types.ts";

const supplied: Record<string, string> = {
  start: "started_ms scoped evidence_version versions unrecorded configured_revision jira plan_link",
  batch: "batch build turn checks environment components grants revision_unconfigured",
  decision: "offset",
  assessment: "",
  deployment: "environment build since at unrecorded",
  "refresh-jira": "jira",
  fault: "",
  review: "",
};
function fields(data: unknown) {
  requireAdmission(
    !!data && typeof data === "object" && !Array.isArray(data),
    "Use one report record with a kind.",
  );
  const o = data as Record<string, unknown>;
  const field = o.kind;
  requireAdmission(
    typeof field === "string" && Object.hasOwn(supplied, field),
    "Invalid kind. Browser evidence is recorded only by Dokimos.",
  );
  for (const key of supplied[field]?.split(" ") ?? [])
    requireAdmission(!Object.hasOwn(o, key), "Omit fields supplied by Dokimos.");
  requireAdmission(
    !o.general &&
      o.rule !== "Ticket + Code" &&
      !(o.navigation && typeof o.navigation === "object" && "code" in o.navigation),
    "Historical evidence cannot authorize a new action.",
  );
  if (o.confirmation && typeof o.confirmation === "object")
    requireAdmission(!Object.hasOwn(o.confirmation, "build"), "Omit confirmation.build.");
  if (o.visit && typeof o.visit === "object")
    requireAdmission(!Object.hasOwn(o.visit, "generation"), "Omit visit.generation.");
  if (o.deployment && typeof o.deployment === "object")
    requireAdmission(!Object.hasOwn(o.deployment, "links"), "Omit deployment links.");
  try {
    return decode(o);
  } catch (error) {
    requireAdmission(
      false,
      error instanceof Error
        ? error.message
        : "Invalid report fields. Check the kind, required fields and types.",
    );
  }
}
export function request(data: unknown) {
  if (!Array.isArray(data)) return [fields(data)];
  const group = data.map(fields);
  requireAdmission(
    (group.length === 2 && group[0]?.kind === "decision" && group[1]?.kind === "batch") ||
      (group.length >= 2 && group.every((e) => e.kind === "review" && e.source !== "correction")),
    "Group one decision with its first batch or multiple ordinary reviews.",
  );
  return group;
}
function prerequisites(live: Live) {
  const { prepare: change } = live;
  const markers = [
    live.account,
    live.role,
    ...Object.values(live.context ?? {}),
    live.ready,
    ...live.flags,
    ...live.settings,
    ...(live.comparison ?? []),
  ];
  if (live.identity) markers.push(live.identity);
  if (live.state) markers.push(live.state);
  if (live.release) markers.push(live.release);
  requireAdmission(
    !!live.identity === !!live.state && (!change || live.identity),
    "Confirm both record identity and state.",
  );
  requireAdmission(
    new Set(markers.map((m) => m[0])).size === markers.length &&
      markers.every(
        ([k, v]) => safeMarkerSelector.test(k) && v.length <= 80 && printable(v) && mask(v) === v,
      ),
    "Use distinct, safe live markers.",
  );
}
function validateSeries(plan: NonNullable<Decision["intermittent"]>) {
  requireAdmission(
    (plan.samples
      ? plan.samples.length === plan.threshold &&
        plan.samples[0] === plan.generation[1] &&
        new Set(plan.samples).size === plan.threshold &&
        plan.samples.every((id) => /^[\p{L}\p{N}_-]{1,80}$/u.test(id))
      : /^[1-9]\d{0,5}$/.test(plan.generation[1])) &&
      [
        plan.target,
        plan.value,
        plan.frequency,
        plan.trigger,
        plan.impact,
        plan.independence,
        plan.rationale,
      ].every(printable),
    "Use an independent generation and complete intermittent details.",
  );
}
function sampling(s: State, c: Case, d: Decision) {
  const plan = d.intermittent;
  const prior = s.attempts.get(c.id)?.findLast((a) => a.decision.intermittent)?.decision.intermittent;
  if (!plan) {
    requireAdmission(
      !prior || isSetup(d) || ["Gap", "Stale Case"].includes(d.rule),
      "Keep intermittent settings across attempts.",
    );
    return;
  }
  requireAdmission(
    d.live &&
      c.pages.includes(d.live.route) &&
      !c.transition &&
      d.rule === "Current" &&
      d.checkpoint &&
      d.conditions &&
      knownId(d.revision),
    "Check intermittent intent, route, revision and conditions.",
  );
  validateSeries(plan);
  const ids = new Set(Array.from({ length: plan.threshold }, (_, i) => sampleId(plan, i)));
  if (prior)
    requireAdmission(
      isDeepStrictEqual(plan, {
        ...prior,
        ...(plan.samples ? { samples: plan.samples } : {}),
        generation: [prior.generation[0], plan.generation[1]],
      }),
      "Keep the original intermittent sampling plan.",
    );
  for (const o of s.observed.values())
    if (o.began.binding.case === c.id && o.began.binding.revision === d.revision)
      requireAdmission(!ids.has(o.sample_id ?? String(o.generation)), "Use a fresh independent generation.");
}
function decide(s: State, c: Case, d: Decision) {
  requireAdmission(
    printable(d.note) && d.attempt > (s.attempts.get(c.id)?.at(-1)?.decision.attempt ?? 0),
    "Provide decision.note and use a higher attempt.",
  );
  const { prepare: change } = d.live ?? {};
  requireAdmission(
    (d.rule === "Preparation") === !!change && (!change || change.after === d.expected),
    "Match the preparation and the expected change.",
  );
  if (d.live) prerequisites(d.live);
  sampling(s, c, d);
}
function single(c: Case, d: Decision, b: Batch, label: string) {
  requireAdmission(confirmedExpectation(c, d, b, label), "Confirm this exact expectation with the user.");
}
function stability(d: Decision, b: Batch) {
  requireAdmission(
    d.rule === "Current" || d.rule === "Suggestion",
    "Stability requires a Current or Suggestion check.",
  );
  requireAdmission(
    !b.visit &&
      !b.navigation &&
      !d.intermittent &&
      !b.scan &&
      !b.verify_api &&
      !b.checks.length &&
      (!b.snapshot_id || snapshotId.test(b.snapshot_id)),
    "Request stability alone on the current Page.",
  );
}

function special(c: Case, d: Decision, b: Batch) {
  const { api, accessibility: scan } = c;
  if (b.scan || b.verify_api)
    requireAdmission(passiveBatch(d, b), "Use one current Snapshot for a passive check.");
  if (b.verify_api) {
    requireAdmission(api, "Declare the API expectation first.");
    single(c, d, b, apiExpectation(api));
  }
  if (b.scan) {
    requireAdmission(scan && !isSetup(d), "Declare an accessibility check first.");
    if (scan.required) single(c, d, b, scanExpectation(scan));
  }
}
function liveBinding(c: Case, d: Decision, b: Batch) {
  if (!d.live) {
    requireAdmission(!c.protected || d.rule === "Prerequisite", "Protected case needs live markers.");
    requireAdmission(
      !b.row && !b.frame && (!b.snapshot_id || b.scan || b.verify_api || b.stability),
      "Verify live prerequisites for this case.",
    );
    return;
  }
  const id = b.snapshot_id;
  requireAdmission(
    snapshotId.test(id) &&
      !!d.live.identity === !!b.row &&
      !!d.live.frame_origin === !!b.frame &&
      (!b.frame || new RegExp(`^${id}:f[0-9]+$`).test(b.frame)) &&
      (!b.row || new RegExp(`^${b.frame || `${id}:`}e[0-9]+$`).test(b.row)),
    "Use a current Snapshot for the verified record and frame.",
  );
}
function issue(s: State, c: Case, b: Batch) {
  const a = exact(s, b),
    d = a.decision;
  checkDecision(s.start, c, d, b);
  requireAdmission(!s.ids.has(b.batch), "Use a fresh batch ID.");
  requireAdmission(
    !d.intermittent || s.recent === d,
    "Use an intermittent batch immediately after its decision.",
  );
  for (const e of s.events)
    if (e.kind === "batch" && same(e, b))
      requireAdmission(e.record === b.record, "Keep one record per attempt.");
  recovery(s, b);
  if (b.stability) stability(d, b);
  special(c, d, b);
  liveBinding(c, d, b);
}
function assess(s: State, c: Case, a: Assessment) {
  const current = s.attempts.get(c.id)?.at(-1);
  const obs = current?.proof.at(-1);
  ensure(
    current &&
      !current.fault &&
      !current.assessment &&
      same(current.decision, a) &&
      obs?.began.binding.batch === a.batch &&
      current.claims.at(-1)?.binding.batch === a.batch,
    "Match the latest observation and attempt. Never replay an action.",
  );
  ensure(!isSetup(current.decision), "Setup cannot earn a verdict.");
  ensure(
    !a.finding || (/^[0-9a-f]{16}$/.test(a.finding) && a.match_basis.trim()),
    "Explain the Finding match.",
  );
  ensure(!a.cause || a.independent_evidence.trim(), "Provide independent evidence for the cause.");
  ensure(a.relevance !== "unrelated" || a.exclusion.trim(), "Explain unrelated activity.");
  a.viewed ??= false;
}
function fault(s: State, f: Fault) {
  const a = s.attempts.get(f.case)?.find((x) => same(x.decision, f));
  const correction = a?.fault?.category === "unknown" && f.category !== "unknown";
  ensure(
    a && !a.assessment && (correction || (a === s.current && !a.fault)),
    "Classify the active attempt or correct an unresolved unknown fault.",
  );
  ensure(
    printable(f.basis) && /^[a-z0-9][\w.-]{0,63}$/i.test(f.cause),
    "Use a short fault cause ID with evidence.",
  );
  if ((correction && a !== s.current) || f.category === "automation" || f.category === "environment")
    ensure(
      printable(f.independent_evidence) &&
        f.independent_evidence.trim().toLowerCase() !== f.basis.trim().toLowerCase(),
      "Provide independent evidence or use unknown.",
    );
}
export function admit(s: State, e: Entry) {
  requireAdmission(!s.closed, "Run is closed. Never replay.");
  if (e.kind === "fault") return fault(s, e);
  if (!("case" in e)) return checkFaults(s);
  const c = selected(s.start, e.case);
  checkFaults(s, c);
  if (e.kind === "decision") decide(s, c, e);
  if (e.kind === "batch") issue(s, c, e);
  if (e.kind === "assessment") assess(s, c, e);
}
function oneMeasurement(ops: string[]) {
  const [op] = ops;
  const interact = interaction(op ?? "");
  requireAdmission(
    ops.length === 1 && (op === "check" || op === "wait" || interact),
    "Use one stability check or wait, or one authorized interaction.",
  );
}

export function actions(s: State, b: Batch, ops: string[], accepting = false) {
  const d = exact(s, b).decision;
  const { prepare: change } = d.live ?? {};
  requireAdmission(
    !accepting || d.rule === "Current" || (d.rule === "Preparation" && !!change?.dialog),
    "This rule allows no accepted dialog. Use a Current decision with approval for its effect.",
  );
  requireAdmission(ops.length > 0 && ops.length <= 20, "Supply 1 to 20 operations.");
  if (b.verify_api || d.rule === "Preparation")
    requireAdmission(ops.length === 1 && ops[0] === "click", "Use one approved click.");
  if (b.stability) oneMeasurement(ops);
  if (b.scan || d.intermittent || (s.start.command === "bug-hunt" && b.checks.length))
    requireAdmission(ops.length === 1 && ops[0] === "check", "Use one UI Check.");
  if (d.live)
    requireAdmission(
      (ops.length === 1 &&
        (["wait", "scroll"].includes(ops[0] ?? "") ||
          (d.rule === "Current" &&
            selected(s.start, b.case).persistence &&
            ["select", "fill", "goto", "reload"].includes(ops[0] ?? "")))) ||
        (ops.slice(0, -1).every((op) => op === "check") && ["check", "click"].includes(ops.at(-1) ?? "")),
      "Use a bound read, one permitted persistence step, or checks ending with a single click.",
    );
  if (isRead(ops) && !b.navigation) return;
  if (recovery(s, b)) throw new AdmissionStop("Use a read-only attempt after an interrupted read.");
  if (!b.navigation)
    requireAdmission(!["Suggestion", "Prerequisite"].includes(d.rule), "Read-only action required.");
  writes(s, b);
}
function writes(s: State, b: Batch) {
  let changed = false;
  for (const e of s.events.toReversed()) {
    if (e.kind === "deployment") changed = true;
    if (e.kind !== "began") continue;
    const prior = e.binding,
      o = s.observed.get(prior.batch);
    if (o?.error === "preflight") continue;
    const sent = o?.error === "halted" ? e.ops.slice(0, o.completed) : e.ops;
    if (prior.record !== b.record && prior.case !== b.case) continue;
    if (changed || prior.revision !== b.revision)
      requireAdmission(
        isRead(sent) &&
          !(
            prior.case === b.case && s.events.some((x) => x.kind === "assessment" && x.batch === prior.batch)
          ),
        "A deployment changed. Never replay a write.",
      );
  }
}
