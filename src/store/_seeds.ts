import type { Database } from "better-sqlite3";
import * as v from "valibot";
import type { Locator } from "../core/models.ts";
import { isPrivate, mask } from "../core/sanitize.ts";
import { reusableIntent } from "./_bounds.ts";

const spec = v.tupleWithRest([v.string(), v.string()], v.union([v.number(), v.string()]));
type Spec = v.InferOutput<typeof spec>;

export type SourceSeeds = {
  frames?: ReadonlyMap<number, string>;
  controls?: readonly Locator[];
  samples?: ReadonlyMap<string, string>;
  tests?: ReadonlyMap<number, readonly Spec[]>;
  handlers?: ReadonlyMap<number, Record<string, string>>;
};

function meta(db: Database, key: string) {
  return db.prepare<[string], string>("SELECT value FROM meta WHERE key=?").pluck().get(key);
}

export function existingTests(db: Database, page: number) {
  const raw = meta(db, `spec_tests:${page}`) ?? "[0,[]]";
  return v.parse(v.tuple([v.number(), v.array(spec)]), JSON.parse(raw));
}

export function unlistedTests(db: Database, page: number) {
  return v.parse(v.array(spec), JSON.parse(meta(db, `spec_more:${page}`) ?? "[]"));
}

function saveTests(db: Database, page: number, links: readonly Spec[]) {
  const preview: Spec[] = [],
    more: Spec[] = [];
  let room = 4096;
  for (const [file, title, ...citation] of links) {
    const link: Spec = [file, mask(title), ...citation];
    const bytes = Buffer.byteLength(JSON.stringify(link)) + 1;
    if (bytes <= room && Buffer.byteLength(link[1]) <= 450) {
      room -= bytes;
      preview.push(link);
    } else more.push(link);
  }
  const put = db.prepare("INSERT INTO meta VALUES(?,?)");
  put.run(`spec_tests:${page}`, JSON.stringify([links.length, preview]));
  if (more.length) put.run(`spec_more:${page}`, JSON.stringify(more));
}

export function seedEvidence(db: Database, found: SourceSeeds, stamp: number) {
  db.exec(`DELETE FROM route_samples WHERE source='playwright';
   DELETE FROM meta WHERE key GLOB 'spec_*' OR key GLOB 'source:handlers:*'`);
  const insert = db.prepare("INSERT OR IGNORE INTO route_samples VALUES(?,?,'playwright',?)");
  for (const [sample, route] of found.samples ?? []) insert.run(route, sample, stamp);
  for (const [page, links] of found.tests ?? []) saveTests(db, page, links);
  for (const [page, handlers] of found.handlers ?? []) {
    db.prepare("INSERT INTO meta VALUES(?,?)").run(`source:handlers:${page}`, JSON.stringify(handlers));
  }
}

function handlers(db: Database, page: number) {
  const raw = meta(db, `source:handlers:${page}`);
  return raw ? v.parse(v.record(v.string(), v.string()), JSON.parse(raw)) : {};
}

export function forgetHandler(db: Database, item: Locator) {
  const map: Record<string, string> = handlers(db, item.page_id);
  if (Object.hasOwn(map, item.intent)) {
    delete map[item.intent];
    db.prepare("UPDATE meta SET value=? WHERE key=?").run(
      JSON.stringify(map),
      `source:handlers:${item.page_id}`,
    );
  }
}

function hint(text: string) {
  return isPrivate(text) || mask(text) !== text || text.length > 180
    ? "[withheld]"
    : text.trim().replace(/\s+/g, " ");
}

export function controlHints(db: Database, page: number, limit: number) {
  const saved: Record<string, string> = handlers(db, page);
  const rows = db
    .prepare<[number, number], Locator & { seed: number; regressed: number }>(`
   SELECT *,sum(a11y_regressed) OVER () AS regressed,
     EXISTS(SELECT 1 FROM meta WHERE key='source:locator:' || page_id || ':' || intent) AS seed
     FROM locator_cache WHERE page_id=? AND ${reusableIntent} ORDER BY hit_count DESC,intent LIMIT ?`)
    .all(page, limit);
  const labels = rows.map((item) => {
    const fields = [hint(item.intent), item.seed ? "source" : "browser"];
    if (item.aria_role) fields.push(`role:${hint(item.aria_role)}:${hint(item.aria_name ?? "")}`);
    else if (item.aria_name) fields.push(`name:${hint(item.aria_name)}`);
    else if (item.stable_selector && /^(text|label):/.test(item.stable_selector))
      fields.push(hint(item.stable_selector));
    if (item.test_id) fields.push(`testid:${hint(item.test_id)}`);
    if (item.frame_chain) fields.push(`frame:${hint(item.frame_chain)}`);
    const handler = saved[item.intent];
    if (typeof handler === "string") fields.push(hint(handler));
    return fields.join(" ");
  });
  return { labels, regressed: rows[0]?.regressed ?? 0 };
}

export function frameHint(frame: string) {
  return frame ? [`frame:${hint(frame)}`] : [];
}
