import { hash } from "node:crypto";
import { join } from "node:path";
import type { Database } from "better-sqlite3";
import { InvalidApplicationRevision, loadConfig } from "../core/config.ts";
import { MAX_RUN } from "../core/files.ts";
import { ensure, identifier, validateStart } from "../core/report/index.ts";
import { mask } from "../core/sanitize.ts";
import { compareTransition, runImage } from "../core/visual.ts";
import { write } from "./db.ts";

function redacted(item: unknown) {
  const data = JSON.stringify(item);
  ensure(
    Buffer.byteLength(data) <= 65536 && mask(data) === data,
    "Use a redacted report entry of at most 64 KiB.",
  );
}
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
    if (!legacy) redacted(item);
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
export function startRun(
  db: Database,
  run: string,
  data: unknown,
  workspace = process.cwd(),
  now = Date.now,
) {
  identifier(run);
  const start = validateStart(data);
  start.started_ms = now();
  start.scoped = true;
  start.configured_revision = configRevision(workspace);
  return write(db, () => {
    ensure(!db.prepare("SELECT 1 FROM runs WHERE run_id=?").get(run), "A run can have only one start.");
    db.prepare("INSERT INTO runs(run_id,started_ms,link) VALUES(?,?,?)").run(
      run,
      start.started_ms,
      start.plan_link || null,
    );
    persist(db, run, [start]);
    return start;
  });
}

import { isDeepStrictEqual } from "node:util";
import type * as v from "valibot";
import type { act, outcome } from "../core/models.ts";
import {
  actions,
  active,
  type Began,
  decode,
  type Entry,
  exact,
  isPassive,
  isRead,
  type Observation,
  preparations,
  selected,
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
    let batch = "";
    for (const e of group) {
      ensure(e.kind !== "start", "A run can have only one start.");
      events.push(supply(run, active(events, run), e, { ...o, read: proofReader(o.workspace, run) }));
      if (e.kind === "batch") batch = e.batch;
    }
    persist(db, run, events.slice(-group.length));
    return { batch, entry: events.length };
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
  return decode({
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
  const { api, accessibility, pages, transition } = selected(s.start, b.case);
  let began: Began | undefined;
  function check(ops: string[], cmd?: Act) {
    verifyClaim(s, b, workspace, cmd);
    actions(
      s,
      b,
      ops,
      cmd?.steps.some((step) => step.dialog?.startsWith("accept")),
    );
  }
  function claim(ops: string[], cmd?: Act) {
    if (began) return false;
    return write(db, () => {
      if (readRun(db, run).length !== length) return false;
      check(ops, cmd);
      const item = { kind: "began" as const, binding: b, at: Date.now(), ops: [...ops] };
      persist(db, run, [...planned, item]);
      began = item;
      return true;
    });
  }
  function observe(result: Result, extras: Record<string, unknown> = {}) {
    write(db, () => {
      ensure(began && isDeepStrictEqual(saved(db, run).at(-1), began), "Interrupted attempt. Never replay.");
      const { safety, ...proof } = extras;
      const base = decision.general?.application.replace(/\/+$/, "");
      const mismatch = base && !`${result.current_url}/`.startsWith(`${base}/`);
      const reason = safety ? "safety" : mismatch ? "application mismatch" : undefined;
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
    });
  }
  function refusal(r: Result, category: "safety" | "preflight", ops: string[]) {
    write(db, () => {
      ensure(readRun(db, run).length === length, "Batch no longer active. Never replay.");
      const e: Began = { kind: "began", binding: b, at: Date.now(), ops };
      const entries: Entry[] = [...planned, e, observation(e, r, {}, category)];
      if (category === "safety") entries.push(safetyFault(e));
      persist(db, run, entries);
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
type Plan = Pick<Options, "authorize"> & { data: unknown; turn: string };
export function planBatch(db: Database, workspace: string, run: string, { data, turn, ...o }: Plan) {
  const events = saved(db, run),
    group = inputs(data);
  const used = events.findLast((e) => e.kind === "began" && e.binding.turn === turn && !isPassive(e.ops));
  if (used?.kind === "began")
    throw new Error(`This snapshot_id already ran ${used.binding.batch}. Check report ${run}. Never replay.`);
  ensure(group.at(-1)?.kind === "batch", "Send one batch in plan, or a decision with its first batch.");
  const planned = group.map((e) => {
    const item = supply(run, active(events, run), e, { ...o, workspace });
    if (item.kind === "batch") item.turn = turn;
    redacted(item);
    events.push(item);
    return item;
  });
  return reservation(db, run, active(events, run), workspace, planned);
}
export function prepareBatch(db: Database, workspace: string, id: string) {
  const run = id.slice(15),
    s = active(saved(db, run), run);
  ensure(s.last?.kind === "batch" && s.last.batch === id, "No active batch with that ID. Never replay.");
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
export function evaluateRun(db: Database, run: string, workspace = process.cwd()) {
  return evaluate(active(saved(db, run), run), proofReader(workspace, run));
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
    const item = supply(run, active(events, run), b, { workspace }, true);
    persist(db, run, [d, item]);
    return prepareBatch(db, workspace, b.batch);
  });
}
