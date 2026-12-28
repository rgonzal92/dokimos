import { complete, pageBounds, reusableIntent, rowLimit } from "./_bounds.ts";
import { controlHints, forgetHandler, frameHint, type SourceSeeds, seedEvidence } from "./_seeds.ts";

export { existingTests, unlistedTests } from "./_seeds.ts";

import { isDeepStrictEqual } from "node:util";
import type { Database } from "better-sqlite3";
import { declaredPageRoute, normalizeRoute, urlPath } from "../core/endpoints.ts";
import type { Locator } from "../core/models.ts";
import { evidenceText, shown } from "../core/sanitize.ts";
import { write } from "./db.ts";

export function pageId(db: Database, route: string | null) {
  return (
    db
      .prepare<[string | null], number>("SELECT page_id FROM pages WHERE route_pattern=?")
      .pluck()
      .get(route) ?? 0
  );
}

export function ensurePage(db: Database, pattern: string) {
  const route = declaredPageRoute(pattern);
  db.prepare("INSERT INTO pages(route_pattern) VALUES (?) ON CONFLICT DO NOTHING").run(route);
  return pageId(db, route);
}

function learnRouteSample(db: Database, route: string, url: string, source: string, now = Date.now) {
  db.prepare(`INSERT INTO route_samples VALUES(?,?,?,?)
    ON CONFLICT(route_pattern,sample_path) DO UPDATE SET source=excluded.source, updated_ms=excluded.updated_ms`).run(
    route,
    urlPath(url) || "/",
    source,
    now(),
  );
  if (source === "browser")
    db.prepare(`DELETE FROM route_samples WHERE route_pattern=? AND source='browser' AND sample_path NOT IN
      (SELECT sample_path FROM route_samples WHERE route_pattern=? AND source='browser'
       ORDER BY updated_ms DESC,sample_path LIMIT 2)`).run(route, route);
}

export function listRouteSamples(db: Database, route: string, limit = 2) {
  pageBounds(limit);
  return db
    .prepare<[string, number], string>(`SELECT sample_path FROM route_samples WHERE route_pattern=?
    ORDER BY updated_ms DESC,sample_path LIMIT ?`)
    .pluck()
    .all(route, limit);
}

export function locate(db: Database, url: string, now = Date.now) {
  return browserWrite(
    db,
    () => {
      const route = mappedRoute(db, url);
      if (route === null) return [null, 0] as const;
      learnRouteSample(db, route, url, "browser", now);
      return [route, ensurePage(db, route)] as const;
    },
    () => {
      const route = mappedRoute(db, url);
      return [route, pageId(db, route)] as const;
    },
  );
}

const declarations = "SELECT DISTINCT route_pattern FROM pages JOIN page_nodes USING(page_id) WHERE ";

function literal(db: Database, path: string, declared: boolean, ignoreCase: boolean) {
  const sql = declared ? declarations : "SELECT route_pattern FROM pages WHERE ";
  if (db.prepare(`${sql}route_pattern=? LIMIT 1`).get(path)) return path;
  if (!ignoreCase) return undefined;
  const found = db
    .prepare<[string], string>(`${sql}route_pattern=? COLLATE NOCASE LIMIT 2`)
    .pluck()
    .all(path);
  if (declared && found.length && pageId(db, path)) return path;
  return found.length > 1 ? null : found[0];
}

function matchPattern(db: Database, path: string, ignoreCase: boolean) {
  const parts = (ignoreCase ? path.toLowerCase() : path).split("/");
  const sql =
    declarations +
    `instr(route_pattern,'/:id')
    AND length(route_pattern)-length(replace(route_pattern,'/',''))=?`;
  let selected: string | undefined;
  for (const route of db
    .prepare<[number], string>(sql)
    .pluck()
    .iterate(parts.length - 1)) {
    const template = (ignoreCase ? route.toLowerCase() : route).split("/");
    if (!template.every((p, i) => p === ":id" || p === parts[i])) continue;
    if (selected) return null;
    selected = route;
  }
  return selected;
}

export function mappedRoute(db: Database, url: string, { ignoreCase = false, literalOnly = false } = {}) {
  if (literalOnly) return literal(db, declaredPageRoute(url), false, ignoreCase) ?? null;
  const path = declaredPageRoute(urlPath(url));
  const alternatives = new Set([
    url.startsWith("/") && url.includes("?") ? declaredPageRoute(url) : path,
    path,
  ]);
  for (const route of alternatives) {
    const found = literal(db, route, true, ignoreCase);
    if (found !== undefined) return found;
  }
  const match = matchPattern(db, path, ignoreCase);
  if (match !== undefined) return match;
  const saved = normalizeRoute(url);
  if (ignoreCase) {
    if (saved.includes("#")) alternatives.clear();
    for (const route of alternatives.add(saved)) {
      const found = literal(db, route, false, true);
      if (found !== undefined) return found;
    }
  }
  return saved;
}

const selectLocator =
  "SELECT page_id,intent,frame_chain,test_id,aria_role,aria_name,stable_selector FROM locator_cache";

export function getLocator(db: Database, page: number, intent: string) {
  return db
    .prepare<[number, string], Locator>(`${selectLocator} WHERE page_id=? AND intent=?`)
    .get(page, intent);
}

export function listLocators(db: Database, page: number) {
  const rows = db
    .prepare<[number], Locator>(
      `${selectLocator} WHERE page_id=? AND ${reusableIntent} ORDER BY hit_count DESC,intent LIMIT ${rowLimit + 1}`,
    )
    .all(page);
  return complete(rows);
}

export function pageFrame(db: Database, page: number) {
  return (
    db.prepare<[number], string>("SELECT frame_chain FROM pages WHERE page_id=?").pluck().get(page) ?? ""
  );
}

function learnFrame(db: Database, page: number, chain: string) {
  db.prepare("UPDATE pages SET frame_chain=? WHERE page_id=? AND frame_chain=''").run(chain, page);
  db.prepare("DELETE FROM meta WHERE key=? AND value=?").run(`source:frame:${page}`, chain);
}

function sourceKey(control: Locator) {
  return `source:locator:${control.page_id}:${control.intent}`;
}

export function isSource(db: Database, control: Locator) {
  return Boolean(db.prepare("SELECT 1 FROM meta WHERE key=?").get(sourceKey(control)));
}

function saveLocator(
  db: Database,
  control: Locator,
  time: number,
  hits = 0,
  healed = false,
  regressed = false,
) {
  const old = getLocator(db, control.page_id, control.intent);
  if (old && !isDeepStrictEqual(old, control)) forgetHandler(db, control);
  db.prepare(`INSERT INTO locator_cache
     (page_id,intent,frame_chain,test_id,aria_role,aria_name,stable_selector,updated_ms,hit_count,heal_count,a11y_regressed)
     VALUES (@page_id,@intent,@frame_chain,@test_id,@aria_role,@aria_name,@stable_selector,@time,@hits,@healed,@regressed)
     ON CONFLICT(page_id,intent) DO UPDATE SET
       frame_chain=excluded.frame_chain,test_id=excluded.test_id,aria_role=excluded.aria_role,
       aria_name=excluded.aria_name,stable_selector=excluded.stable_selector,updated_ms=excluded.updated_ms,
       hit_count=hit_count+excluded.hit_count,heal_count=heal_count+excluded.heal_count,
       a11y_regressed=max(a11y_regressed,excluded.a11y_regressed)`).run({
    ...control,
    time,
    hits,
    healed: Number(healed),
    regressed: Number(regressed),
  });
}

function adopt(db: Database, control: Locator) {
  db.prepare("DELETE FROM meta WHERE key=? OR (key=? AND value=?)").run(
    sourceKey(control),
    `source:frame:${control.page_id}`,
    control.frame_chain,
  );
}

export function commitLocator(
  db: Database,
  anchor: Locator | null,
  cached: Locator | null,
  frame?: [number, string],
  now = Date.now,
) {
  return browserWrite(
    db,
    () => {
      if (cached && !isDeepStrictEqual(getLocator(db, cached.page_id, cached.intent), cached))
        return ["unknown", cached.intent] as const;
      if (frame) learnFrame(db, ...frame);
      if (!anchor) return [null, null] as const;
      const reused = cached && !isSource(db, cached);
      const healed = !!reused && !isDeepStrictEqual(cached, anchor);
      saveLocator(db, anchor, now(), reused ? 1 : 0, healed);
      adopt(db, anchor);
      return [healed ? "healed" : reused ? "reused" : "stored", anchor.intent] as const;
    },
    () => [null, null] as const,
  );
}

export function saveEvidence(db: Database, anchor: Locator, now = Date.now): boolean {
  return browserWrite(
    db,
    () => {
      if (isSource(db, anchor)) return false;
      const previous = getLocator(db, anchor.page_id, anchor.intent);
      if (previous) return isDeepStrictEqual(previous, anchor) && canRepair(db, anchor);
      saveLocator(db, anchor, now());
      return true;
    },
    () => false,
  );
}

function retire(db: Database) {
  db.exec(`UPDATE pages SET frame_chain='' WHERE frame_chain<>'' AND
    frame_chain=(SELECT value FROM meta WHERE key='source:frame:'||page_id);
    DELETE FROM locator_cache AS c WHERE hit_count=0 AND heal_count=0 AND EXISTS(
      SELECT 1 FROM meta WHERE key='source:locator:'||c.page_id||':'||c.intent
      AND json_extract(value,'$.frame_chain')=c.frame_chain
      AND json_extract(value,'$.test_id') IS c.test_id AND json_extract(value,'$.aria_role') IS c.aria_role
      AND json_extract(value,'$.aria_name') IS c.aria_name AND json_extract(value,'$.stable_selector') IS c.stable_selector);
    DELETE FROM meta WHERE key GLOB 'source:frame:*' OR key GLOB 'source:locator:*'`);
}

export function replaceSourceSeeds(db: Database, found: SourceSeeds, stamp: number) {
  return write(db, () => {
    retire(db);
    seedEvidence(db, found, stamp);
    const put = db.prepare("INSERT INTO meta VALUES(?,?)");
    for (const [page, chain] of found.frames ?? []) {
      if (
        db.prepare("UPDATE pages SET frame_chain=? WHERE page_id=? AND frame_chain=''").run(chain, page)
          .changes
      )
        put.run(`source:frame:${page}`, chain);
    }
    let added = 0;
    for (const seed of found.controls ?? []) {
      const old = getLocator(db, seed.page_id, seed.intent);
      if (old) {
        if (!isDeepStrictEqual(old, seed)) forgetHandler(db, seed);
        continue;
      }
      saveLocator(db, seed, stamp);
      put.run(sourceKey(seed), JSON.stringify(seed));
      added++;
    }
    return added;
  });
}

function browserWrite<T, U>(db: Database, save: () => T, onBusy: () => U) {
  try {
    return write(db, save, 100);
  } catch (error) {
    if (/^SQLITE_(BUSY|LOCKED)/.test((error as NodeJS.ErrnoException).code ?? "")) return onBusy();
    throw error;
  }
}

export function canRepair(db: Database, control: Locator) {
  const query = "SELECT 1 FROM locator_cache WHERE page_id=? AND intent=? AND NOT a11y_regressed";
  return !!db.prepare(query).get(control.page_id, control.intent);
}

export function markRegressed(db: Database, control: Locator) {
  write(
    db,
    () => {
      if (isDeepStrictEqual(getLocator(db, control.page_id, control.intent), control)) {
        db.prepare("UPDATE locator_cache SET a11y_regressed=1 WHERE page_id=? AND intent=?").run(
          control.page_id,
          control.intent,
        );
        adopt(db, control);
      }
    },
    100,
  );
}

export function recordHeal(db: Database, control: Locator, regressed = false, now = Date.now) {
  write(db, () => {
    saveLocator(db, control, now(), 0, true, regressed);
    adopt(db, control);
  });
}

export function pageHints(db: Database, page: number, route: string, frame: string, baseUrl = "", limit = 0) {
  const samples = listRouteSamples(db, route, limit || 2);
  const hints = samples
    .filter((path) => shown(path) === path)
    .map((path) => {
      const safe = `/${path.replace(/^\/+/, "")}`;
      return baseUrl ? new URL(safe, baseUrl).href : safe;
    });
  const { labels, regressed } = controlHints(db, page, limit || 25);
  return [[...hints, ...frameHint(frame)], labels, regressed] as const;
}

export function pageMemories(db: Database, route: string) {
  const id = pageId(db, route);
  if (!id) return [[], false] as const;
  const [hints, labels] = pageHints(db, id, route, pageFrame(db, id));
  const all = [...hints, ...labels],
    kept: string[] = [];
  for (const line of all.slice(0, 8)) {
    if (Buffer.byteLength(evidenceText([...kept, line].join(", "))) > 320) break;
    kept.push(line);
  }
  return [kept, kept.length < all.length] as const;
}

export function refreshPages(db: Database, cited: readonly string[]) {
  db.prepare(`DELETE FROM pages WHERE frame_chain=''
   AND NOT EXISTS (SELECT 1 FROM page_nodes WHERE page_id=pages.page_id)
   AND NOT EXISTS (SELECT 1 FROM locator_cache WHERE page_id=pages.page_id)
   AND NOT EXISTS (SELECT 1 FROM route_samples WHERE route_pattern=pages.route_pattern)
   AND route_pattern NOT IN (SELECT value FROM json_each(?))`).run(JSON.stringify(cited));
}
