import { readFileSync } from "node:fs";
import type { Database } from "better-sqlite3";
import { verifiedSnapshot } from "./_open.ts";
import { ledgerSchema } from "./_schema.ts";

export type ReadRequest = { path: string; sql: string };

function query(db: Database, sql: string) {
  if (!/^\s*(?:SELECT|WITH)\b/i.test(sql)) throw new Error();
  const stmt = db.prepare(sql);
  if (!stmt.readonly || !stmt.reader) throw new Error();
  let bytes = 0;
  const rows = [];
  for (const row of stmt.iterate()) {
    const raw = JSON.stringify(row);
    bytes += Buffer.byteLength(raw) + 1;
    if (bytes > 1024 * 1024 - 16 || rows.length >= 10_000) throw new Error();
    rows.push(raw);
  }
  return `{"rows":[${rows.join(",")}]}`;
}

function read({ path, sql }: ReadRequest) {
  const db = verifiedSnapshot(path, ledgerSchema);
  try {
    return query(db, sql);
  } finally {
    db.close();
  }
}

try {
  process.stdout.write(read(JSON.parse(readFileSync(0, "utf8"))));
} catch {
  process.exitCode = 1;
}
