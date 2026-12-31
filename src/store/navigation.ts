import { owners, pageBounds, reusableIntent, savedOwner, sourceOnly } from "./_bounds.ts";
import { addLocator, controlHints, discardUnused, frameHint, linkedLocator } from "./_seeds.ts";

export { existingTests, replaceSourceSeeds } from "./_seeds.ts";

import { isDeepStrictEqual } from "node:util";
import type { Database } from "better-sqlite3";
import { declaredPageRoute, normalizeRoute, urlPath } from "../core/endpoints.ts";
import type { Locator } from "../core/models.ts";
import { evidenceText, isPrivate, shown } from "../core/sanitize.ts";
import { write } from "./db.ts";

function lookupPage(db: Database) {
  return db.prepare<[string | null], number>("SELECT page_id FROM pages WHERE route_pattern=?").pluck();
}

export function pageId(db: Database, route: string | null) {
  return lookupPage(db).get(route) ?? 0;
}

export function pageWriter(db: Database) {
  const insert = db.prepare("INSERT INTO pages(route_pattern) VALUES (?) ON CONFLICT DO NOTHING");
  const lookup = lookupPage(db);
  return (pattern: string) => {
    const route = declaredPageRoute(pattern);
    insert.run(route);
    return lookup.get(route) ?? 0;
  };
}

function ensurePage(db: Database, pattern: string) {
  return pageWriter(db)(pattern);
}

function learnRouteSample(db: Database, page: number, url: string, now = Date.now) {
  if (sourceOnly(db)) return;
  db.prepare(`INSERT INTO route_samples VALUES(?,?,'browser',?)
    ON CONFLICT(page_id,sample_path) DO UPDATE SET source=excluded.source,updated_ms=excluded.updated_ms`).run(
    page,
    urlPath(url) || "/",
    now(),
  );
  db.prepare(`DELETE FROM route_samples WHERE page_id=? AND source='browser' AND sample_path NOT IN
    (SELECT sample_path FROM route_samples WHERE page_id=? AND source='browser'
     ORDER BY updated_ms DESC,sample_path LIMIT 2)`).run(page, page);
}

function listRouteSamples(db: Database, route: string, limit = 2) {
  pageBounds(limit);
  return db
    .prepare<[string, number], string>(`SELECT sample_path FROM route_samples JOIN pages USING(page_id)
    WHERE route_pattern=? ${sourceOnly(db) ? "AND source!='browser'" : ""} ORDER BY updated_ms DESC,sample_path LIMIT ?`)
    .pluck()
    .all(route, limit);
}

export function visit(db: Database, url: string) {
  const route = url ? mappedRoute(db, url) : null;
  return [route, route ? pageId(db, route) : 0, url] as const;
}

type Visit = ReturnType<typeof visit>;

function learnAt<T>(db: Database, [route, id, url]: Visit, save: (page: number) => T | null) {
  return browserWrite(
    db,
    () => {
      if (sourceOnly(db) || !route || mappedRoute(db, url) !== route || (id && id !== pageId(db, route)))
        return null;
      const page = id || ensurePage(db, route);
      const result = save(page);
      if (result !== null) learnRouteSample(db, page, url);
      return result;
    },
    () => undefined,
  );
}

export function locate(db: Database, url: string, now = Date.now) {
  return browserWrite(
    db,
    () => {
      const route = mappedRoute(db, url);
      if (route === null) return [null, 0] as const;
      const page = ensurePage(db, route);
      learnRouteSample(db, page, url, now);
      return [route, page] as const;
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

function variants(url: string, path: string) {
  const parsed = URL.parse(url, "https://local.invalid");
  const alternatives = new Set<string>();
  if (url.startsWith("/") && url.includes("?") && !isPrivate(url)) alternatives.add(declaredPageRoute(url));
  if (parsed) {
    const { search, hash } = parsed;
    for (const suffix of [search + hash, search, hash]) {
      if (suffix && suffix.length <= 256 && !isPrivate(suffix) && /^[?#][\w.:/=&?#-]+$/.test(suffix))
        alternatives.add(path + suffix);
    }
  }
  return alternatives.add(path);
}
export function browserRoute(db: Database, url: string, ignoreCase = false) {
  const path = declaredPageRoute(urlPath(url));
  const alternatives = variants(url, path);
  for (const route of alternatives) {
    const found = literal(db, route, true, ignoreCase);
    if (found !== undefined) return { route: found, declared: found !== null };
  }
  const pattern = matchPattern(db, path, ignoreCase);
  if (pattern !== undefined) return { route: pattern, declared: pattern !== null };
  const saved = normalizeRoute(URL.canParse(url) ? urlPath(url) : url);
  if (ignoreCase) {
    if (saved.includes("#")) alternatives.clear();
    for (const route of alternatives.add(saved)) {
      const found = literal(db, route, false, true);
      if (found !== undefined) return { route: found, declared: false };
    }
  }
  return { route: saved, declared: false };
}

export function mappedRoute(db: Database, url: string, { ignoreCase = false, literalOnly = false } = {}) {
  if (literalOnly) return literal(db, declaredPageRoute(url), false, ignoreCase) ?? null;
  return browserRoute(db, url, ignoreCase).route;
}

const fields = "page_id,p.intent,area,frame_chain,test_id,aria_role,aria_name,stable_selector";
const links = "FROM page_locators p JOIN locator_cache USING(locator_id)";
const selectLocator = `SELECT ${fields} ${links}`;

function normalized(row: Locator) {
  if (row.area === null) delete row.area;
  return row;
}
export function getLocator(db: Database, page: number, intent: string, historical = false) {
  if (!page) return;
  const row = db
    .prepare<[number, string], Locator>(
      `${selectLocator} WHERE page_id=? AND p.intent=? ${!historical && sourceOnly(db) ? "AND seeded" : ""}`,
    )
    .get(page, intent);
  return row && normalized(row);
}

export function intentNames(db: Database, page: number) {
  if (!page) return [];
  return db
    .prepare<[number], string>(
      `SELECT intent FROM page_locators WHERE page_id=? AND ${reusableIntent} ${sourceOnly(db) ? "AND seeded" : ""}
       ORDER BY hit_count DESC,intent LIMIT 25`,
    )
    .pluck()
    .all(page);
}

export function pageFrame(db: Database, page: number) {
  if (!page) return "";
  return (
    db
      .prepare<[number], string>(`SELECT ${frameColumn(db)} FROM pages WHERE page_id=?`)
      .pluck()
      .get(page) ?? ""
  );
}

function learnFrame(db: Database, page: number, chain: string) {
  db.prepare(`UPDATE pages SET frame_chain=?,frame_from_source=0
    WHERE page_id=? AND frame_chain IN ('',?)`).run(chain, page, chain);
}

export function isSource(db: Database, control: Locator) {
  return Boolean(
    db
      .prepare("SELECT 1 FROM page_locators WHERE page_id=? AND intent=? AND seeded")
      .get(control.page_id, control.intent),
  );
}

function saveLocator(db: Database, control: Locator, time: number, hits = 0) {
  const same = isDeepStrictEqual(getLocator(db, control.page_id, control.intent), control);
  const { locator_id = 0, owner_node_id = null } = linkedLocator(db, control) ?? {};
  db.prepare(`INSERT INTO page_locators
     (page_id,intent,locator_id,area,frame_chain,updated_ms,hit_count,a11y_regressed)
     VALUES (@page_id,@intent,@locator,@area,@frame_chain,@time,@hits,0)
     ON CONFLICT(page_id,intent) DO UPDATE SET
       locator_id=excluded.locator_id,area=excluded.area,frame_chain=excluded.frame_chain,
       handler=CASE WHEN @same THEN handler END,updated_ms=excluded.updated_ms,
       hit_count=hit_count+excluded.hit_count`).run({
    ...control,
    area: control.area ?? null,
    locator: same ? locator_id : addLocator(db, control, owner_node_id),
    time,
    hits,
    same: Number(same),
  });
  if (!same) discardUnused(db, locator_id);
}

function adopt(db: Database, control: Locator) {
  db.prepare("UPDATE page_locators SET seeded=0 WHERE page_id=? AND intent=?").run(
    control.page_id,
    control.intent,
  );
  db.prepare("UPDATE pages SET frame_from_source=0 WHERE page_id=? AND frame_chain=?").run(
    control.page_id,
    control.frame_chain,
  );
}

function compatible(old: Locator, anchor: Locator) {
  return isDeepStrictEqual({ ...old, area: old.area ?? anchor.area }, { ...anchor, area: anchor.area });
}
export function canSave(db: Database, anchor: Locator, cached: Locator | null, pending?: Locator) {
  const old = pending ?? cached ?? getLocator(db, anchor.page_id, anchor.intent);
  if (!old) return true;
  if (old.area) return old.area === anchor.area;
  return !anchor.area || !!cached || isSource(db, old) || compatible(old, anchor);
}
function commitLocator(
  db: Database,
  anchor: Locator | null,
  cached: Locator | null,
  frame?: [number, string],
) {
  return browserWrite(
    db,
    () => {
      if (cached && !isDeepStrictEqual(getLocator(db, cached.page_id, cached.intent), cached))
        return ["unknown", cached.intent] as const;
      if (anchor && !canSave(db, anchor, cached)) return ["unknown", anchor.intent] as const;
      if (frame) learnFrame(db, ...frame);
      if (!anchor) return [null, null] as const;
      const reused = cached && !isSource(db, cached);
      const healed = !!reused && !compatible(cached, anchor);
      saveLocator(db, anchor, Date.now(), reused ? 1 : 0);
      adopt(db, anchor);
      return [healed ? "healed" : reused ? "reused" : "stored", anchor.intent] as const;
    },
    () => [null, null] as const,
  );
}

function association(db: Database, page: number, intent: string) {
  if (!page) return;
  type Row = Locator & { seeded: number; a11y_regressed: number; owner_node_id: number | null };
  const row = db
    .prepare<[number, string], Row>(
      `SELECT ${fields},seeded,a11y_regressed,owner_node_id ${links} WHERE page_id=? AND p.intent=?`,
    )
    .get(page, intent);
  if (!row) return;
  const { seeded, a11y_regressed, owner_node_id, ...locator } = row;
  return { locator: normalized(locator), seeded, a11y_regressed, owner_node_id };
}

export function rememberControl(
  db: Database,
  location: Visit,
  { anchor, cached, frame }: { anchor: Locator | null; cached: Locator | null; frame?: [number, string] },
  pending?: Locator,
) {
  if (sourceOnly(db)) return () => undefined;
  const owner = owners.get(db);
  const old = anchor ? association(db, location[1], anchor.intent) : undefined;
  return () => {
    if (owners.get(db) !== owner) return;
    const outcome = learnAt(db, location, (page) => {
      const bind = (item: Locator) => ({ ...item, page_id: page });
      if (anchor) {
        const current = association(db, page, anchor.intent);
        if (pending) {
          if (current?.seeded || !isDeepStrictEqual(current?.locator, bind(pending))) return null;
        } else if (!isDeepStrictEqual(current, old)) return null;
      }
      const result = commitLocator(
        db,
        anchor && bind(anchor),
        cached && bind(cached),
        frame && [page, frame[1]],
      );
      return result[0] === "unknown" ? null : result;
    });
    return outcome === null && anchor ? (["unknown", anchor.intent] as const) : outcome;
  };
}

export function rememberEvidence(db: Database, location: Visit, anchor: Locator) {
  return learnAt(db, location, (page) => saveEvidence(db, { ...anchor, page_id: page }) || null);
}

function saveEvidence(db: Database, anchor: Locator): boolean {
  return browserWrite(
    db,
    () => {
      if (isSource(db, anchor)) return false;
      const previous = getLocator(db, anchor.page_id, anchor.intent);
      if (previous) {
        if (!canRepair(db, anchor)) return false;
        if (!anchor.area || previous.area) return isDeepStrictEqual(previous, anchor);
        if (!compatible(previous, anchor)) return false;
      }
      saveLocator(db, anchor, Date.now());
      return true;
    },
    () => false,
  );
}

export function commitBurst<T>(db: Database, pending: (() => T)[]) {
  if (!pending.length) return [];
  return browserWrite(
    db,
    () => pending.map((commit) => commit()),
    () => undefined,
  );
}

function browserWrite<T, U>(db: Database, save: () => T, onBusy: () => U) {
  if (db.inTransaction) return save();
  try {
    return write(db, save, 100);
  } catch (error) {
    if (/^SQLITE_(BUSY|LOCKED)/.test((error as NodeJS.ErrnoException).code ?? "")) return onBusy();
    throw error;
  }
}

export function canRepair(db: Database, control: Locator) {
  const query = "SELECT 1 FROM page_locators WHERE page_id=? AND intent=? AND NOT a11y_regressed";
  return !!db.prepare(query).get(control.page_id, control.intent);
}

export function markRegressed(db: Database, control: Locator) {
  write(
    db,
    () => {
      if (!sourceOnly(db) && isDeepStrictEqual(getLocator(db, control.page_id, control.intent), control)) {
        db.prepare("UPDATE page_locators SET a11y_regressed=1 WHERE page_id=? AND intent=?").run(
          control.page_id,
          control.intent,
        );
        adopt(db, control);
      }
    },
    100,
  );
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
   AND NOT EXISTS (SELECT 1 FROM page_locators WHERE page_id=pages.page_id)
   AND NOT EXISTS (SELECT 1 FROM route_samples WHERE page_id=pages.page_id)
   AND route_pattern NOT IN (SELECT value FROM json_each(?))`).run(JSON.stringify(cited));
}

function renew(db: Database, owner: string, context: string, reviewed?: () => boolean) {
  db.prepare(`INSERT OR IGNORE INTO meta VALUES('browser_scope',CASE WHEN
    EXISTS(SELECT 1 FROM page_locators WHERE NOT seeded AND ${reusableIntent}) OR
    EXISTS(SELECT 1 FROM route_samples WHERE source='browser') OR
    EXISTS(SELECT 1 FROM pages WHERE frame_chain!='' AND NOT frame_from_source)
    THEN 'unbound' ELSE ? END)`).run(owner);
  const old = savedOwner(db);
  if (old === owner) return true;
  if (!old || (old !== "unbound" && !old.startsWith(`[${JSON.stringify(context)},`)) || !reviewed?.())
    return false;
  db.exec(`UPDATE page_locators SET seeded=1,hit_count=0,a11y_regressed=0,area=NULL,frame_chain=''
    WHERE NOT seeded AND locator_id IN (SELECT locator_id FROM locator_cache WHERE from_source);
    DELETE FROM page_locators WHERE NOT seeded AND ${reusableIntent};
    DELETE FROM locator_cache WHERE NOT from_source AND NOT EXISTS
      (SELECT 1 FROM page_locators p WHERE p.locator_id=locator_cache.locator_id);
    DELETE FROM route_samples WHERE source='browser';
    UPDATE pages SET frame_chain='' WHERE NOT frame_from_source`);
  db.prepare("UPDATE meta SET value=? WHERE key='browser_scope'").run(owner);
  return true;
}

export function navigationScope(
  db: Database,
  context: string,
  build: string,
  live = false,
  reviewed?: () => boolean,
) {
  owners.set(db, "");
  if (!context || !build || !(db.readonly || live)) return;
  const owner = JSON.stringify([context, build]);
  if (savedOwner(db) === owner || (!db.readonly && write(db, () => renew(db, owner, context, reviewed), 50)))
    owners.set(db, owner);
}
export function frameColumn(db: Database) {
  return sourceOnly(db) ? "CASE WHEN frame_from_source THEN frame_chain ELSE '' END" : "frame_chain";
}
export function hasBrowserScope(db: Database) {
  return savedOwner(db) !== undefined;
}
