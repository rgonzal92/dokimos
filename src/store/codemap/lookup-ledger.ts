import type { Database } from "better-sqlite3";

import { pageLimits } from "./types.ts";

type Finding = { id: string; title: string; severity: string; status: string; total: number };
export function findings(db: Database | undefined, route: string) {
  if (!db) return { findings: [], omitted: 0 };
  const rows = db
    .prepare<[string], Finding>(`SELECT f.finding_id id,f.title,f.severity,f.status,count(*) OVER () total
   FROM findings f JOIN finding_pages p USING(finding_id)
   WHERE p.route=? AND p.grouping!='uncertain' AND f.status IN ('OPEN','REOPENED')
   ORDER BY f.last_seen_ms DESC,f.id DESC LIMIT ${pageLimits.findings}`)
    .all(route);
  return {
    findings: rows.map(({ id, title, severity, status }) => ({ id, title, severity, status })),
    omitted: (rows[0]?.total ?? 0) - rows.length,
  };
}
