import type { Database } from "better-sqlite3";
import { batchRun, ensure, isIdentifier } from "../core/report/index.ts";
import { atRunPosition, runSnapshot } from "./report.ts";

function exists(db: Database, name: string) {
  return !!db
    .prepare(`SELECT 1 FROM runs WHERE run_id=?
    UNION ALL SELECT 1 FROM run_events WHERE run_id=? LIMIT 1`)
    .get(name, name);
}
function references(db: Database, names: string[], explicit: boolean) {
  const groups = new Map<string, string[]>();
  const absent: string[] = [];
  for (const name of new Set(names)) {
    const suffix = explicit ? batchRun(name) : undefined;
    const literal = isIdentifier(name);
    const batch = suffix !== undefined && (!literal || !exists(db, name));
    if (batch && literal) absent.push(name);
    const run = batch ? suffix : name;
    const aliases = groups.get(run) ?? [];
    if (batch) aliases.push(name);
    groups.set(run, aliases);
  }
  return { groups, absent };
}
export function priorRuns(
  db: Database,
  names: string[],
  explicit: boolean,
  visit: (run: string, snapshot: ReturnType<typeof runSnapshot>) => void,
) {
  const positions = new Map<string, number>();
  const registered = db.prepare("SELECT 1 FROM runs WHERE run_id=? AND started_ms=? AND link IS ?");
  const { groups, absent } = references(db, names, explicit);
  for (const [run, batches] of groups) {
    const snapshot = runSnapshot(db, run);
    const { started_ms, plan_link } = snapshot.start;
    ensure(
      registered.get(run, started_ms, plan_link || null),
      "Incomplete prior Run Report. Check the journal.",
    );
    ensure(
      batches.every((batch) => snapshot.batches.has(batch)),
      "Batch not issued by this run. Copy the full batch ID from the Run Report.",
    );
    positions.set(run, snapshot.length);
    visit(run, snapshot);
  }
  return () => {
    const changed = "Prior evidence changed. Recompute with --next-batch.";
    for (const [run, length] of positions) ensure(atRunPosition(db, run, length), changed);
    for (const name of absent) ensure(!exists(db, name), changed);
  };
}
