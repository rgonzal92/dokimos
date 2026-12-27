import { readFileSync } from "node:fs";
import type { Database } from "better-sqlite3";
import { openDatabase } from "./_open.ts";
import { ledgerSchema, mapSchema } from "./_schema.ts";

export type ReadRequest = {
  path: string;
  kind: "map" | "ledger";
  sql?: string;
  params?: readonly (string | number | null)[];
};

function query(db: Database, { sql, params = [] }: ReadRequest) {
  if (sql === undefined) return inventory(db);
  if (!/^\s*(?:SELECT|WITH)\b/i.test(sql)) throw new Error();
  const stmt = db.prepare(sql);
  if (!stmt.readonly || !stmt.reader) throw new Error();
  let bytes = 0;
  const rows = [];
  for (const row of stmt.iterate(...params)) {
    const raw = JSON.stringify(row);
    bytes += Buffer.byteLength(raw) + 1;
    if (bytes > 1024 * 1024 - 16 || rows.length >= 10_000) throw new Error();
    rows.push(raw);
  }
  return `{"rows":[${rows.join(",")}]}`;
}

function read(request: ReadRequest) {
  const db = openDatabase(request.path, true);
  try {
    db.exec("PRAGMA trusted_schema=OFF; PRAGMA query_only=ON; BEGIN");
    if (request.kind === "map") mapSchema(db);
    else ledgerSchema(db);
    return query(db, request);
  } finally {
    db.close();
  }
}

try {
  process.stdout.write(read(JSON.parse(readFileSync(0, "utf8"))));
} catch {
  process.exitCode = 1;
}

function inventory(db: Database) {
  const row = db
    .prepare<[], Record<string, number>>(`SELECT
      (SELECT count(*) FROM indexed_files) AS files,
      (SELECT count(DISTINCT page_id) FROM page_nodes) AS pages,
      count(*) AS controls, coalesce(sum(hit_count),0) AS hits, coalesce(sum(heal_count),0) AS repairs,
      coalesce(sum(a11y_regressed),0) AS a11y_regressed FROM locator_cache
    HAVING count(*) FILTER (WHERE hit_count>=0 AND heal_count>=0
      AND a11y_regressed IN (0,1))=count(*)`)
    .get();
  return JSON.stringify(
    row && Object.values(row).every(Number.isSafeInteger)
      ? { rows: [row] }
      : { gap: "Gap: Invalid Source Map inventory." },
  );
}
