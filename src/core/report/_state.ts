import { isDeepStrictEqual } from "node:util";
import { pageRoute } from "../endpoints.ts";
import { batchRun } from "./_scope.ts";
import {
  AdmissionStop,
  type Assessment,
  type Batch,
  type Began,
  type Case,
  type Decision,
  type Entry,
  ensure,
  type Fault,
  type Observation,
  type Rollout,
  requireAdmission,
  type Start,
} from "./_types.ts";

export type Attempt = {
  decision: Decision;
  epoch: number;
  proof: Observation[];
  claims: Began[];
  issued: number;
  assessment?: Assessment;
  disordered?: boolean;
  fault?: Fault;
};
type Key = { case: string; attempt: number };
export function same(a: Key, b: Key) {
  return a.case === b.case && a.attempt === b.attempt;
}
export function sameTarget(a: Batch, b: Batch) {
  return (
    a.record === b.record &&
    a.revision === b.revision &&
    a.environment === b.environment &&
    a.build === b.build &&
    isDeepStrictEqual(a.components, b.components)
  );
}
export function isSetup(d: Decision) {
  return d.rule === "Prerequisite" || d.rule === "Preparation";
}
export function isRead(ops: string[]) {
  return ops.every((op) => ["goto", "check", "wait", "scroll"].includes(op));
}
export function isPassive(ops: string[]) {
  return ops.every((op) => ["check", "wait"].includes(op));
}
const uncertain = (o: Observation) =>
  o.error &&
  ![
    "preflight",
    "halted",
    "read_interrupted",
    "auth_read",
    "auth_navigation",
    "wait_timeout",
    "cropped",
    "partial_check_failed",
  ].includes(o.error) &&
  !(o.error === "check_failed" && o.completed + 1 === o.began.ops.length);
function addDecision(
  attempts: Map<string, Attempt[]>,
  d: Decision,
  previous: Attempt | undefined,
  epoch: number,
): Attempt {
  const attempt: Attempt = {
    decision: d,
    epoch,
    proof: d.offset ? Array.from(previous?.proof ?? []) : [],
    claims: [],
    issued: d.offset ? (previous?.issued ?? 0) : 0,
  };
  const opened = attempts.get(d.case) ?? [];
  opened.push(attempt);
  attempts.set(d.case, opened);
  return attempt;
}
function initial(events: Entry[], run: string) {
  const start = events[0];
  ensure(start?.kind === "start", "Start a Run Report first.");
  return {
    run,
    events,
    start,
    attempts: new Map<string, Attempt[]>(),
    claims: new Map<string, Began>(),
    observed: new Map<string, Observation>(),
    deployments: [] as Rollout[],
    ids: new Set<string>(),
    jira: start.jira,
    closed: false,
  };
}
export type State = ReturnType<typeof initial> & { current?: Attempt; recent?: Entry; last?: Entry };
function advance(s: State, e: Entry) {
  s.last = e;
  if (e.kind !== "session") s.recent = e;
  if (e.kind === "refresh-jira") s.jira = e.jira;
  if (e.kind === "finish") s.closed = true;
  if (e.kind === "deployment") s.deployments.push(e);
  if (e.kind === "decision") s.current = addDecision(s.attempts, e, s.current, s.deployments.length);
  else collect(s, e);
}
function collect(s: State, e: Entry) {
  const current = s.current;
  if (e.kind === "batch") {
    s.ids.add(e.batch);
    if (!current) return;
    current.issued++;
    if (s.start.scoped && (!same(e, current.decision) || current.assessment)) current.disordered = true;
  }
  if (e.kind === "began") {
    s.claims.set(e.binding.batch, e);
    current?.claims.push(e);
  }
  if (e.kind === "observation") {
    s.observed.set(e.began.binding.batch, e);
    current?.proof.push(e);
  }
  if (e.kind === "assessment") {
    const attempt = s.attempts.get(e.case)?.at(-1);
    if (!attempt) return;
    if (s.start.scoped && (!same(attempt.decision, e) || attempt.assessment)) attempt.disordered = true;
    attempt.assessment = e;
  }
  if (e.kind === "fault" && current) current.fault = e;
}
export function active(events: Entry[], run = "") {
  const s: State = initial(events, run);
  for (const e of events) advance(s, e);
  return s;
}
export function prefixes(s: State) {
  const prior = active([s.start], s.run);
  return (end: number) => {
    while (prior.events.length < end) {
      const e = s.events[prior.events.length];
      if (!e) break;
      prior.events.push(e);
      advance(prior, e);
    }
    return prior;
  };
}
export function selected(start: Start, id: string) {
  const c = start.cases.find((c) => c.id === id);
  requireAdmission(c && start.selected.includes(id), "Use a selected case ID.");
  return c;
}
export function exact(s: State, key: Key) {
  const a = s.current;
  const matches = a && same(a.decision, key);
  if (!matches && s.attempts.get(key.case)?.some((prior) => same(prior.decision, key) && prior.claims.length))
    throw new AdmissionStop("This Attempt already has recorded steps. Check report RUN. Never replay.");
  const open =
    a && !a.assessment && !a.fault ? `${a.decision.case} attempt ${a.decision.attempt} is still open. ` : "";
  requireAdmission(matches, `${open}Match the active case and attempt.`);
  requireAdmission(a.epoch === s.deployments.length, "Deployment changed. Record a fresh decision first.");
  if (a.assessment || a.fault)
    throw new AdmissionStop("The attempt already ended. Check report RUN. Never replay.");
  return a;
}
function preparation(b: Batch, d: Decision) {
  const { live } = d;
  const { prepare: c, identity, state } = live ?? {};
  if (!c || !identity || !state || !live) return;
  return {
    batch: b.batch,
    case: b.case,
    record: b.record,
    snapshot_id: b.snapshot_id,
    row: b.row,
    frame: b.frame,
    revision: b.revision,
    build: b.build,
    live: { ...live, identity, state, prepare: c },
  };
}
export function preparations(s: State, b: Batch, d: Decision) {
  const history = [];
  for (const attempts of s.attempts.values())
    for (const a of attempts) {
      if (a.decision.rule !== "Preparation") continue;
      for (const { binding } of a.claims) {
        const target = preparation(binding, a.decision);
        if (!target) continue;
        const o = s.observed.get(binding.batch);
        const { prepare: c } = target.live;
        if (o?.error === "preflight" && !c.shared) continue;
        const observedVersion = sharedObservedVersion(c.shared, o?.setting_result);
        const verified =
          !!o?.live_checked &&
          !o.error &&
          o.completed === 1 &&
          !!o.counts &&
          !activity(o).length &&
          (!c.shared ||
            (!!observedVersion &&
              isDeepStrictEqual(changedMarkers(target, observedVersion), o.setting_result)));
        history.push({ target, grants: binding.grants, verified, observedVersion });
      }
    }
  return { history, preparation: preparation(b, d) };
}
const informative =
  /^(?:graphql_checked|graphql_during_load|background_\w+|(?:unassigned_)?(?:tab_closed|popup_blob_seen)|dialog_expected|http_expected)$/;
function notable(counts: Record<string, number>, opening: boolean) {
  const kinds = new Set(Object.keys(counts).filter((k) => counts[k] && !informative.test(k)));
  if (opening) kinds.delete("approved_notice");
  if (kinds.has("graphql_incomplete"))
    for (const k of kinds) if (k.startsWith("incomplete_") && k !== "incomplete_requests") kinds.delete(k);
  return kinds;
}
export function sessionActivity(e?: Entry) {
  return e?.kind === "session" ? [...notable(e.counts ?? {}, true)] : [];
}
export function mismatched(events: Entry[]) {
  const e = events.findLast((e) => e.kind === "session");
  return !!e && (e.missing.length > 0 || !!e.error);
}
export function sessionEntry(s: State, name = "") {
  const position = Number(/^start-check\.(\d+)$/.exec(name)?.[1] ?? 0);
  return s.events[position - 1];
}
export function activity(o: Observation) {
  const counts = o.counts ?? {};
  const kinds = notable(counts, o.began.ops[0] === "goto");
  if (o.began.binding.graphql_required && (counts.graphql_checked ?? 0) <= (counts.graphql_during_load ?? 0))
    kinds.add("graphql_incomplete");
  return [...kinds];
}
export function recovery(s: State, b: Batch) {
  let retry = false;
  for (const e of s.claims.values()) {
    const old = e.binding;
    if (old.record !== b.record) continue;
    const o = s.observed.get(old.batch);
    if (!o || uncertain(o)) throw new AdmissionStop("Record locked by an uncertain action. Never replay.");
    if (o.error && !["check_failed", "halted"].includes(o.error)) {
      if (same(old, b)) throw new AdmissionStop("Use a new attempt and fresh batch ID.");
      if (o.error !== "preflight") retry = true;
    } else if (!same(old, b) && !o.error && isRead(e.ops) && o.counts && !activity(o).length) retry = false;
  }
  return retry;
}
type Reset = (a: Attempt) => boolean;
function consecutive(start: Start, events: Attempt[], last: Fault, reset: Reset) {
  const ids = new Set<string>(),
    pages = new Set<string>(),
    between: Attempt[] = [];
  for (let i = events.length - 1; i >= 0; i--) {
    const a = events[i];
    if (!a) continue;
    const f = a.fault;
    if (!f) {
      between.push(a);
      continue;
    }
    if (f.category !== last.category || (f.category !== "unknown" && f.cause !== last.cause)) break;
    const declared = f.category === "unknown" ? selected(start, f.case).pages : [];
    if (declared.length) for (const p of declared) pages.add(pageRoute(p));
    else ids.add(f.case);
    if (ids.size >= 3 || pages.size >= 3) return !between.some(reset);
  }
  return false;
}
function faultPages(c: Case) {
  return c.pages.length ? c.pages.map(pageRoute) : [""];
}
const inspect = "Use report RUN to inspect the result.";
const runStop = {
  safety: `A safety fault stops the run. ${inspect}`,
  environment: `The same environment fault on three cases stops the run. ${inspect}`,
  unknown: `An unknown fault on a third Page or case stops the run. ${inspect}`,
};
function stopIf(blocked: boolean, reason: string) {
  if (blocked) throw new AdmissionStop(reason);
}
export function stops(s: State, reset: Reset, c?: Case) {
  if (!s.events.some((e) => e.kind === "fault")) return;
  const attempts = [...s.attempts.values()]
    .flat()
    .filter((a) => a.fault || (a.assessment?.decisive && a.assessment.conclusion !== "uncertain"))
    .sort((a, b) => s.events.indexOf(a.decision) - s.events.indexOf(b.decision));
  stopIf(
    attempts.some((a) => a.fault?.category === "safety"),
    runStop.safety,
  );
  const prior: Attempt[] = [],
    byPage = new Map<string, Attempt[]>();
  if (c) for (const p of faultPages(c)) byPage.set(p, []);
  const blocked = attempts.some(({ fault }) => fault?.category === "unknown" && fault.case === c?.id);
  let pageBlocked = false;
  for (const a of attempts) {
    const f = a.fault;
    prior.push(a);
    if (f?.category === "unknown" || f?.category === "environment")
      stopIf(consecutive(s.start, prior, f, reset), runStop[f.category]);
    if (!c || blocked || pageBlocked) continue;
    for (const p of faultPages(selected(s.start, a.decision.case))) {
      const group = byPage.get(p);
      if (!group) continue;
      group.push(a);
      if (f?.category === "automation" && consecutive(s.start, group, f, reset)) pageBlocked = true;
    }
  }
  stopIf(blocked, `Unknown fault blocks this case. ${inspect}`);
  stopIf(pageBlocked, `Repeated automation faults block this Page. ${inspect}`);
}
export function validateSaved(events: Entry[], run: string) {
  const first = events[0];
  ensure(first?.kind === "start", "Missing start in saved report.");
  const ids = new Set<string>();
  let last: Entry | undefined;
  for (const e of events) {
    if (e.kind === "start") ensure(!last, "Duplicate start.");
    if ("case" in e) selected(first, e.case);
    if (e.kind === "batch") {
      ensure(
        batchRun(e.batch) === run && !ids.has(e.batch),
        "Invalid or duplicate saved batch. Never replay.",
      );
      ids.add(e.batch);
    }
    if (e.kind === "began")
      ensure(
        last?.kind === "batch" && isDeepStrictEqual(last, e.binding),
        "Invalid saved Began. Never replay.",
      );
    if (e.kind === "observation")
      ensure(
        last?.kind === "began" && isDeepStrictEqual(last, e.began),
        "Invalid saved observation. Never replay.",
      );
    last = e;
  }
}

type Prepared = NonNullable<ReturnType<typeof preparation>>;
function sharedObservedVersion(shared: Prepared["live"]["prepare"]["shared"], observed?: [string, string][]) {
  if (!shared || !observed) return "";
  const hit = observed.find(([sel]) => sel === shared.version[0])?.[1] ?? "";
  return hit && hit !== shared.version[1] && (!shared.after_version || hit === shared.after_version)
    ? hit
    : "";
}
function changedMarkers({ live: { prepare: c, state, identity } }: Prepared, observedVersion = "") {
  const s = c.shared;
  if (!s) return [];
  const next = observedVersion || s.after_version || "";
  return [
    identity,
    [state[0], c.after],
    ...(next ? [[s.version[0], next] as [string, string]] : []),
    [s.receipt[0], s.operation],
  ];
}
function scopeContext(live: Pick<Prepared["live"], "agency" | "context">) {
  return [live.agency ?? null, live.context ?? null];
}
function related(d: Decision, prior: Prepared, observedVersion = "") {
  const l = d.live;
  if (!l || !isDeepStrictEqual(scopeContext(l), scopeContext(prior.live))) return false;
  return (
    isDeepStrictEqual(l.identity, prior.live.identity) ||
    changedMarkers(prior, observedVersion).some((row) =>
      [...l.flags, ...l.settings].some((marker) => marker[0] === row[0]),
    )
  );
}
function matches(expected: Prepared, b: Batch, d: Decision, observedVersion = "") {
  const a = expected.live,
    l = d.live;
  if (!l || expected.build !== b.build || expected.revision !== b.revision) return false;
  if (!isDeepStrictEqual([a.account, a.role, ...scopeContext(a)], [l.account, l.role, ...scopeContext(l)]))
    return false;
  const shown = [...l.flags, ...l.settings, l.identity, l.state];
  return changedMarkers(expected, observedVersion).every((row) =>
    shown.some((marker) => isDeepStrictEqual(row, marker)),
  );
}
export function settings(s: State, c: Case, d: Decision, b: Batch) {
  if (d.rule === "Prerequisite") return true;
  const required = new Set(c.shared),
    { prepare: change } = d.live ?? {};
  if (change?.shared) required.delete(b.record);
  else if (change && s.start.cases.some((item) => item.shared.includes(b.record))) return false;
  const latest = new Set<string>();
  for (const { target, verified, observedVersion } of preparations(s, b, d).history.toReversed()) {
    const alias = target.record,
      { prepare: before } = target.live;
    if (!before.shared || latest.has(alias)) continue;
    latest.add(alias);
    if (change && alias === b.record) continue;
    if (
      alias !== b.record &&
      target.case !== b.case &&
      !required.has(alias) &&
      !related(d, target, observedVersion)
    )
      continue;
    if (!verified || !matches(target, b, d, observedVersion)) return false;
    required.delete(alias);
  }
  return !required.size;
}
