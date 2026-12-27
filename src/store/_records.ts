import { createHash, randomBytes } from "node:crypto";
import { blake3 } from "@noble/hashes/blake3.js";
import type { Database } from "better-sqlite3";
import * as v from "valibot";
import { normalizeRoute } from "../core/endpoints.ts";
import { type Finding, finding } from "../core/models.ts";
import { mask } from "../core/sanitize.ts";
import { pageBounds } from "./_bounds.ts";
import { write } from "./db.ts";
import { mappedRoute } from "./navigation.ts";

export type Store = { map: Database; ledger: Database };
export type Input = v.InferInput<typeof finding>;
export type SavedFinding = Finding & {
  finding_id: string;
  status: "OPEN" | "VERIFIED FIXED" | "REOPENED";
  first_seen_ms: number;
  last_seen_ms: number;
};

function endpoint(value: string) {
  const [verb = "", path, ...extra] = value.split(/\s+/);
  return path ? [verb.toUpperCase(), normalizeRoute(path), ...extra].join(" ") : normalizeRoute(verb);
}

function findingRoute(map: Database, value: string) {
  const [path = "", ...fragment] = mask(value).trim().split("#");
  const route = mappedRoute(map, path);
  return route && fragment.join("#") ? `${route}#${fragment.join("#")}` : route;
}

function words(value: string) {
  return value.toLowerCase().match(/[\p{L}\p{N}_]+/gu) ?? [];
}

function fingerprint(route: string | null, data: Finding, mapped: boolean) {
  if (!route) return randomBytes(32).toString("hex");
  const key = [route, data.endpoint, data.http_status, words(data.title)];
  if (mapped) key.unshift("mapped");
  const hex = Buffer.from(blake3(Buffer.from(JSON.stringify(key)))).toString("hex");
  return mapped ? `${hex}:mapped` : hex;
}

export function prepare(store: Store, input: Input) {
  const fields = Object.entries(input).map(([key, value]) => [
    key,
    typeof value === "string" ? mask(value).trim() : value,
  ]);
  const parsed = v.safeParse(finding, Object.fromEntries(fields));
  if (!parsed.success)
    throw new Error("Expected an HTTP status between 100 and 599 and valid Finding fields.");
  const data = parsed.output;
  if (!data.route || !data.severity || !data.title || !data.symptom)
    throw new Error("A route, title, symptom and severity are required.");
  const route = findingRoute(store.map, data.route);
  if (data.endpoint) data.endpoint = endpoint(data.endpoint);
  return { data, route, hash: fingerprint(route, data, !!route && isMapped(store, route)) };
}

export function digest(...parts: unknown[]) {
  return createHash("sha256").update(JSON.stringify(parts)).digest("hex");
}

export function insertFinding(store: Store, record: ReturnType<typeof prepare>, time: number, batch = "") {
  const { data, route, hash } = record;
  const fingerprint = batch ? `${digest(hash, batch)}:${hash}` : hash;
  const id = store.ledger
    .prepare<[object], string>(`
    INSERT INTO findings(finding_id,fingerprint,route,ticket_key,severity,title,symptom,endpoint,http_status,
                         screenshot_path,first_seen_ms,last_seen_ms)
    VALUES (@id,@fingerprint,@route,@ticket_key,@severity,@title,@symptom,@endpoint,@http_status,@screenshot_path,@time,@time)
    ON CONFLICT(fingerprint) DO UPDATE SET
      last_seen_ms=max(findings.last_seen_ms,excluded.last_seen_ms),severity=excluded.severity,
      screenshot_path=coalesce(excluded.screenshot_path,findings.screenshot_path)
    WHERE @legacy AND findings.symptom=excluded.symptom AND findings.ticket_key IS excluded.ticket_key
    RETURNING finding_id`)
    .pluck()
    .get({ ...data, route, id: fingerprint.slice(0, 16), fingerprint, time, legacy: Number(!batch) });
  if (!id) throw new Error("Finding conflict. Keep this observation separate in the Run Report.");
  if (route) linkPage(store, route, id);
  return id;
}

export function addFinding(store: Store, finding: Input, now = Date.now) {
  return write(store.ledger, () => insertFinding(store, prepare(store, finding), now()));
}

const rows = `SELECT f.finding_id,f.ticket_key,f.status,f.title,f.symptom,f.severity,f.endpoint,f.http_status,
   f.screenshot_path,f.first_seen_ms,f.last_seen_ms,coalesce(original.route,'Page unknown') AS route FROM findings f
   LEFT JOIN finding_pages original ON original.route=f.route AND original.finding_id=f.finding_id AND original.grouping!='uncertain'`;
const latest = " ORDER BY f.last_seen_ms DESC, f.id DESC LIMIT ? OFFSET ?";

export function getFinding({ ledger }: Store, id: string) {
  return ledger.prepare<[string], SavedFinding>(`${rows} WHERE f.finding_id=?`).get(id);
}

export function listFindings({ ledger }: Store, limit = 100, offset = 0) {
  pageBounds(limit, offset);
  return ledger.prepare<[number, number], SavedFinding>(rows + latest).all(limit, offset);
}

export function searchFindings({ ledger }: Store, query: string, limit = 100, offset = 0) {
  pageBounds(limit, offset);
  const terms = words(query)
    .map((word) => `"${word}"`)
    .join(" ");
  if (!terms) return [];
  const sql = `${rows} JOIN findings_fts ON findings_fts.rowid=f.id WHERE findings_fts MATCH ?
    ORDER BY rank, f.id DESC LIMIT ? OFFSET ?`;
  return ledger.prepare<[string, number, number], SavedFinding>(sql).all(terms, limit, offset);
}

function fixedGroups(map: Database) {
  const groups = new Set<string>();
  const sql =
    "SELECT DISTINCT route_pattern FROM pages JOIN page_nodes USING(page_id) WHERE instr(route_pattern,'?')=0";
  for (const route of map.prepare<[], string>(sql).pluck().iterate()) {
    const base = normalizeRoute(route);
    if (base !== route) groups.add(base);
  }
  return groups;
}

function isMapped({ map, ledger }: Store, route: string) {
  const base = route.split("#")[0] ?? "";
  if (!base.includes(":id")) return false;
  const sql = `SELECT 1 FROM finding_pages WHERE grouping!='initial'
   AND substr(route,1,instr(route||'#','#')-1)=? LIMIT 1`;
  return !!ledger.prepare(sql).get(base) || fixedGroups(map).has(base);
}

export function linkPage(store: Store, route: string, key: string) {
  const grouping = isMapped(store, route) ? "mapped" : "initial";
  store.ledger
    .prepare("INSERT OR IGNORE INTO finding_pages(route,finding_id,grouping) VALUES(?,?,?)")
    .run(route, key, grouping);
}

export function refreshFindingRoutes({ map, ledger }: Store) {
  const groups = fixedGroups(map);
  return write(ledger, () => {
    ledger
      .prepare(`UPDATE finding_pages SET grouping='uncertain' WHERE grouping='initial'
    AND substr(route,1,instr(route||'#','#')-1) IN (SELECT value FROM json_each(?))`)
      .run(JSON.stringify([...groups]));
    return ledger.prepare<[], string>("SELECT DISTINCT route FROM finding_pages").pluck().all();
  });
}

export function openFindingsForPage(store: Store, url: string, limit = 100, offset = 0) {
  pageBounds(limit, offset);
  const route = findingRoute(store.map, url);
  const sql = `${rows} JOIN finding_pages p ON p.finding_id=f.finding_id
   WHERE p.route=? AND p.grouping!='uncertain' AND f.status IN ('OPEN','REOPENED')${latest}`;
  return store.ledger.prepare<[string | null, number, number], SavedFinding>(sql).all(route, limit, offset);
}
