import { closeSync, fstatSync, lstatSync } from "node:fs";
import { dirname } from "node:path";
import { openDirectory, safeFile } from "../core/files.ts";
import { reusableIntent } from "./_bounds.ts";
import { snapshot } from "./db.ts";

const mapCounts = `
SELECT
  (SELECT count(*) FROM indexed_files) AS indexed_files,
  (SELECT count(DISTINCT page_id) FROM page_nodes) AS declared_pages,
  (SELECT count(*) FROM pages) AS stored_pages,
  (SELECT count(*) FROM route_samples WHERE source='browser') AS browser_samples,
  (SELECT count(*) FROM route_samples WHERE source='playwright') AS playwright_samples,
  (SELECT count(*) FROM pages WHERE frame_chain<>'') AS learned_frames,
  (SELECT count(*) FROM meta WHERE key GLOB 'source:locator:*') AS source_seeded_locators,
  (SELECT count(*) FROM locator_cache WHERE hit_count>0 OR heal_count>0) AS browser_verified_locators,
  (SELECT count(*) FROM locator_cache WHERE hit_count>0) AS reused_locators,
  (SELECT count(*) FROM locator_cache WHERE hit_count=0 AND ${reusableIntent}) AS unused_locators,
  (SELECT coalesce(sum(heal_count),0) FROM locator_cache WHERE heal_count>=0) AS heal_count,
  (SELECT count(*) FROM locator_cache WHERE a11y_regressed>0) AS a11y_regressed,
  (SELECT coalesce(sum(CASE WHEN json_valid(value) THEN
      CASE WHEN typeof(json_extract(value,'$[0]'))='integer'
           THEN max(json_extract(value,'$[0]'),0) ELSE 0 END
      ELSE 0 END),0) FROM meta WHERE key GLOB 'spec_tests:*') AS existing_tests,
  EXISTS(SELECT 1 FROM meta WHERE key='generation' AND value<>'') AS generation_present,
  (SELECT coalesce(max(last_synced_ms),0) FROM (
    SELECT last_synced_ms FROM indexed_files UNION ALL SELECT last_synced_ms FROM repos
  ) WHERE last_synced_ms BETWEEN 0 AND 8640000000000000) AS last_synced_ms`;

const reasons = new Set([
  "nonliteral import",
  "GraphQL parse failure",
  "no local target",
  "target excluded",
  "constructed default export unsupported",
  "outside root",
  "multiple candidates",
  "no matching export",
  "no indexed definitions",
  "exported but unindexed",
  "export cycle",
  "export limit",
  "external re-export",
  "asset import",
  "unknown",
  "unsupported project config",
  "ambiguous project",
  "Note: Git history unavailable",
  "Gap: repository unavailable",
  "ambiguous reference",
  "unresolved reference",
]);
const warningCounts = `
SELECT CASE WHEN json_extract(w.value,'$.reason') LIKE '%alias%' THEN 'alias' ELSE 'unresolved' END AS kind,
  json_extract(w.value,'$.reason') AS reason, count(*) AS total
FROM meta, json_each(CASE WHEN json_valid(meta.value) THEN meta.value ELSE '[]' END) w
WHERE meta.key='warnings' AND w.type='object' GROUP BY 1,2
UNION ALL
SELECT 'alias', CASE WHEN a.type='array' THEN json_extract(a.value,'$[2]') END, count(*)
FROM meta, json_each(CASE WHEN json_valid(meta.value) THEN meta.value ELSE '[]' END) a
WHERE meta.key='source:aliases' GROUP BY 2`;

function warnings(path: string) {
  const { rows } = snapshot(path, { sql: warningCounts, seconds: 0.5 });
  if (!rows) return;
  const out: Record<"unresolved" | "alias", Record<string, number>> = {
    unresolved: { other: 0 },
    alias: { other: 0 },
  };
  for (const { kind, reason, total } of rows) {
    if ((kind !== "unresolved" && kind !== "alias") || typeof total !== "number") return;
    const key = typeof reason === "string" && reasons.has(reason) ? reason : "other";
    const counter = out[kind];
    counter[key] = (counter[key] ?? 0) + total;
  }
  return out;
}

function check(path: string) {
  try {
    const dir = openDirectory(dirname(path));
    try {
      const folder = fstatSync(dir);
      if (folder.uid !== process.getuid?.() || folder.mode & 0o022) return "unsafe";
      const info = lstatSync(path);
      if (!info.isFile() || info.nlink !== 1) return "unsafe";
      if (!safeFile(info)) return "denied";
    } finally {
      closeSync(dir);
    }
  } catch (e) {
    const code = (e as NodeJS.ErrnoException).code;
    if (code === "ENOENT") return "missing";
    if (code === "EACCES") return "denied";
    return "unsafe";
  }
}

export function mapAudit(path: string, detail: boolean) {
  const status = check(path);
  if (status) return { status };
  const { rows, gap } = snapshot(path, detail ? { sql: mapCounts, seconds: 0.5 } : {});
  const counts = rows?.[0];
  if (
    !counts ||
    !Object.values(counts).every((n) => typeof n === "number" && Number.isSafeInteger(n) && n >= 0)
  )
    return { status: gap?.includes("deadline") ? "busy" : "unreadable" };
  const issues = detail ? warnings(path) : {};
  if (!issues) return { status: "unreadable" };
  return { status: "readable", counts, warnings: issues };
}

const ledgerCounts = `SELECT
  (SELECT count(*) FROM plans) AS saved,
  (SELECT count(*) FROM plans WHERE json_extract(details,'$.final')=1) AS finalized,
  (SELECT count(*) FROM plan_runs) AS linked_runs,
  (SELECT count(*) FROM (SELECT plan_id FROM plan_runs GROUP BY plan_id HAVING count(*)>1)) AS multi_run,
  (SELECT count(*) FROM plan_cases) AS cases,
  (SELECT count(*) FROM plan_obligations) AS obligations,
  (SELECT count(*) FROM plan_gaps) AS gaps,
  (SELECT count(*) FROM findings WHERE status='OPEN') AS open_findings,
  (SELECT count(*) FROM findings WHERE status='VERIFIED FIXED') AS verified_fixed_findings,
  (SELECT count(*) FROM findings WHERE status='REOPENED') AS reopened_findings,
  (SELECT run_id FROM runs WHERE (? IS NULL OR run_id=?) ORDER BY started_ms DESC,run_id DESC LIMIT 1) AS latest`;

function ledgerRead(path: string, sql: string, params: (string | null)[]) {
  return snapshot(path, { kind: "ledger", seconds: 0.5, sql, params }).rows;
}

export function ledgerAudit(path: string, run?: string) {
  const status = check(path);
  const empty = {
    saved: 0,
    finalized: 0,
    linked_runs: 0,
    multi_run: 0,
    unreadable: 0,
    recovery_needed: false,
  };
  const row = status ? undefined : ledgerRead(path, ledgerCounts, [run ?? null, run ?? null])?.[0];
  if (!row) return { plans: { ...empty, partial: status !== "missing" }, status: status ?? "unreadable" };
  const { latest, open_findings, reopened_findings, verified_fixed_findings, ...counts } = row;
  const findings = { open_findings, reopened_findings, verified_fixed_findings };
  const plans = { ...empty, ...counts, partial: false };
  if (typeof latest !== "string") return { plans, findings, status: "missing" };
  const rows = ledgerRead(path, "SELECT event_no,event FROM run_events WHERE run_id=? ORDER BY event_no", [
    latest,
  ]);
  if (!rows) return { plans, findings, status: "partial", latest };
  if (rows.some((r, i) => r.event_no !== i + 1)) return { plans, findings, status: "interrupted", latest };
  return {
    plans,
    findings,
    status: "readable",
    latest,
    events: rows.map((r) => JSON.parse(String(r.event))) as unknown[],
  };
}
