import { hash } from "node:crypto";
import { join } from "node:path";
import type { Database } from "better-sqlite3";
import { InvalidApplicationRevision, loadConfig, pageLabel } from "../core/config.ts";
import { MAX_RUN } from "../core/files.ts";
import { emptyTicket, type JiraNotice, jiraNotice } from "../core/jira-notice.ts";
import { compactCases, ensure, identifier, validateEntry, validateStart } from "../core/report/index.ts";
import { compareTransition, runImage } from "../core/visual.ts";
import { write } from "./db.ts";

function persist(db: Database, run: string, events: unknown[], legacy = false) {
  const used = db
    .prepare<[string], { count: number; size: number }>(
      `SELECT count(*) count, coalesce(sum(length(cast(event as blob))),0) size FROM run_events WHERE run_id=?`,
    )
    .get(run);
  ensure(used, "Could not check journal length.");
  const insert = db.prepare("INSERT INTO run_events(run_id,event_no,event) VALUES(?,?,?)");
  for (const item of events) {
    const data = JSON.stringify(item);
    if (!legacy) validateEntry(data);
    used.size += Buffer.byteLength(data);
    const reserve = item === events.at(-1) && (item as { kind: string }).kind === "began" ? 65536 + 1024 : 0;
    ensure(used.size + reserve <= MAX_RUN, "Report exceeds 4 MiB. Stop and preserve the journal.");
    insert.run(run, ++used.count, data);
  }
}
export function readRun(db: Database, run: string): Record<string, unknown>[] {
  identifier(run);
  const items = db
    .prepare<[string], { event_no: number; event: string }>(
      "SELECT event_no,event FROM run_events WHERE run_id=? ORDER BY event_no",
    )
    .all(run);
  return items.map(({ event, event_no }, i) => {
    ensure(event_no === i + 1, "Interrupted report. Never replay.");
    return JSON.parse(event);
  });
}
export function atRunPosition(db: Database, run: string, length: number) {
  identifier(run);
  const position = db
    .prepare<[string], { count: number; last: number | null }>(
      "SELECT count(*) count, max(event_no) last FROM runs JOIN run_events USING(run_id) WHERE run_id=?",
    )
    .get(run);
  ensure(position && position.count === position.last, "Interrupted report. Never replay.");
  return position.count === length;
}
export function sealedRuns(db: Database) {
  const runs = db
    .prepare<[], string>(`SELECT r.run_id FROM runs r JOIN run_events e USING(run_id)
    WHERE event_no=(SELECT max(event_no) FROM run_events WHERE run_id=r.run_id)
    AND json_extract(event,'$.kind')='finish' AND json_extract(event,'$.imported')=1
    AND json_extract(event,'$.active')=1 ORDER BY run_id LIMIT 21`)
    .pluck()
    .all();
  for (const run of runs) identifier(run);
  return runs;
}
export function allowUnrecorded(db: Database) {
  const active = db
    .prepare(
      `SELECT 1 FROM runs r WHERE NOT EXISTS (
        SELECT 1 FROM run_events e WHERE e.run_id=r.run_id AND json_extract(e.event,'$.kind')='finish'
        AND coalesce(json_extract(e.event,'$.active'),0)=0
      ) LIMIT 1`,
    )
    .get();
  ensure(!active, "An active Run Report requires an issued batch. Check report RUN.");
}
function configRevision(workspace: string) {
  try {
    return loadConfig(join(workspace, ".dokimos/config.toml"), { safe: true }).app.revision;
  } catch (e) {
    if (e instanceof InvalidApplicationRevision) throw e;
    return "";
  }
}
type Config = ReturnType<typeof loadConfig>;
type Wanted = NonNullable<ReturnType<typeof validateStart>["start_check"]>;
function startFields({ start_check }: Config, wanted: Wanted = {}) {
  return (["account", "role", "agency"] as const).flatMap((name) => {
    const marker = start_check?.[name],
      label = name === "account" ? undefined : wanted[name];
    ensure(
      marker || !label,
      `Configure ${name} in [start_check] through /dokimos:setup before naming it in start.`,
    );
    ensure(!label || pageLabel(label), "Name the role or Agency in start_check as plain visible text.");
    return marker ? [{ name, marker: [marker[0], label ?? marker[1]] as [string, string] }] : [];
  });
}
export function startRun(
  db: Database,
  run: string,
  data: unknown,
  workspace = process.cwd(),
  now = Date.now,
) {
  identifier(run);
  const start = validateStart(data);
  checkHuntScope(start);
  start.started_ms = now();
  start.scoped = true;
  start.configured_revision = configRevision(workspace);
  if (start.start_check) startFields(loadConfig(join(workspace, ".dokimos/config.toml")), start.start_check);
  return write(db, () => {
    ensure(!db.prepare("SELECT 1 FROM runs WHERE run_id=?").get(run), "A run can have only one start.");
    db.prepare("INSERT INTO runs(run_id,started_ms,link) VALUES(?,?,?)").run(
      run,
      start.started_ms,
      start.plan_link || null,
    );
    persist(db, run, [{ ...start, cases: compactCases(start.cases) }]);
    return start;
  });
}

import { isDeepStrictEqual } from "node:util";
import type * as v from "valibot";
import type { act, outcome } from "../core/models.ts";
import {
  AdmissionStop,
  actions,
  active,
  type Began,
  checkFaults,
  checkHuntScope,
  decode,
  type Entry,
  exact,
  isPassive,
  isRead,
  mismatched,
  type Observation,
  pendingResume,
  preparations,
  requireAdmission,
  resumes,
  selected,
  sessionActivity,
  validateSaved,
} from "../core/report/index.ts";
import { type Options, supply, verifyClaim } from "./report-admission.ts";

type Result = NonNullable<v.InferOutput<typeof outcome>["result"]>;
type Act = v.InferOutput<typeof act>;
function saved(db: Database, run: string) {
  const events = readRun(db, run).map(decode);
  validateSaved(events, run);
  return events;
}
export function importRun(db: Database, run: string, items: unknown[], link?: string, active = false) {
  const events = items.map(decode);
  validateSaved(events, run);
  const first = validateStart(events[0]);
  ensure((link ?? "") === first.plan_link, "Invalid plan link.");
  const original = items.slice();
  const opening = events[1];
  if (
    opening?.kind === "deployment" &&
    opening.reason === "start" &&
    first.versions.length &&
    !opening.components.length &&
    !Object.keys(opening.unrecorded).length
  ) {
    original[1] = {
      ...(items[1] as object),
      components: (items[0] as { versions: unknown[] }).versions,
      ...(Object.keys(first.unrecorded).length ? { unrecorded: first.unrecorded } : {}),
    };
  }
  original.push({ kind: "finish", imported: true, active });
  write(db, () => {
    const stored = readRun(db, run);
    if (stored.length) {
      ensure(
        isDeepStrictEqual(stored, original),
        "A different report already exists. Preserve both histories.",
      );
      return;
    }
    db.prepare("INSERT INTO runs(run_id,started_ms,link) VALUES(?,?,?)").run(
      run,
      first.started_ms,
      link || null,
    );
    persist(db, run, original, true);
  });
}
export function record(db: Database, run: string, data: unknown, o: Options) {
  const group = inputs(data);
  return write(db, () => {
    const events = saved(db, run);
    const options = { ...o, read: proofReader(o.workspace, run) };
    let batch = "";
    let jira_notice: JiraNotice | undefined;
    for (const e of group) {
      ensure(e.kind !== "start", "A run can have only one start.");
      const state = active(events, run);
      if (e.kind === "refresh-jira") {
        ensure(state.start.ticket, "Refresh Jira only on a ticket run.");
        const evidence = o.ticket?.(state.start) ?? emptyTicket("skipped");
        e.jira = evidence.snapshot;
        jira_notice = jiraNotice(evidence, state.start, state.jira);
        const retired = Object.keys(state.jira?.inferred ?? {}).length;
        if (retired) jira_notice = { ...jira_notice, retired };
      }
      events.push(supply(run, state, e, options));
      if (e.kind === "batch") batch = e.batch;
    }
    persist(db, run, events.slice(-group.length));
    return { batch, entry: events.length, jira_notice };
  });
}
function halt({ halted, steps_completed }: Result, ops: string[]) {
  if (halted === "read") return ops[steps_completed] === "wait" ? "wait_timeout" : "read_interrupted";
  return halted === "unsent" ? "halted" : halted;
}
function failure(result: Result, b: Began) {
  if (result.ok) return null;
  const read = isRead(b.ops);
  if (read && result.auth_expired) return b.ops.includes("goto") ? "auth_navigation" : "auth_read";
  if (result.check_failed)
    return result.steps_completed + 1 === b.ops.length ? "check_failed" : "partial_check_failed";
  return halt(result, b.ops) ?? (read ? "read_interrupted" : "execution");
}
function observation(began: Began, r: Result, extras: Record<string, unknown>, category?: string) {
  const item = decode({
    ...extras,
    kind: "observation",
    began,
    duration_ms: Math.max(0, Date.now() - began.at),
    completed: r.steps_completed,
    route: r.matched_route,
    screenshot: r.screenshot_path,
    counts: r.evidence,
    error: category ?? failure(r, began),
    errors_observed: r.errors_observed,
    dialogs: r.dialogs,
    tabs: r.tabs,
    covered: r.covered,
    stop_screenshot: r.stop_screenshot,
  });
  ensure(item.kind === "observation", "Invalid browser observation.");
  return item;
}
function safetyFault({ binding: b }: Began) {
  return decode({
    kind: "fault",
    category: "safety",
    cause: "unsafe",
    case: b.case,
    attempt: b.attempt,
    basis: "Safety stop.",
  });
}
function comparison(workspace: string, run: string, first: Observation | undefined, item: Entry) {
  if (item.kind !== "observation" || !item.screenshot) return item;
  const after = item.screenshot;
  try {
    if (!runImage(run, after) || Buffer.byteLength(JSON.stringify(item)) > 65536 - 1024) throw new Error();
    if (!first) {
      const bytes = readPng(join(workspace, after), { private: true });
      return { ...item, before_sha256: hash("sha256", bytes) };
    }
    if (!first.screenshot || !first.before_sha256) throw new Error();
    const visual = compareTransition(workspace, run, first.screenshot, after, Date.now, first.before_sha256);
    return { ...item, ...visual };
  } catch {
    const gap = { ...item, visual_gap: true as const };
    if (Buffer.byteLength(JSON.stringify(gap)) > 65536) {
      gap.dropped += gap.diagnostics.length;
      gap.diagnostics = [];
    }
    return gap;
  }
}
function reservation(
  db: Database,
  run: string,
  s: ReturnType<typeof active>,
  workspace: string,
  planned: Entry[] = [],
) {
  const length = s.events.length - planned.length;
  const last = s.last;
  ensure(
    !s.closed && last?.kind === "batch",
    "Use only the latest unclaimed batch of an active run. Never replay.",
  );
  const b = last;
  const { decision, proof: prior } = exact(s, b);
  const c = selected(s.start, b.case);
  const { api, accessibility, pages, transition } = c;
  let began: Began | undefined;
  function check(ops: string[], cmd?: Act, address?: string) {
    verifyClaim(s, b, workspace, cmd);
    const resume = pendingResume(s, b);
    requireAdmission(
      !resume || (ops[0] === "goto" && resumes(resume, b.environment, address)),
      `Resume this held case with goto to its saved address${resume?.needs_record ? " and the real record" : ""}.`,
    );
    actions(
      s,
      b,
      ops,
      cmd?.steps.some((step) => step.dialog?.startsWith("accept")),
    );
  }
  function claim(ops: string[], cmd?: Act, address?: string) {
    if (began) return false;
    return write(db, () => {
      if (!atRunPosition(db, run, length)) return false;
      check(ops, cmd, address);
      checkFaults(s, proofReader(workspace, run), c);
      const item = { kind: "began" as const, binding: b, at: Date.now(), ops: [...ops] };
      persist(db, run, [...planned, item]);
      began = item;
      return true;
    });
  }
  function observe(result: Result, extras: Record<string, unknown> = {}) {
    return write(db, () => {
      ensure(began && isDeepStrictEqual(saved(db, run).at(-1), began), "Interrupted attempt. Never replay.");
      const { safety, interrupted, ...proof } = extras;
      const base = decision.general?.application.replace(/\/+$/, "");
      const mismatch = base && !`${result.current_url}/`.startsWith(`${base}/`);
      const reason = safety
        ? "safety"
        : interrupted
          ? "execution"
          : mismatch
            ? "application mismatch"
            : undefined;
      const { journey, ...rest } = proof;
      let item = observation(began, result, proof, reason);
      if (
        journey &&
        (Buffer.byteLength(JSON.stringify(journey)) > 8192 ||
          Buffer.byteLength(JSON.stringify(item)) > 65536 - 1024)
      )
        item = observation(began, result, rest, reason);
      const entries: Entry[] = [transition ? comparison(workspace, run, prior[0], item) : item];
      if (safety) entries.push(safetyFault(began));
      persist(db, run, entries);
      return item;
    });
  }
  function refusal(r: Result, category: "safety" | "preflight" | "execution", ops: string[]) {
    return write(db, () => {
      ensure(atRunPosition(db, run, length), "Batch no longer active. Never replay.");
      const e: Began = { kind: "began", binding: b, at: Date.now(), ops };
      const item = observation(e, r, {}, category);
      const entries: Entry[] = [...planned, e, item];
      if (category === "safety") entries.push(safetyFault(e));
      persist(db, run, entries);
      return item;
    });
  }
  return {
    pages,
    transition,
    initial: prior.length === 0,
    batch: b,
    decision,
    api: b.verify_api ? (api ?? undefined) : undefined,
    accessibility: b.scan ? (accessibility ?? undefined) : undefined,
    ...preparations(s, b, decision),
    check,
    claim,
    observe,
    refusal,
  };
}
export function startCheck(db: Database, run: string, config: Config) {
  const events = saved(db, run),
    [first] = events;
  if (!config.start_check) {
    requireAdmission(
      !mismatched(events),
      "The Start Check was turned off after it failed. Finish this run and start a new one.",
    );
    return;
  }
  const wanted = first?.kind === "start" ? first.start_check : undefined;
  return { path: config.start_check.path ?? config.app.base_url, fields: startFields(config, wanted) };
}
type Check = NonNullable<ReturnType<typeof startCheck>>;
type Seen = { details: unknown[]; dropped: number; raw: boolean; dialogs: string[]; tabs: string[] };
export function recordSession(
  db: Database,
  run: string,
  check: Check,
  missing: string[],
  r: Result,
  { details: diagnostics, dropped, raw: raw_console, dialogs, tabs }: Seen,
) {
  const names = check.fields.map(({ name }) => name);
  const labels = check.fields.filter(({ name }) => name !== "account").map((f) => [f.name, f.marker[1]]);
  const item = decode({
    kind: "session",
    at: Date.now(),
    route: r.matched_route,
    matched: r.error ? [] : names.filter((name) => !missing.includes(name)),
    missing: r.error ? [] : missing,
    labels: Object.fromEntries(labels),
    error: r.error,
    counts: r.evidence,
    errors_observed: r.errors_observed,
    diagnostics,
    dropped,
    raw_console,
    ...(dialogs.length ? { dialogs } : {}),
    ...(tabs.length ? { tabs } : {}),
    stop_screenshot: r.stop_screenshot,
    ...(r.auth_expired ? { auth_expired: true } : {}),
  });
  write(db, () => {
    ensure(!active(saved(db, run), run).closed, "Run is closed. Never replay.");
    persist(db, run, [item]);
  });
  return sessionActivity(item);
}
type Plan = Pick<Options, "authorize"> & { data: unknown; turn: string };
export function planBatch(db: Database, workspace: string, run: string, { data, turn, ...o }: Plan) {
  const events = saved(db, run),
    group = inputs(data);
  if (events.some((e) => e.kind === "began" && e.binding.turn === turn && !isPassive(e.ops)))
    throw new AdmissionStop("This snapshot_id already ran a batch. Check report RUN. Never replay.");
  ensure(group.at(-1)?.kind === "batch", "Send one batch in plan, or a decision with its first batch.");
  const options = { ...o, workspace, read: proofReader(workspace, run) };
  const planned = group.map((e) => {
    const item = supply(run, active(events, run), e, options);
    if (item.kind === "batch") item.turn = turn;
    validateEntry(JSON.stringify(item));
    events.push(item);
    return item;
  });
  return reservation(db, run, active(events, run), workspace, planned);
}
export function prepareBatch(db: Database, workspace: string, id: string) {
  const run = id.slice(15),
    s = active(saved(db, run), run);
  if (s.last?.kind !== "batch" || s.last.batch !== id)
    throw new AdmissionStop("No active batch with that ID. Check report RUN. Never replay.");
  return reservation(db, run, s, workspace);
}

import { readPng } from "../core/png.ts";
import { evaluate } from "../core/report/index.ts";

function proofReader(workspace: string, run: string) {
  const answers = new Map<string, string>();
  return (path: string, expected?: string) => {
    if (!runImage(run, path)) return false;
    if (!answers.has(path)) {
      try {
        const data = readPng(join(workspace, path), { private: true });
        answers.set(path, hash("sha256", data));
      } catch {
        answers.set(path, "");
      }
    }
    return !!answers.get(path) && (!expected || answers.get(path) === expected);
  };
}
export function runSnapshot(db: Database, run: string, workspace = process.cwd()) {
  const s = active(saved(db, run), run);
  const grade = () => evaluate(s, proofReader(workspace, run));
  return { start: s.start, batches: s.ids, length: s.events.length, grade };
}
export function evaluateRun(db: Database, run: string, workspace = process.cwd()) {
  return runSnapshot(db, run, workspace).grade();
}
export function finishRun(db: Database, run: string) {
  const events = saved(db, run),
    last = events.at(-1);
  if (last?.kind !== "finish" || last.active) persist(db, run, [{ kind: "finish" }]);
}

import { continuation, inputs } from "../core/report/index.ts";

export { verifyChecks } from "../core/report/index.ts";
export function nextCheck(db: Database, workspace: string, id: string) {
  return write(db, () => {
    const run = id.slice(15),
      events = saved(db, run);
    const next = continuation(active(events, run), id);
    if (!next) return;
    const [d, b] = next;
    events.push(d);
    const item = supply(run, active(events, run), b, { workspace, read: proofReader(workspace, run) }, true);
    persist(db, run, [d, item]);
    return prepareBatch(db, workspace, b.batch);
  });
}
