import { isDeepStrictEqual } from "node:util";
import { knownId } from "../config.ts";
import { uniqueClaim } from "../jira-claims.ts";
import { interaction, snapshotId } from "../operations.ts";
import { isPrivate, printable } from "../sanitize.ts";
import type { ReadImage } from "./_grade.ts";
import { outcome } from "./_outcomes.ts";
import {
  type Attempt,
  active,
  exact,
  isRead,
  recovery,
  type State,
  same,
  selected,
  stops,
} from "./_state.ts";
import {
  type Assessment,
  type Batch,
  type Case,
  type Decision,
  decode,
  type Entry,
  ensure,
  type Fault,
  type Live,
  type Ticket,
} from "./_types.ts";

const supplied: Record<string, string> = {
  start: "started_ms scoped versions unrecorded configured_revision jira plan_link",
  batch: "batch build turn checks environment components grants revision_unconfigured",
  decision: "offset",
  assessment: "require_same_record",
  deployment: "environment build since at unrecorded",
  "refresh-jira": "jira",
  fault: "",
  review: "",
};
function fields(data: unknown) {
  ensure(!!data && typeof data === "object" && !Array.isArray(data), "Use one report record with a kind.");
  const o = data as Record<string, unknown>;
  const field = o.kind;
  ensure(
    typeof field === "string" && Object.hasOwn(supplied, field),
    "Invalid kind. Browser evidence is recorded only by Dokimos.",
  );
  for (const key of supplied[field]?.split(" ") ?? [])
    ensure(!Object.hasOwn(o, key), "Omit fields supplied by Dokimos.");
  if (o.confirmation && typeof o.confirmation === "object")
    ensure(!Object.hasOwn(o.confirmation, "build"), "Omit confirmation.build.");
  if (o.visit && typeof o.visit === "object")
    ensure(!Object.hasOwn(o.visit, "generation"), "Omit visit.generation.");
  if (o.deployment && typeof o.deployment === "object")
    ensure(!Object.hasOwn(o.deployment, "links"), "Omit deployment links.");
  return decode(o);
}
export function request(data: unknown) {
  if (!Array.isArray(data)) return [fields(data)];
  const group = data.map(fields);
  ensure(
    (group.length === 2 && group[0]?.kind === "decision" && group[1]?.kind === "batch") ||
      (group.length >= 2 && group.every((e) => e.kind === "review" && e.source !== "correction")),
    "Group one decision with its first batch or multiple ordinary reviews.",
  );
  return group;
}
export function approvedClaim(
  ticket: Ticket,
  key: string,
  criteria: string[],
  expected: string,
  source: string,
) {
  if (
    !ticket.site ||
    criteria.length !== 1 ||
    criteria[0] !== expected ||
    !source.startsWith(`jira ${ticket.site} ${key} `)
  )
    return false;
  const claim = uniqueClaim(ticket, expected);
  return claim?.status === "Approved" && claim.source === source;
}
export function checkAuthority(s: State, c: Case, d: Decision, general: boolean) {
  if (d.rule === "Ticket + Code" || d.source.startsWith("Ticket + Code")) {
    return (
      d.rule === "Ticket + Code" &&
      !d.general &&
      !d.live &&
      !c.protected &&
      c.criteria.length === 1 &&
      c.criteria[0] === d.expected &&
      isDeepStrictEqual(s.jira?.inferred[c.id], [d.expected, d.source])
    );
  }
  if (/\bjira\b/i.test(d.source)) {
    const ticket = s.jira;
    return (
      !!ticket?.site &&
      d.rule === "Current" &&
      !d.general &&
      (c.intent !== "UNCONFIRMED" || !!d.confirmed_intent) &&
      approvedClaim(ticket, s.start.ticket, c.criteria, d.expected, d.source)
    );
  }
  return !d.general || (d.rule === "Current" && general);
}
function prerequisites(live: Live) {
  const { prepare: change } = live;
  const markers = [
    live.account,
    live.role,
    live.agency,
    live.ready,
    ...live.flags,
    ...live.settings,
    ...(live.comparison ?? []),
  ];
  if (live.identity) markers.push(live.identity);
  if (live.state) markers.push(live.state);
  if (live.release) markers.push(live.release);
  ensure(
    !!live.identity === !!live.state && (!change || live.identity),
    "Confirm both record identity and state.",
  );
  ensure(
    new Set(markers.map((m) => m[0])).size === markers.length &&
      markers.every(
        ([k, v]) => /^[#.]?[a-zA-Z_][\w-]{0,79}$/.test(k) && v.length <= 80 && printable(v) && !isPrivate(v),
      ),
    "Use distinct, safe live markers.",
  );
}
function validateSeries(plan: NonNullable<Decision["intermittent"]>) {
  ensure(
    /^[1-9]\d{0,5}$/.test(plan.generation[1]) &&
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
    ensure(
      !prior || ["Prerequisite", "Gap", "Stale Case", "Preparation"].includes(d.rule),
      "Keep intermittent settings across attempts.",
    );
    return;
  }
  ensure(
    d.live &&
      c.pages.includes(d.live.route) &&
      !c.transition &&
      !d.general &&
      ["VERIFY FIX", "REPRODUCE"].includes(d.confirmed_intent ?? c.intent) &&
      d.rule === "Current" &&
      d.checkpoint &&
      d.conditions &&
      knownId(d.revision),
    "Check intermittent intent, route, revision and conditions.",
  );
  validateSeries(plan);
  if (prior)
    ensure(
      isDeepStrictEqual(plan, { ...prior, generation: [prior.generation[0], plan.generation[1]] }),
      "Keep the original intermittent sampling plan.",
    );
  for (const o of s.observed.values())
    if (o.began.binding.case === c.id && o.began.binding.revision === d.revision)
      ensure(o.generation < Number(plan.generation[1]), "Use a fresh independent generation.");
}
function decide(s: State, c: Case, d: Decision) {
  ensure(
    printable(d.note) && d.attempt > (s.attempts.get(c.id)?.at(-1)?.decision.attempt ?? 0),
    "Provide decision.note and use a higher attempt.",
  );
  const { prepare: change } = d.live ?? {};
  ensure(
    (d.rule === "Preparation") === !!change && (!change || change.after === d.expected),
    "Match the preparation and the expected change.",
  );
  if (d.live) prerequisites(d.live);
  sampling(s, c, d);
}
function single(d: Decision, b: Batch, label: string) {
  ensure(
    d.rule === "Current" &&
      ["User", "User this run"].includes(d.source) &&
      !d.general &&
      d.expected.split("\n").includes(label) &&
      (!d.revision || d.revision === b.revision),
    "Confirm this exact expectation with the user.",
  );
}
function stability(d: Decision, b: Batch) {
  ensure(
    d.rule === "Current" && d.general && ["Render", "Interact"].includes(d.expected),
    "Stability requires a reviewed General QA Render or Interact expectation.",
  );
  ensure(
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
  if (api)
    ensure(
      api.requires === "status" && api.status >= 200 && api.status < 300,
      "API Gap. Body values and independent reads remain unverified.",
    );
  if (b.scan || b.verify_api)
    ensure(
      b.scan !== b.verify_api &&
        snapshotId.test(b.snapshot_id) &&
        !b.checks.length &&
        !b.visit &&
        !d.intermittent &&
        !b.navigation,
      "Use one current Snapshot for a passive check.",
    );
  if (b.verify_api) {
    ensure(api, "Declare the API expectation first.");
    single(d, b, `API ${api.method} ${api.path} ${api.status}`);
  }
  if (b.scan) {
    ensure(
      scan && !["Preparation", "Prerequisite"].includes(d.rule),
      "Declare an accessibility check first.",
    );
    if (scan.required)
      single(
        d,
        b,
        `Accessibility ${scan.required} in ${[...scan.frames, scan.region || "document"].join(" > ")}`,
      );
  }
}
function liveBinding(c: Case, d: Decision, b: Batch) {
  if (!d.live) {
    ensure(
      !b.row &&
        !b.frame &&
        (!b.snapshot_id || b.scan || b.verify_api || b.stability) &&
        (!c.protected || d.rule === "Prerequisite"),
      "Verify live prerequisites for this case.",
    );
    return;
  }
  const id = b.snapshot_id;
  ensure(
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
  ensure(!s.ids.has(b.batch), "Use a fresh batch ID.");
  ensure(!d.intermittent || s.recent === d, "Use an intermittent batch immediately after its decision.");
  ensure(
    !["Gap", "Stale Case"].includes(d.rule) &&
      d.authorized &&
      (d.verified || d.rule === "Prerequisite") &&
      d.expected.trim() &&
      d.source.trim(),
    "Verify the expectation, source, prerequisites and authority before requesting a batch.",
  );
  ensure(!c.blocked || d.rule === "Prerequisite", "The case is blocked.");
  if (d.rule === "Suggestion")
    ensure(
      d.conditions && d.checkpoint && d.revision === b.revision,
      "Verify conditions, checkpoint and revision for a suggestion.",
    );
  if (b.navigation)
    ensure(
      ["Ticket + Code", "Suggestion"].includes(d.rule) &&
        !c.protected &&
        !d.live &&
        !b.visit &&
        !b.checks.length,
      "Only bind a fresh navigation to an unprotected read.",
    );
  for (const e of s.events)
    if (e.kind === "batch" && same(e, b)) ensure(e.record === b.record, "Keep one record per attempt.");
  recovery(s, b);
  if (b.stability) stability(d, b);
  special(c, d, b);
  if (b.visit) prerequisites(b.visit.live);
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
  ensure(!["Preparation", "Prerequisite"].includes(current.decision.rule), "Setup cannot earn a verdict.");
  ensure(
    !a.finding || (/^[0-9a-f]{16}$/.test(a.finding) && a.match_basis.trim()),
    "Explain the Finding match.",
  );
  ensure(!a.cause || a.independent_evidence.trim(), "Provide independent evidence for the cause.");
  ensure(a.relevance !== "unrelated" || a.exclusion.trim(), "Explain unrelated activity.");
  if (!isDeepStrictEqual(a.general, current.decision.general)) a.decisive = false;
  a.require_same_record = true;
  a.viewed ??= false;
}
function fault(s: State, f: Fault) {
  const a = s.current;
  ensure(
    a &&
      same(a.decision, f) &&
      !a.assessment &&
      (!a.fault || (s.recent === a.fault && a.fault.category === "unknown")),
    "Classify only the active attempt before assessment.",
  );
  ensure(
    printable(f.basis) && /^[a-z0-9][\w.-]{0,63}$/i.test(f.cause),
    "Use a short fault cause ID with evidence.",
  );
  if (f.category === "automation" || f.category === "environment")
    ensure(
      printable(f.independent_evidence) &&
        f.independent_evidence.trim().toLowerCase() !== f.basis.trim().toLowerCase(),
      "Provide independent evidence or use unknown.",
    );
}
function supportedResult(s: State, a: Attempt, read: ReadImage) {
  if (!a.assessment || !same(a.assessment, a.decision)) return false;
  if (["Prerequisite", "Preparation"].includes(a.decision.rule)) return false;
  let end = s.events.indexOf(a.assessment) + 1;
  if (!end) return false;
  while (end < s.events.length) {
    const e = s.events[end];
    if (e?.kind !== "review" || e.source === "correction") break;
    end++;
  }
  const prefix = active(s.events.slice(0, end), s.run);
  const { attempts, assessed } = outcome(prefix, a.decision.case, read);
  const attempt = attempts.at(-1);
  if (attempt?.decision !== a.decision) return false;
  const result = assessed.get(attempt);
  return result === "PASS" || result === "FAIL";
}
export function admit(s: State, e: Entry, read: ReadImage = () => false) {
  ensure(!s.closed, "Run is closed. Never replay.");
  if (e.kind === "fault") return fault(s, e);
  const checked = new Map<Attempt, boolean>();
  const reset = (a: Attempt) => {
    if (!checked.has(a)) checked.set(a, supportedResult(s, a, read));
    return checked.get(a) === true;
  };
  if (!("case" in e)) return stops(s, reset);
  const c = selected(s.start, e.case);
  stops(s, reset, c);
  if (e.kind === "decision") decide(s, c, e);
  if (e.kind === "batch") issue(s, c, e);
  if (e.kind === "assessment") assess(s, c, e);
}
function oneMeasurement(d: Decision, ops: string[]) {
  const [op] = ops;
  const interact = d.expected === "Interact" && interaction(op ?? "");
  ensure(
    ops.length === 1 && (op === "check" || op === "wait" || interact),
    "Use one stability check or wait, or one Interact action.",
  );
}

export function actions(s: State, b: Batch, ops: string[], accepting = false) {
  const d = exact(s, b).decision;
  ensure(
    !accepting || d.rule === "Current" || d.rule === "Preparation",
    "This rule allows no accepted dialog. Use a Current decision with approval for its effect.",
  );
  ensure(ops.length > 0 && ops.length <= 20, "Supply 1 to 20 operations.");
  if (b.verify_api || d.rule === "Preparation")
    ensure(ops.length === 1 && ops[0] === "click", "Use one approved click.");
  if (b.stability) oneMeasurement(d, ops);
  if (b.scan || d.intermittent) ensure(ops.length === 1 && ops[0] === "check", "Use one UI Check.");
  if (d.live)
    ensure(
      ops.slice(0, -1).every((op) => op === "check") && ["check", "click"].includes(ops.at(-1) ?? ""),
      "Bound record checks allow only checks followed by one check or click.",
    );
  if (isRead(ops) && !b.navigation) return;
  ensure(!recovery(s, b), "Use a read-only attempt after an interrupted read.");
  if (!b.navigation)
    ensure(!["Suggestion", "Ticket + Code", "Prerequisite"].includes(d.rule), "Read-only action required.");
  const saved = d.general && d.expected === "Persist";
  if (saved) ensure(ops.length === 1 && ops[0] === "click", "Allow only one Save click.");
  writes(s, b, !!saved);
}
function writes(s: State, b: Batch, saved: boolean) {
  let changed = false;
  for (const e of s.events.toReversed()) {
    if (e.kind === "deployment") changed = true;
    if (e.kind !== "began") continue;
    const prior = e.binding,
      o = s.observed.get(prior.batch);
    if (o?.error === "preflight") continue;
    const sent = o?.error === "halted" ? e.ops.slice(0, o.completed) : e.ops;
    if (saved && prior.case === b.case)
      ensure(!sent.includes("click"), "A save may already have run. Never replay.");
    if (prior.record !== b.record && prior.case !== b.case) continue;
    if (changed || prior.revision !== b.revision)
      ensure(
        isRead(sent) &&
          !(
            prior.case === b.case && s.events.some((x) => x.kind === "assessment" && x.batch === prior.batch)
          ),
        "A deployment changed. Never replay a write.",
      );
  }
}
