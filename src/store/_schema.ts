import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import Database from "better-sqlite3";
import { verifiedBinding } from "./_native.ts";

const MAP_VERSION = 4;
const mapHash = "eabe364b6ab4b5993d5fe12723362037f0b3550b4f37e9fe6f2d7fbd81b896c0";
const upgradeHash = "7e79d46f4305d721bcec6bc17ac37ee98cefb55a26fca0fe9494be178693addf";
const migrations = [
  ["001-ledger.sql", "a59ad7bc0f47c51487119d0733feac720489e4f82a1634717b41f9cc80e85fe3"],
  ["002-findings.sql", "d42d628735e977b13e0950f0fdeab6d2815120cc71eeb66871e244a9d77166d9"],
  ["003-import.sql", "bbfbd95b4e11d23d7e1873e6f23ead780bf5f303d2348522d2f3e6a0ba5ac752"],
  ["004-visual.sql", "3ed493a96e7b4367b28bec7782779215152f937e79d4e7c9177ccf0f1aa0db3a"],
  ["005-records-facts.sql", "84b0dbb2fb32067bac11ac12a384e7836883414b1e579c5df49c2c5e5ede0321"],
  ["006-drop-write-only.sql", "7d1a631e0c8628f14059ee5ef47be3507072cbf132bab1f2d321dd11e4d11058"],
  ["007-memory.sql", "0c7089a5394296cdaefe8a9876b176deba25beb29b1362e153ce957157da7294"],
] as const;

export const ledgerVersion = migrations.length;
function sqlFile(file: string, expected: string) {
  const sql = readFileSync(new URL(`../../src/store/${file}`, import.meta.url), "utf8");
  if (createHash("sha256").update(sql).digest("hex") !== expected)
    throw new Error("Unexpected schema. Check the Dokimos installation.");
  return sql;
}

function schemaRows(db: Database.Database) {
  return db
    .prepare<[], { name: string; sql: string }>(
      `SELECT name,sql FROM sqlite_schema WHERE sql IS NOT NULL
       AND name NOT IN (SELECT name FROM pragma_table_list WHERE type='shadow') ORDER BY name LIMIT 128`,
    )
    .all();
}
function verify(db: Database.Database, sql: string) {
  const saved = new Map(schemaRows(db).map((row) => [row.name, row.sql]));
  for (const [, name] of sql.matchAll(/^CREATE (?:VIRTUAL )?(?:TABLE|TRIGGER|INDEX) (\w+)/gm)) {
    const ddl = name && saved.get(name);
    if (!name || !ddl || !sql.includes(`${ddl};`))
      throw new Error("Unexpected database schema. Check the Dokimos installation.");
    saved.delete(name);
  }
  if (saved.size) throw new Error("Unexpected database schema. Keep the original database for migration.");
}

function version(db: Database.Database) {
  const value = Number(db.pragma("user_version", { simple: true }));
  if (value === 0 && db.prepare("SELECT 1 FROM sqlite_schema LIMIT 1").get())
    throw new Error("Refusing to replace an existing database.");
  return value;
}

export function initialize(db: Database.Database, kind: "map" | "ledger") {
  const setup = db.transaction(kind === "map" ? mapSchema : ledgerSchema);
  const latest = kind === "map" ? MAP_VERSION : migrations.length;
  if (db.pragma("user_version", { simple: true }) === latest) setup.deferred(db);
  else setup.immediate(db);
}

export function mapSchema(db: Database.Database) {
  const sql = sqlFile("map.sql", mapHash);
  const current = version(db);
  if (current === 0 && !db.readonly) db.exec(sql);
  else if (current === 1 && !db.readonly) upgradeMap(db, sql);
  else if ((current === 2 || current === 3) && !db.readonly) upgradeToV4(db, sql, current === 3);
  else if (current !== MAP_VERSION) throw new Error("Unsupported Source Map version.");
  verify(db, sql);
}

const firstMap = [
  "page_nodes",
  "schema_constraints",
  "code_edges",
  "code_nodes",
  "indexed_files",
  "locator_cache",
  "route_samples",
  "pages",
  "repos",
  "meta",
];
function upgradeMap(db: Database.Database, sql: string) {
  for (const table of firstMap) db.exec(`CREATE TEMP TABLE v1_${table} AS SELECT * FROM main.${table}`);
  db.exec("DROP TABLE code_fts");
  for (const table of firstMap) db.exec(`DROP TABLE main.${table}`);
  db.exec(sql);
  db.exec(sqlFile("map-upgrade.sql", upgradeHash));
  for (const table of firstMap) db.exec(`DROP TABLE temp.v1_${table}`);
}

function checkHistory(db: Database.Database, current: number) {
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

let expectedLedger: string | undefined;
function ledgerExpected() {
  if (expectedLedger) return expectedLedger;
  const ref = new Database(":memory:", { nativeBinding: verifiedBinding() });
  try {
    for (const [file, hash] of migrations) ref.exec(sqlFile(`migrations/${file}`, hash));
    expectedLedger = JSON.stringify(schemaRows(ref));
    return expectedLedger;
  } finally {
    ref.close();
  }
}

export function ledgerSchema(db: Database.Database) {
  const current = version(db);
  checkHistory(db, current);
  for (const [i, [file, hash]] of migrations.entries()) {
    const sql = sqlFile(`migrations/${file}`, hash);
    if (i < current) continue;
    if (db.readonly) throw new Error("Run setup to update the ledger.");
    db.exec(sql);
    db.prepare("INSERT INTO schema_migrations VALUES(?,?)").run(i + 1, hash);
    db.pragma(`user_version=${i + 1}`);
  }
  if (JSON.stringify(schemaRows(db)) !== ledgerExpected())
    throw new Error("Unexpected database schema. Keep the original database for migration.");
}
export function legacySchema(db: Database.Database) {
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

const rebuilt = new Set([
  "pages",
  "route_samples",
  "unresolved_refs",
  "idx_unresolved_refs_node",
  "idx_unresolved_refs_file",
  "idx_unresolved_refs_repo",
  "page_locators",
  "idx_page_locators_locator",
  "page_nodes",
  "idx_page_nodes_node",
]);
function upgradeToV4(db: Database.Database, sql: string, hasArea: boolean) {
  const tables = ["page_nodes", "route_samples", "page_locators", "pages", "unresolved_refs"];
  for (const table of tables) db.exec(`CREATE TEMP TABLE v_${table} AS SELECT * FROM main.${table}`);
  for (const table of [...tables, "schema_constraints"]) db.exec(`DROP TABLE main.${table}`);
  for (const block of sql.split("\n\n")) {
    const name = /^CREATE (?:TABLE|INDEX) (\w+)/.exec(block)?.[1];
    if (name && rebuilt.has(name)) db.exec(block);
  }
  db.exec(`INSERT INTO pages(page_id,route_pattern,frame_chain,frame_from_source,page_objects,churn_30d)
    SELECT page_id,route_pattern,frame_chain,frame_from_source,page_objects,churn_30d FROM temp.v_pages;
    INSERT INTO route_samples SELECT * FROM temp.v_route_samples;
    INSERT INTO unresolved_refs(ref_id,repo_id,file_id,src_node_id,rel_path,line,target_symbol,reason)
    SELECT ref_id,repo_id,file_id,src_node_id,rel_path,line,target_symbol,reason FROM temp.v_unresolved_refs;
    INSERT INTO page_locators(page_id,intent,locator_id,frame_chain,seeded,handler,hit_count,a11y_regressed,updated_ms,area)
    SELECT page_id,intent,locator_id,frame_chain,seeded,handler,hit_count,a11y_regressed,updated_ms,${hasArea ? "area" : "NULL"} FROM temp.v_page_locators;
    INSERT INTO page_nodes SELECT * FROM temp.v_page_nodes;
    PRAGMA user_version=${MAP_VERSION}`);
  for (const table of tables) db.exec(`DROP TABLE temp.v_${table}`);
}
