import type { Database } from "better-sqlite3";
import { reviewedConfig, workspaceConfig } from "../core/config.ts";
import {
  activity,
  batchRun,
  type Decision,
  decode,
  hasCounts,
  type Observation,
} from "../core/report/index.ts";
import { evidenceText, isPrivate } from "../core/sanitize.ts";
import { write } from "./db.ts";
import { factScope, memoryScope, queryFacts, safeSummary, saveFact } from "./facts.ts";
import type { CaseEvidence } from "./findings.ts";

export function learn(
  db: Database,
  workspace: string,
  batch: string,
  change: { summary: string; failure?: CaseEvidence } | { id: string; version: string },
) {
  const cfg = workspaceConfig(workspace);
  const scope = factScope(cfg, workspace);
  const run = batchRun(batch);
  if (!cfg.learn_observations || !reviewedConfig(workspace, cfg) || !scope.context || !run)
    throw new Error("Learning requires reviewed settings, identity and a browser batch.");
  return write(
    db,
    () => {
      const { row, o, route, context } = proof(db, run, batch, scope, "id" in change);
      if ("id" in change) {
        const result = db
          .prepare(
            "UPDATE app_facts SET stale=1 WHERE fact_id=? AND scope_key=? AND build=? AND route_scope=? AND source_ref=? AND stale=0 AND verified_ms<?",
          )
          .run(change.id, context, scope.build, route, change.version, o.began.at);
        if (!result.changes) throw new Error("Observation changed or evidence is too old.");
        return "Invalidated observation.";
      }
      const recovery_for = change.failure
        ? failedFinding(db, { ...scope, context }, change.failure, route, o.began.at)
        : undefined;
      if (!safeSummary(change.summary, !!recovery_for))
        throw new Error("Use a short non-sensitive technical observation.");
      const id = saveFact(db, {
        summary: change.summary,
        recovery_for,
        scope_key: context,
        event_no: row.event_no,
        build: scope.build,
        role: scope.role ?? "",
        environment: scope.environment,
        route_scope: route,
        source_ref: `browser:${batch}`,
        file_hash: "",
        verified_ms: o.began.at,
      });
      return `Saved observation ${id}`;
    },
    50,
  );
}
export function batchFacts(db: Database, workspace: string, batch: string) {
  const scope = factScope(workspaceConfig(workspace), workspace);
  const run = batchRun(batch);
  if (!scope.context || !run) throw new Error("Use a browser batch in this workspace.");
  const { context, route } = proof(db, run, batch, scope);
  return queryFacts(db, { ...scope, context, route_scope: route });
}
function eventFor(db: Database, run: string, batch: string) {
  const rows = db
    .prepare<[string, string], { event_no: number; event: string }>(
      "SELECT event_no,event FROM run_events WHERE run_id=? AND json_extract(event,'$.began.binding.batch')=? LIMIT 2",
    )
    .all(run, batch);
  const row = rows[0];
  const o = row && decode(JSON.parse(row.event));
  if (!row || rows.length !== 1 || o?.kind !== "observation")
    throw new Error("Use a recent clean browser observation in this scope.");
  return { row, o };
}
function proof(
  db: Database,
  run: string,
  batch: string,
  scope: ReturnType<typeof factScope>,
  correction = false,
) {
  const { row, o } = eventFor(db, run, batch);
  const context = memoryScope(scope.context, o.frame_key);
  if (
    o.field ||
    !clean(o, correction) ||
    !o.route ||
    o.memory_scope !== context ||
    o.began.binding.revision !== scope.build ||
    o.began.binding.environment !== scope.environment ||
    Date.now() - o.began.at > 86400000 ||
    o.began.at > Date.now()
  )
    throw new Error("Use a recent clean browser observation in this scope.");
  return { row, o, route: o.route, context };
}

type Live = NonNullable<Decision["live"]>;
function clean(o: Observation, correction = false) {
  if (!o.live_checked || o.image_gap || !o.counts || o.ownership || activity(o).length) return false;
  if (!o.error) return o.completed === o.began.ops.length;
  return (
    correction &&
    o.error === "check_failed" &&
    hasCounts(o) &&
    o.began.ops.join() === "check" &&
    o.completed === 0
  );
}
export function captureScope(workspace: string, live: Live, o: Observation) {
  if (
    live.prepare ||
    o.began.ops.some((op) => op === "goto" || op === "reload") ||
    Boolean(live.frame_origin) !== Boolean(o.frame_key) ||
    !(clean(o) || (o.error === "check_failed" && o.live_checked && o.counts)) ||
    o.route !== live.route ||
    !/^\/[a-zA-Z0-9_/-]*$/.test(live.route)
  )
    return;
  try {
    const cfg = workspaceConfig(workspace);
    const scope = factScope(cfg, workspace);
    const { environment, revision } = o.began.binding;
    if (
      !scope.context ||
      !revision ||
      scope.build !== revision ||
      scope.environment !== environment ||
      [live.route, revision, environment, live.role[1]].some(
        (v) => isPrivate(v) || evidenceText(v) !== v || /[?#@]/.test(v),
      )
    )
      return;
    const start = cfg.start_check;
    if (
      JSON.stringify([live.account, live.role, Object.entries(live.context ?? {}).sort()]) ===
      JSON.stringify([start?.account, start?.role, Object.entries(start?.context_markers ?? {}).sort()])
    )
      return memoryScope(scope.context, o.frame_key);
  } catch {
    return;
  }
}
export function rememberLocations(db: Database, live: Live, o: Observation, event_no: number) {
  const {
    memory_scope: context,
    began: { binding: b },
  } = o;
  if (!context || o.field || !clean(o) || !(live.flags.length || live.settings.length)) return;
  try {
    write(
      db,
      () => {
        for (const [key] of [...live.flags, ...live.settings]) {
          if (!/^#[A-Za-z][a-zA-Z_-]{0,48}$/.test(key) || isPrivate(key)) continue;
          const summary = `Setting control ${key.slice(1)} was visible`;
          if (!safeSummary(summary)) continue;
          saveFact(db, {
            route_scope: live.route,
            role: live.role[1],
            environment: b.environment,
            build: b.revision,
            source_ref: `browser:${b.batch}`,
            scope_key: context,
            event_no,
            file_hash: "",
            verified_ms: o.began.at,
            summary,
          });
        }
      },
      50,
    );
  } catch {
    // A cache failure cannot revoke the committed receipt.
  }
}

function failedFinding(
  db: Database,
  scope: ReturnType<typeof factScope>,
  failure: CaseEvidence,
  route: string,
  before: number,
) {
  const match = db
    .prepare<[string, string, string, string, string], string>(`SELECT f.finding_id
 FROM finding_batches b JOIN findings f USING(finding_id)
 JOIN run_events e ON e.run_id=? AND json_extract(e.event,'$.began.binding.batch')=b.batch
 WHERE b.batch=? AND b.digest=? AND b.route=? AND NOT b.verified AND f.status!='VERIFIED FIXED'
 AND json_extract(e.event,'$.memory_scope')=?`)
    .pluck()
    .get(failure.run, failure.batch, failure.digest, route, scope.context);
  if (
    !match ||
    failure.verdict !== "FAIL" ||
    failure.route !== route ||
    failure.finished_ms >= before ||
    failure.environment !== scope.environment ||
    failure.revision !== scope.build
  )
    throw new Error("A matching earlier failed finding is required.");
  return match;
}
export function recovery(db: Database, workspace: string, failure: CaseEvidence) {
  const cfg = workspaceConfig(workspace);
  const scope = factScope(cfg, workspace);
  if (
    !scope.context ||
    !cfg.learn_observations ||
    !reviewedConfig(workspace, cfg) ||
    Date.now() - failure.finished_ms > 600000
  )
    throw new Error("Use a fresh failure in a reviewed workspace.");
  scope.context = memoryScope(scope.context, eventFor(db, failure.run, failure.batch).o.frame_key);
  const id = failedFinding(db, scope, failure, failure.route, Date.now() + 1);
  return queryFacts(db, {
    ...scope,
    route_scope: failure.route,
    recovery: { id, before: failure.started_ms },
    limit: 1,
  });
}
