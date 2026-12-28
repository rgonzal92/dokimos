import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import type { Database } from "better-sqlite3";

const mapHash = "9752d15b204a8cb9cd8150ad813b2515f41af96871bb9c81d6992b392ac5cda9";
const migrations = [
  ["001-ledger.sql", "a59ad7bc0f47c51487119d0733feac720489e4f82a1634717b41f9cc80e85fe3"],
  ["002-findings.sql", "d42d628735e977b13e0950f0fdeab6d2815120cc71eeb66871e244a9d77166d9"],
  ["003-import.sql", "bbfbd95b4e11d23d7e1873e6f23ead780bf5f303d2348522d2f3e6a0ba5ac752"],
  ["004-visual.sql", "3ed493a96e7b4367b28bec7782779215152f937e79d4e7c9177ccf0f1aa0db3a"],
] as const;

function sqlFile(file: string, expected: string) {
  const sql = readFileSync(new URL(`../../src/store/${file}`, import.meta.url), "utf8");
  if (createHash("sha256").update(sql).digest("hex") !== expected)
    throw new Error("Unexpected schema. Check the Dokimos installation.");
  return sql;
}

function schemaRows(db: Database) {
  return db
    .prepare<[], { name: string; sql: string }>(
      `SELECT name,sql FROM sqlite_schema WHERE sql IS NOT NULL
       AND name NOT IN (SELECT name FROM pragma_table_list WHERE type='shadow') ORDER BY name LIMIT 128`,
    )
    .all();
}
function verify(db: Database, sql: string) {
  const saved = new Map(schemaRows(db).map((row) => [row.name, row.sql]));
  for (const [, name] of sql.matchAll(/^CREATE (?:VIRTUAL )?(?:TABLE|TRIGGER|INDEX) (\w+)/gm)) {
    const ddl = name && saved.get(name);
    if (!name || !ddl || !sql.includes(`${ddl};`))
      throw new Error("Unexpected database schema. Check the Dokimos installation.");
    saved.delete(name);
  }
  if (saved.size) throw new Error("Unexpected database schema. Keep the original database for migration.");
}

function version(db: Database) {
  const value = Number(db.pragma("user_version", { simple: true }));
  if (value === 0 && db.prepare("SELECT 1 FROM sqlite_schema LIMIT 1").get())
    throw new Error("Refusing to replace an existing database.");
  return value;
}

export function initialize(db: Database, kind: "map" | "ledger") {
  const setup = db.transaction(kind === "map" ? mapSchema : ledgerSchema);
  const latest = kind === "map" ? 1 : migrations.length;
  if (db.pragma("user_version", { simple: true }) === latest) setup.deferred(db);
  else setup.immediate(db);
}

export function mapSchema(db: Database) {
  const sql = sqlFile("map.sql", mapHash);
  const current = version(db);
  if (current === 0 && !db.readonly) db.exec(sql);
  else if (current !== 1) throw new Error("Unsupported Source Map version.");
  verify(db, sql);
}

function checkHistory(db: Database, current: number) {
  if (current === 0) return;
  if (current < 0 || current > migrations.length) throw new Error("Unsupported ledger version.");
  const saved = db
    .prepare<[number], { version: number; sha256: string }>(
      "SELECT version,sha256 FROM schema_migrations ORDER BY version LIMIT ?",
    )
    .all(current + 1);
  if (
    saved.length !== current ||
    saved.some(({ version, sha256 }, i) => version !== i + 1 || migrations[i]?.[1] !== sha256)
  )
    throw new Error("Invalid ledger migration history. Check the installed Dokimos release.");
}

export function ledgerSchema(db: Database) {
  const current = version(db);
  checkHistory(db, current);
  let schema = "";
  for (const [i, [file, hash]] of migrations.entries()) {
    const sql = sqlFile(`migrations/${file}`, hash);
    schema += sql;
    if (i < current) continue;
    if (db.readonly) throw new Error("Run setup to update the ledger.");
    db.exec(sql);
    db.prepare("INSERT INTO schema_migrations VALUES(?,?)").run(i + 1, hash);
    db.pragma(`user_version=${i + 1}`);
  }
  verify(db, schema);
}
export function legacySchema(db: Database) {
  if (version(db) !== 1) throw new Error("Unsupported legacy database. Preserve the original.");
  const hash = createHash("sha256")
    .update(JSON.stringify(schemaRows(db)))
    .digest("hex");
  if (hash !== "ea29e094748b6eb2edcd543534b3dfec04ec9bb50f37b204170d1ce8bec78351")
    throw new Error("Unexpected legacy schema. Preserve the original.");
  if (
    db.pragma("quick_check", { simple: true }) !== "ok" ||
    (db.pragma("foreign_key_check") as unknown[]).length
  )
    throw new Error("Invalid legacy database.");
}
