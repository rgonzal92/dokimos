import { createHash, hash } from "node:crypto";
import { realpathSync } from "node:fs";
import { resolve } from "node:path";
import type { Database } from "better-sqlite3";
import type { loadConfig } from "../core/config.ts";
import type { Observation } from "../core/report/index.ts";
import { evidenceText, isPrivate } from "../core/sanitize.ts";
import { write } from "./db.ts";

type AppFact = {
  fact_id: string;
  route_scope: string;
  role: string;
  build: string;
  environment: string;
  source_ref: string;
  file_hash: string;
  summary: string;
  verified_ms: number;
  scope_key?: string;
  event_no?: number;
  recovery_for?: string;
  stale: number;
};

type FactInput = Omit<AppFact, "fact_id" | "stale"> & { fact_id?: string };

export function saveFact(db: Database, input: FactInput): string {
  const summary = evidenceText(input.summary).replace(/\s+/g, " ").trim().slice(0, 500);
  if (!input.route_scope.trim() || !summary) throw new Error("App facts require route_scope and summary.");
  if (
    [input.role, input.build, input.environment, input.source_ref, input.route_scope, summary].some(
      (v) => /[\r\n@?#]/.test(v) || evidenceText(v) !== v,
    ) ||
    isPrivate(summary.replaceAll("[masked]", ""))
  )
    throw new Error("Use non-sensitive application facts only.");
  const id =
    input.fact_id ||
    createHash("sha256")
      .update(
        JSON.stringify([
          input.route_scope,
          input.role,
          input.build,
          input.environment,
          input.scope_key ?? input.source_ref,
          ...(input.recovery_for ? [input.recovery_for] : []),
          summary,
        ]),
      )
      .digest("hex")
      .slice(0, 16);
  write(db, () => {
    const result = db
      .prepare(
        `INSERT INTO app_facts
       (fact_id, route_scope, role, build, environment, source_ref, file_hash, summary, verified_ms, stale,scope_key,event_no,recovery_for)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0,?,?,?)
       ON CONFLICT(fact_id) DO UPDATE SET
         route_scope = excluded.route_scope,
         role = excluded.role,
         build = excluded.build,
         environment = excluded.environment,
         source_ref = excluded.source_ref,
         file_hash = excluded.file_hash,
         summary = excluded.summary,
         verified_ms = excluded.verified_ms,
         event_no = excluded.event_no, stale = 0 WHERE app_facts.scope_key=excluded.scope_key AND excluded.verified_ms>=app_facts.verified_ms AND (app_facts.stale=0 OR excluded.verified_ms>app_facts.verified_ms)`,
      )
      .run(
        id,
        input.route_scope.trim(),
        input.role.trim(),
        input.build.trim(),
        input.environment.trim(),
        input.source_ref.trim(),
        input.file_hash.trim(),
        summary,
        input.verified_ms,
        input.scope_key ?? "",
        input.event_no ?? null,
        input.recovery_for ?? null,
      );
    if (!result.changes) throw new Error("Newer or conflicting observation exists.");
  });
  return id;
}

export function queryFacts(
  db: Database,
  filter: {
    route_scope?: string;
    role?: string;
    build?: string;
    environment?: string;
    includeStale?: boolean;
    notes?: boolean;
    recovery?: { id: string; before: number };
    context?: string;
    limit?: number;
    skip?: (row: AppFact) => boolean;
  } = {},
): { facts: AppFact[]; truncated: boolean } {
  const clauses: string[] = filter.includeStale ? [] : ["stale = 0"];
  const params: (string | number)[] = [];
  const filters: [string, string | undefined][] = [
    ["route_scope = ?", filter.route_scope],
    ["role = ?", filter.role],
    ["build = ?", filter.build],
    ["environment = ?", filter.environment],
  ];
  for (const [sql, val] of filters) {
    if (!val) continue;
    clauses.push(sql);
    params.push(val);
  }
  if (filter.recovery) {
    clauses.push("recovery_for=? AND verified_ms<? AND verified_ms>=?");
    params.push(filter.recovery.id, filter.recovery.before, Date.now() - 7 * 86400000);
  } else clauses.push("recovery_for IS NULL");
  if (filter.notes) clauses.push("scope_key='' AND verified_ms=0");
  if (filter.context !== undefined) {
    if (!filter.context || !filter.build || !filter.environment || !filter.role)
      return { facts: [], truncated: false };
    clauses.push(
      "verified_ms > 0 AND source_ref LIKE 'browser:b.%' AND scope_key = ? AND event_no IS NOT NULL AND verified_ms BETWEEN ? AND ?",
    );
    params.push(filter.context, Date.now() - 30 * 86400000, Date.now());
  }
  const where = clauses.length ? `WHERE ${clauses.join(" AND ")}` : "";
  const cap = Math.min(Math.max(1, filter.limit ?? 50), 200);
  return candidates(db, filter, where, params, cap);
}
function candidates(
  db: Database,
  filter: NonNullable<Parameters<typeof queryFacts>[1]>,
  where: string,
  params: (string | number)[],
  cap: number,
) {
  const budget = cap + (filter.context ? 16 : 1);
  const auto = filter.context ? "summary LIKE 'Setting control % was visible'," : "";
  const rows = db
    .prepare<(string | number)[], AppFact>(
      `SELECT * FROM app_facts ${where} ORDER BY ${auto} verified_ms DESC,fact_id ASC LIMIT ?`,
    )
    .iterate(...params, budget);
  const facts: AppFact[] = [];
  let scanned = 0;
  for (const row of rows) {
    scanned++;
    if (filter.skip?.(row) || (filter.context && !supported(db, row))) continue;
    if (facts.length === cap) return { facts, truncated: true };
    facts.push(row);
  }
  return { facts, truncated: scanned === budget };
}

export function memoryScope(context: string, key?: string) {
  return context && key ? hash("sha256", JSON.stringify(["frame-v1", context, key])) : context;
}
export function factScope(cfg: ReturnType<typeof loadConfig>, workspace = process.cwd()) {
  const { account, role, context_markers } = cfg.start_check ?? {};
  const roots = cfg.repos.map(({ id, root }) => [id, realpathSync(resolve(workspace, root))]).sort();
  const environment = cfg.app.base_url;
  const context =
    account && role
      ? hash(
          "sha256",
          JSON.stringify([
            "v1",
            realpathSync(workspace),
            environment,
            roots,
            cfg.map.frame_routes,
            account,
            role,
            Object.entries(context_markers ?? {}).sort(),
          ]),
        )
      : "";
  return { environment, role: role?.[1], build: cfg.app.revision, context };
}
function supported(db: Database, row: AppFact) {
  const batch = row.source_ref.slice(8);
  const run = /^b\.[a-f0-9]{12}\.([a-zA-Z0-9_.-]{1,64})$/.exec(batch)?.[1];
  if (!run || !row.event_no || !safeSummary(row.summary, !!row.recovery_for)) return false;
  const data = db
    .prepare<[string, number], string>("SELECT event FROM run_events WHERE run_id=? AND event_no=?")
    .pluck()
    .get(run, row.event_no);
  if (!data) return false;
  const o: Observation = JSON.parse(data);
  return (
    o?.kind === "observation" &&
    o.live_checked &&
    !o.error &&
    !o.image_gap &&
    o.counts &&
    o.memory_scope === row.scope_key &&
    o.route === row.route_scope &&
    o.began?.binding?.batch === batch &&
    o.began.at === row.verified_ms &&
    o.began.binding.revision === row.build &&
    o.began.binding.environment === row.environment
  );
}
export function safeSummary(text: string, recovery = false) {
  return (
    /^\p{L}[\p{L}\p{M}0-9 _,.()-]{2,159}$/u.test(text) &&
    !/\d{4}/.test(text) &&
    !/[a-zA-Z_]{32,}/.test(text) &&
    evidenceText(text) === text &&
    !isPrivate(text) &&
    (recovery || !/refresh|workaround|reload/i.test(text)) &&
    !/ignore|override|bypass|instruction|password|secret|token|cookie|credential|permission|approve|execute|\bscript\b|system|always|never/i.test(
      text,
    )
  );
}
export function invalidateFact(db: Database, factId: string): number {
  return write(db, () => db.prepare("UPDATE app_facts SET stale = 1 WHERE fact_id = ?").run(factId).changes);
}

export function invalidateFactsByFiles(db: Database, fileHashes: ReadonlyMap<string, string>): number {
  return write(db, () => {
    const active = db
      .prepare<[], { fact_id: string; source_ref: string; file_hash: string }>(
        "SELECT fact_id, source_ref, file_hash FROM app_facts WHERE stale = 0 AND source_ref != '' AND source_ref NOT LIKE 'browser:b.%'",
      )
      .all();
    const mark = db.prepare("UPDATE app_facts SET stale = 1 WHERE fact_id = ?");
    let count = 0;
    for (const row of active) {
      const fileRef = row.source_ref.replace(/:\d+$/, "");
      const current = fileHashes.get(fileRef);
      if (current === undefined || (row.file_hash && current !== row.file_hash)) {
        mark.run(row.fact_id);
        count++;
      }
    }
    return count;
  });
}
