import { hash } from "node:crypto";
import { lstatSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import type { Database } from "better-sqlite3";
import * as v from "valibot";
import { readRegular } from "../core/files.ts";
import { locator } from "../core/models.ts";
import { mask } from "../core/sanitize.ts";
import { openDatabase } from "./_open.ts";
import { legacySchema } from "./_schema.ts";
import { addLocator, linkedLocator } from "./_seeds.ts";
import { write } from "./db.ts";
import { pageWriter } from "./navigation.ts";

export function requireValid(valid: unknown): asserts valid {
  if (!valid)
    throw new Error("History unverified. Preserve the original workspace files. Never replay an action.");
}
function copy(dbPath: string, draft: string) {
  const digest = hashFiles(dbPath, draft);
  requireValid(digest === hashFiles(dbPath));
  const db = openDatabase(join(draft, "copy.db"), true);
  try {
    db.exec("PRAGMA trusted_schema=OFF;PRAGMA query_only=ON;BEGIN");
    legacySchema(db);
    return { db, digest };
  } catch (e) {
    db.close();
    throw e;
  }
}
function hashFiles(path: string, draft?: string) {
  const parts: string[] = [];
  requireValid(!lstatSync(`${path}-journal`, { throwIfNoEntry: false }));
  for (const suffix of ["", "-wal"]) {
    if (suffix && !lstatSync(path + suffix, { throwIfNoEntry: false })) continue;
    const data = readRegular(path + suffix, { limit: 512 * 1024 * 1024, private: false });
    if (draft) writeFileSync(join(draft, `copy.db${suffix}`), data, { mode: 0o600, flag: "wx" });
    parts.push(hash("sha256", data));
  }
  return hash("sha256", parts.join("/"));
}
type Row = Record<string, string | number | null>;
function navigation(ledger: Database, old: Database) {
  const items = old.prepare<[], Row>(`SELECT page_id,route_pattern,frame_chain,last_tested_ms FROM pages
 WHERE last_tested_ms IS NOT NULL OR frame_chain<>'' OR page_id IN(SELECT page_id FROM locator_cache)
 OR route_pattern IN(SELECT route_pattern FROM route_samples WHERE source='browser')`);
  const controls = old.prepare<[number], Row>(`SELECT * FROM locator_cache l WHERE page_id=? AND
 NOT EXISTS (SELECT 1 FROM meta WHERE key='source:locator:'||l.page_id||':'||l.intent)`);
  const samples = old.prepare<[string], Row>(
    "SELECT * FROM route_samples WHERE source='browser' AND route_pattern=?",
  );
  const save = ledger.prepare("INSERT INTO legacy_navigation VALUES(?,?)");
  let count = 0;
  for (const page of items.iterate()) {
    const route = String(page.route_pattern);
    const id = Number(page.page_id);
    const frame = old.prepare("SELECT 1 FROM meta WHERE key=?").get(`source:frame:${id}`)
      ? ""
      : page.frame_chain;
    const data = {
      frame,
      last: page.last_tested_ms,
      controls: controls.all(id),
      samples: samples.all(route),
    };
    for (const control of data.controls) v.parse(locator, control);
    if (!data.controls.length && !data.samples.length && !data.last && !frame) continue;
    requireValid(route.startsWith("/") && mask(route) === route);
    save.run(route, JSON.stringify(data));
    count++;
  }
  return count;
}
const link = v.object({
  batch: v.string(),
  route: v.string(),
  trigger: v.string(),
  dependency: v.string(),
  digest: v.string(),
  verified: v.optional(v.boolean(), false),
});
function history(ledger: Database, old: Database, id: string) {
  const rows = old.prepare<[string], { key: string; value: string }>(
    "SELECT key,value FROM meta WHERE key GLOB ? ORDER BY key",
  );
  const state = old.prepare<[string], string>("SELECT value FROM meta WHERE key=?").pluck();
  const save =
    ledger.prepare(`INSERT INTO finding_batches(batch,finding_id,route,trigger,dependency,digest,delivery,began_ms,finished_ms,verified,transition)
 VALUES(?,?,?,?,?,?,?,?,?,?,?)`);
  for (const row of rows.iterate(`finding:history:${id}:*`)) {
    const item = v.parse(link, JSON.parse(row.value));
    const time = Number(row.key.split(":")[3]);
    requireValid(Number.isSafeInteger(time) && row.key.endsWith(`:${item.batch}`));
    const saved = state.get(`finding:batch:${item.batch}`);
    requireValid(saved?.startsWith(`${id}:`));
    const transition = state.get(`finding:status:${id}:${String(time).padStart(20, "0")}:${item.batch}`);
    save.run(
      item.batch,
      id,
      item.route,
      item.trigger,
      item.dependency,
      item.digest,
      saved?.slice(id.length + 1),
      time,
      time,
      +item.verified,
      transition ?? null,
    );
    ledger.prepare("INSERT OR IGNORE INTO finding_pages VALUES(?,?,'initial')").run(item.route, id);
  }
}
function findings(ledger: Database, old: Database) {
  const rows = old.prepare<[], Row>(
    "SELECT f.*,p.route_pattern route FROM findings f LEFT JOIN pages p USING(page_id)",
  );
  const insert =
    ledger.prepare(`INSERT INTO findings(finding_id,fingerprint,route,ticket_key,severity,status,title,symptom,endpoint,http_status,screenshot_path,first_seen_ms,last_seen_ms)
 VALUES(@finding_id,@fingerprint,@route,@ticket_key,@severity,@status,@title,@symptom,@endpoint,@http_status,@screenshot_path,@first_seen_ms,@last_seen_ms)`);
  let count = 0;
  for (const row of rows.iterate()) {
    const id = String(row.finding_id);
    requireValid(/^[0-9a-f]{16}$/.test(id));
    insert.run(row);
    if (row.route) ledger.prepare("INSERT INTO finding_pages VALUES(?,?,'initial')").run(row.route, id);
    history(ledger, old, id);
    count++;
  }
  return count;
}
const knowledge = v.object({
  spec: v.object({
    id: v.string(),
    purpose: v.string(),
    repo: v.string(),
    source_repo: v.optional(v.string()),
  }),
  fact: v.looseObject({ source: v.string(), digest: v.pipe(v.string(), v.regex(/^[a-f0-9]{64}$/)) }),
});
function evidence(ledger: Database, old: Database) {
  const raw = old.prepare<[], string>("SELECT value FROM meta WHERE key='knowledge:published'").pluck().get();
  if (!raw) return 0;
  const entries = v.parse(v.array(knowledge), JSON.parse(raw));
  const save = ledger.prepare("INSERT INTO evidence_declarations VALUES(?,?,?,?,?,?)");
  for (const { spec, fact } of entries)
    save.run(
      spec.id,
      spec.purpose,
      spec.source_repo || spec.repo,
      fact.source,
      fact.digest,
      JSON.stringify(fact),
    );
  return entries.length;
}
export function fromState(ledger: Database, dir: string) {
  const path = join(dir, "state.db");
  if (
    !lstatSync(path, { throwIfNoEntry: false }) ||
    ledger.prepare("SELECT 1 FROM legacy_imports WHERE source='state.db'").get()
  )
    return;
  const draft = mkdtempSync(join(dir, ".import-"));
  try {
    const { db, digest } = copy(path, draft);
    try {
      const total = navigation(ledger, db) + findings(ledger, db) + evidence(ledger, db);
      ledger.prepare("INSERT INTO legacy_imports VALUES ('state.db',?,?)").run(digest, total);
    } finally {
      db.close();
    }
  } finally {
    rmSync(draft, { recursive: true, force: true });
  }
}
function importLocator(map: Database, control: Row & v.InferOutput<typeof locator>) {
  if (linkedLocator(map, control)) return;
  const id = addLocator(map, control, null);
  map
    .prepare(`INSERT INTO page_locators(page_id,intent,locator_id,frame_chain,heal_count,hit_count,a11y_regressed,updated_ms)
    VALUES(@page_id,@intent,@id,@frame_chain,@heal_count,@hit_count,@a11y_regressed,@updated_ms)`)
    .run({ ...control, id });
}
export function restoreNavigation(ledger: Database, map: Database) {
  if (map.prepare("SELECT 1 FROM meta WHERE key='imported_navigation'").get()) return;
  write(map, () => {
    const ensure = pageWriter(map);
    const update = map.prepare(
      "UPDATE pages SET frame_chain=?,last_tested_ms=? WHERE page_id=? AND frame_chain='' AND last_tested_ms IS NULL",
    );
    const sample = map.prepare(
      "INSERT OR IGNORE INTO route_samples VALUES(@page,@sample_path,@source,@updated_ms)",
    );
    for (const { route, data } of ledger
      .prepare<[], { route: string; data: string }>("SELECT * FROM legacy_navigation")
      .iterate()) {
      const item = JSON.parse(data);
      const page = ensure(route);
      update.run(item.frame, item.last, page);
      for (const c of item.controls) importLocator(map, { ...c, page_id: page });
      for (const s of item.samples) sample.run({ ...s, page });
    }
    map.prepare("INSERT INTO meta VALUES ('imported_navigation','1')").run();
  });
}
