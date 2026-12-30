import { createHash } from "node:crypto";
import type { Database } from "better-sqlite3";
import { evidenceText } from "../core/sanitize.ts";
import { write } from "./db.ts";

export type AppFact = {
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

export type FactInput = Omit<AppFact, "fact_id" | "stale"> & { fact_id?: string };

export function saveFact(db: Database, input: FactInput): string {
  const summary = evidenceText(input.summary).replace(/\s+/g, " ").trim().slice(0, 500);
  if (!input.route_scope.trim() || !summary) throw new Error("App facts require route_scope and summary.");
  const id =
    input.fact_id ||
    createHash("sha256")
      .update(JSON.stringify([input.route_scope, input.role, input.environment, input.source_ref, summary]))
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
    limit?: number;
  } = {},
): { facts: AppFact[]; truncated: boolean } {
  const clauses: string[] = filter.includeStale ? [] : ["stale = 0"];
  const params: (string | number)[] = [];
  const filters: [string, string | undefined][] = [
    ["route_scope = ?", filter.route_scope],
    ["(role = '' OR role = ?)", filter.role],
    ["(build = '' OR build = ?)", filter.build],
    ["(environment = '' OR environment = ?)", filter.environment],
  ];
  for (const [sql, val] of filters) {
    if (!val) continue;
    clauses.push(sql);
    params.push(val);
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

export function invalidateFact(db: Database, factId: string): number {
  return write(db, () => db.prepare("UPDATE app_facts SET stale = 1 WHERE fact_id = ?").run(factId).changes);
}

export function invalidateFactsByFiles(db: Database, fileHashes: ReadonlyMap<string, string>): number {
  return write(db, () => {
    const active = db
      .prepare<[], { fact_id: string; source_ref: string; file_hash: string }>(
        "SELECT fact_id, source_ref, file_hash FROM app_facts WHERE stale = 0 AND source_ref != '' LIMIT 5000",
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
