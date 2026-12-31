import type { Database } from "better-sqlite3";

import type { factScope } from "../facts.ts";
import { pageLimits } from "./types.ts";

type Finding = { id: string; title: string; severity: string; status: string; total: number };

const allFailuresInScope = `AND EXISTS(SELECT 1 FROM finding_batches b WHERE b.finding_id=f.finding_id AND NOT b.verified)
 AND NOT EXISTS (
   SELECT 1 FROM finding_batches b WHERE b.finding_id=f.finding_id AND NOT b.verified
   AND NOT EXISTS(SELECT 1 FROM run_events e WHERE e.run_id=substr(b.batch,16)
     AND json_extract(e.event,'$.began.binding.batch')=b.batch
     AND json_extract(e.event,'$.kind')='observation'
     AND json_extract(e.event,'$.live_checked')=1
     AND json_extract(e.event,'$.route')=b.route
     AND json_extract(e.event,'$.memory_scope')=?
     AND json_extract(e.event,'$.began.binding.revision')=?
     AND json_extract(e.event,'$.began.binding.environment')=?))`;
const unscoped = `AND NOT EXISTS (
 SELECT 1 FROM finding_batches b JOIN run_events e ON e.run_id=substr(b.batch,16)
 WHERE b.finding_id=f.finding_id AND json_extract(e.event,'$.began.binding.batch')=b.batch
 AND json_extract(e.event,'$.memory_scope') IS NOT NULL)`;
export function findings(db: Database | undefined, route: string, scope?: ReturnType<typeof factScope>) {
  if (!db) return { findings: [], omitted: 0 };
  const params = scope?.context ? [scope.context, scope.build, scope.environment] : [];
  const rows = db
    .prepare<string[], Finding>(`SELECT f.finding_id id,f.title,f.severity,f.status,count(*) OVER () total
   FROM findings f JOIN finding_pages p USING(finding_id)
   WHERE p.route=? AND p.grouping!='uncertain' AND f.status IN ('OPEN','REOPENED')
   ${params.length ? allFailuresInScope : unscoped}
   ORDER BY f.last_seen_ms DESC,f.id DESC LIMIT ${pageLimits.findings}`)
    .all(route, ...params);
  return {
    findings: rows.map(({ id, title, severity, status }) => ({ id, title, severity, status })),
    omitted: (rows[0]?.total ?? 0) - rows.length,
  };
}
