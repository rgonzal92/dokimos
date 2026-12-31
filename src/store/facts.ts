import { createHash, hash } from "node:crypto";
import type { Database } from "better-sqlite3";
import type { loadConfig } from "../core/config.ts";
import type { Decision, Observation } from "../core/report/index.ts";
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
          input.source_ref,
          summary,
        ]),
      )
      .digest("hex")
      .slice(0, 16);
  write(db, () => {
    db.prepare(
      `INSERT INTO app_facts
       (fact_id, route_scope, role, build, environment, source_ref, file_hash, summary, verified_ms, stale)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
       ON CONFLICT(fact_id) DO UPDATE SET
         route_scope = excluded.route_scope,
         role = excluded.role,
         build = excluded.build,
         environment = excluded.environment,
         source_ref = excluded.source_ref,
         file_hash = excluded.file_hash,
         summary = excluded.summary,
         verified_ms = excluded.verified_ms,
         stale = 0`,
    ).run(
      id,
      input.route_scope.trim(),
      input.role.trim(),
      input.build.trim(),
      input.environment.trim(),
      input.source_ref.trim(),
      input.file_hash.trim(),
      summary,
      input.verified_ms,
    );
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
    context?: string;
    limit?: number;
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
  if (filter.context !== undefined) {
    if (!filter.context || !filter.build || !filter.environment || !filter.role)
      return { facts: [], truncated: false };
    clauses.push("verified_ms > 0 AND source_ref LIKE 'browser:b.%' AND file_hash = ?");
    params.push(filter.context);
  }
  const where = clauses.length ? `WHERE ${clauses.join(" AND ")}` : "";
  const cap = Math.min(Math.max(1, filter.limit ?? 50), 200);
  const rows = db
    .prepare<(string | number)[], AppFact>(
      `SELECT * FROM app_facts ${where} ORDER BY verified_ms DESC, fact_id ASC LIMIT ?`,
    )
    .all(...params, cap + 1);
  return { facts: rows.slice(0, cap), truncated: rows.length > cap };
}

export function factScope(cfg: ReturnType<typeof loadConfig>) {
  const { account, role, context_markers } = cfg.start_check ?? {};
  return {
    environment: cfg.app.base_url,
    role: role?.[1],
    build: cfg.app.revision,
    context: account && role ? contextKey(account, role, context_markers) : "",
  };
}

function contextKey(account: unknown, role: unknown, markers: object = {}) {
  return hash("sha256", JSON.stringify([account, role, Object.entries(markers).sort()]));
}
function unsafeLocation(v: string) {
  return !v || isPrivate(v) || evidenceText(v) !== v || /[\r\n@?#]/.test(v);
}
export function rememberLocations(
  db: Database,
  live: NonNullable<Decision["live"]>,
  receipt: Observation,
  clean: boolean,
) {
  const { binding: b } = receipt.began;
  if (live.prepare || !b.environment || !b.revision || !live.route.startsWith("/") || live.frame_origin)
    return;
  const context = contextKey(live.account, live.role, live.context);
  if (!receipt.live_checked || receipt.error || receipt.image_gap || !receipt.counts || !clean) {
    db.prepare(
      "UPDATE app_facts SET stale=1 WHERE file_hash=? AND route_scope=? AND environment=? AND build=? AND source_ref LIKE 'browser:b.%'",
    ).run(context, live.route, b.environment, b.revision);
    return;
  }
  const source_ref = `browser:${b.batch}`;
  const role = live.role[1];
  if ([role, b.revision, b.environment, live.route].some(unsafeLocation)) return;
  for (const [key] of [...live.flags, ...live.settings]) {
    if (!/^#[A-Za-z][a-zA-Z_-]{0,48}$/.test(key) || isPrivate(key)) continue;
    const id = hash("sha256", JSON.stringify([context, b.environment, b.revision, live.route, key]));
    const summary = `Setting control ${key.slice(1)} was visible`;
    saveFact(db, {
      fact_id: id.slice(0, 16),
      route_scope: live.route,
      role,
      build: b.revision,
      environment: b.environment,
      source_ref,
      file_hash: context,
      summary,
      verified_ms: Date.now(),
    });
  }
}
export function invalidateFact(db: Database, factId: string): number {
  return write(db, () => db.prepare("UPDATE app_facts SET stale = 1 WHERE fact_id = ?").run(factId).changes);
}

export function invalidateFactsByFiles(
  db: Database,
  fileHashes: ReadonlyMap<string, string>,
  changed = true,
): number {
  return write(db, () => {
    const active = db
      .prepare<[], { fact_id: string; source_ref: string; file_hash: string }>(
        "SELECT fact_id, source_ref, file_hash FROM app_facts WHERE stale = 0 AND source_ref != ''",
      )
      .all();
    const mark = db.prepare("UPDATE app_facts SET stale = 1 WHERE fact_id = ?");
    let count = 0;
    for (const row of active) {
      if (!changed && row.source_ref.startsWith("browser:b.")) continue;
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
