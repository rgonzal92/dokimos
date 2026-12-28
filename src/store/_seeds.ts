import type { Database } from "better-sqlite3";
import * as v from "valibot";
import type { Locator } from "../core/models.ts";
import { isPrivate, mask } from "../core/sanitize.ts";
import { reusableIntent } from "./_bounds.ts";
import { write } from "./db.ts";

const spec = v.tupleWithRest([v.string(), v.string()], v.union([v.number(), v.string()]));
type Spec = v.InferOutput<typeof spec>;

type Owned = { owner?: number; handler?: string };
export type SourceSeeds = {
  frames?: ReadonlyMap<number, string>;
  controls?: readonly (Locator & Owned)[];
  components?: readonly { owner: number; control: Locator }[];
  samples?: ReadonlyMap<string, number>;
  tests?: ReadonlyMap<number, readonly Spec[]>;
  pageObjects?: ReadonlyMap<number, readonly string[]>;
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

function seedEvidence(db: Database, found: SourceSeeds, stamp: number) {
  db.exec(`DELETE FROM route_samples WHERE source='playwright';
   UPDATE pages SET page_objects=NULL WHERE page_objects IS NOT NULL;
   DELETE FROM meta WHERE key GLOB 'spec_*'`);
  const insert = db.prepare("INSERT OR IGNORE INTO route_samples VALUES(?,?,'playwright',?)");
  for (const [sample, page] of found.samples ?? []) insert.run(page, sample, stamp);
  for (const [page, links] of found.tests ?? []) saveTests(db, page, links);
  const objects = db.prepare("UPDATE pages SET page_objects=? WHERE page_id=?");
  for (const [page, names] of found.pageObjects ?? []) objects.run(JSON.stringify(names), page);
}

type Link = { locator_id: number; owner_node_id: number | null };
export function linkedLocator(db: Database, { page_id, intent }: Locator) {
  return db
    .prepare<[number, string], Link>(
      `SELECT locator_id,owner_node_id FROM page_locators p JOIN locator_cache USING(locator_id)
      WHERE page_id=? AND p.intent=?`,
    )
    .get(page_id, intent);
}
export function addLocator(db: Database, control: Locator, owner: number | null, source = false) {
  const { intent, test_id, aria_role, aria_name, stable_selector } = control;
  const { lastInsertRowid } = db
    .prepare(`INSERT INTO locator_cache(owner_node_id,from_source,intent,test_id,aria_role,aria_name,stable_selector)
      VALUES(?,?,?,?,?,?,?)`)
    .run(owner, Number(source), intent, test_id, aria_role, aria_name, stable_selector);
  return Number(lastInsertRowid);
}
export function discardUnused(db: Database, id: number) {
  db.prepare(`DELETE FROM locator_cache WHERE locator_id=? AND NOT from_source
    AND NOT EXISTS (SELECT 1 FROM page_locators WHERE page_locators.locator_id=locator_cache.locator_id)`).run(
    id,
  );
}

function retire(db: Database) {
  db.exec(`UPDATE pages SET frame_chain='',frame_from_source=0 WHERE frame_from_source;
    DELETE FROM page_locators WHERE seeded AND NOT hit_count AND NOT heal_count;
    DELETE FROM locator_cache WHERE locator_id NOT IN (SELECT locator_id FROM page_locators);
    UPDATE locator_cache SET from_source=0,owner_node_id=NULL`);
}

function identity({ intent, test_id, aria_role, aria_name, stable_selector }: Locator, owner?: number) {
  return JSON.stringify([owner, intent, test_id, aria_role, aria_name, stable_selector]);
}

function attach(db: Database, seed: Locator & Owned, source: number, stamp: number) {
  const { page_id, intent, frame_chain, owner = null, handler = null } = seed;
  const learned = linkedLocator(db, seed);
  if (!learned) {
    db.prepare(`INSERT INTO page_locators(page_id,intent,locator_id,frame_chain,seeded,handler,updated_ms)
      VALUES(?,?,?,?,1,?,?)`).run(page_id, intent, source, frame_chain, handler, stamp);
    return 1;
  }
  const { changes } = db
    .prepare(`UPDATE page_locators SET locator_id=?,handler=? WHERE page_id=? AND intent=? AND EXISTS (
      SELECT 1 FROM locator_cache a, locator_cache b WHERE a.locator_id=? AND b.locator_id=?
      AND a.test_id IS b.test_id AND a.aria_role IS b.aria_role AND a.aria_name IS b.aria_name
      AND a.stable_selector IS b.stable_selector)`)
    .run(source, handler, page_id, intent, source, learned.locator_id);
  if (changes) discardUnused(db, learned.locator_id);
  else {
    db.prepare("UPDATE page_locators SET handler=NULL WHERE page_id=? AND intent=?").run(page_id, intent);
    db.prepare("UPDATE locator_cache SET owner_node_id=? WHERE locator_id=?").run(owner, learned.locator_id);
  }
  return 0;
}

export function replaceSourceSeeds(db: Database, found: SourceSeeds, stamp: number) {
  return write(db, () => {
    retire(db);
    seedEvidence(db, found, stamp);
    const frame = db.prepare(
      "UPDATE pages SET frame_chain=?,frame_from_source=1 WHERE page_id=? AND frame_chain=''",
    );
    for (const [page, chain] of found.frames ?? []) frame.run(chain, page);
    const saved = new Map<string, number>();
    for (const { owner, control } of found.components ?? [])
      saved.set(identity(control, owner), addLocator(db, control, owner, true));
    let added = 0;
    for (const seed of found.controls ?? []) {
      const key = identity(seed, seed.owner);
      const source = saved.get(key) ?? addLocator(db, seed, seed.owner ?? null, true);
      saved.set(key, source);
      added += attach(db, seed, source, stamp);
    }
    return added;
  });
}

function hint(text: string) {
  return isPrivate(text) || mask(text) !== text || text.length > 180
    ? "[withheld]"
    : text.trim().replace(/\s+/g, " ");
}

type Hint = Locator & { seeded: number; handler: string | null; regressed: number };
export function controlHints(db: Database, page: number, limit: number) {
  const rows = db
    .prepare<[number, number], Hint>(`
   SELECT p.*,test_id,aria_role,aria_name,stable_selector,sum(a11y_regressed) OVER () AS regressed
     FROM page_locators p JOIN locator_cache USING(locator_id)
     WHERE page_id=? AND p.${reusableIntent} ORDER BY hit_count DESC,p.intent LIMIT ?`)
    .all(page, limit);
  const labels = rows.map((item) => {
    const fields = [hint(item.intent), item.seeded ? "source" : "browser"];
    if (item.aria_role) fields.push(`role:${hint(item.aria_role)}:${hint(item.aria_name ?? "")}`);
    else if (item.aria_name) fields.push(`name:${hint(item.aria_name)}`);
    else if (item.stable_selector && /^(text|label):/.test(item.stable_selector))
      fields.push(hint(item.stable_selector));
    if (item.test_id) fields.push(`testid:${hint(item.test_id)}`);
    if (item.frame_chain) fields.push(`frame:${hint(item.frame_chain)}`);
    if (item.handler) fields.push(hint(item.handler));
    return fields.join(" ");
  });
  return { labels, regressed: rows[0]?.regressed ?? 0 };
}

export function frameHint(frame: string) {
  return frame ? [`frame:${hint(frame)}`] : [];
}
