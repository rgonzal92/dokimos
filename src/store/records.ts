import type { Database } from "better-sqlite3";
import { activity, type Decision, type Observation } from "../core/report/index.ts";
import { write } from "./db.ts";
import { rememberLocations } from "./facts.ts";

type CreatedRecord = {
  run_id: string;
  record_id: string;
  endpoint: string;
  version: string;
  operation: string;
  created_ms: number;
  cleaned_up_ms: number | null;
  conflict_note: string;
};

export function recordCreated(
  db: Database,
  entry: Omit<CreatedRecord, "cleaned_up_ms" | "conflict_note">,
): void {
  write(db, () => {
    db.prepare(
      `INSERT OR IGNORE INTO created_records
       (run_id, record_id, endpoint, version, operation, created_ms, cleaned_up_ms, conflict_note)
       VALUES (?, ?, ?, ?, ?, ?, NULL, '')`,
    ).run(entry.run_id, entry.record_id, entry.endpoint, entry.version, entry.operation, entry.created_ms);
  });
}

export function ownedRecords(db: Database, runId: string, limit = 200) {
  const cap = Math.min(Math.max(1, limit), 500);
  const rows = db
    .prepare<[string, number], CreatedRecord>(
      "SELECT * FROM created_records WHERE run_id = ? ORDER BY created_ms ASC, record_id ASC LIMIT ?",
    )
    .all(runId, cap + 1);
  return { records: rows.slice(0, cap), truncated: rows.length > cap };
}

export function isOwnedRecord(db: Database, runId: string, recordId: string): CreatedRecord | undefined {
  return db
    .prepare<[string, string], CreatedRecord>(
      "SELECT * FROM created_records WHERE run_id = ? AND record_id = ? AND cleaned_up_ms IS NULL",
    )
    .get(runId, recordId);
}

export function markCleanedUp(
  db: Database,
  input: {
    run_id: string;
    record_id: string;
    current_version?: string;
    observed_operation?: string;
    now?: number;
  },
): { cleaned: boolean; conflict: boolean; reason: string } {
  return write(db, () => {
    const row = isOwnedRecord(db, input.run_id, input.record_id);
    if (!row) return { cleaned: false, conflict: true, reason: "Record ownership not established." };
    if (!row.version.trim() || !input.current_version?.trim() || input.current_version !== row.version) {
      const reason = !row.version.trim()
        ? "Stored record version missing; skipped automatic cleanup."
        : input.current_version?.trim()
          ? "Concurrent modification detected (version mismatch); skipped automatic cleanup."
          : "Version unavailable; skipped automatic cleanup.";
      db.prepare("UPDATE created_records SET conflict_note = ? WHERE run_id = ? AND record_id = ?").run(
        reason,
        input.run_id,
        input.record_id,
      );
      return { cleaned: false, conflict: true, reason };
    }
    if (!input.observed_operation?.trim() || input.observed_operation === row.operation)
      return { cleaned: false, conflict: true, reason: "A verified deletion receipt is required." };
    db.prepare(
      "UPDATE created_records SET cleaned_up_ms = ?, conflict_note = '' WHERE run_id = ? AND record_id = ?",
    ).run(input.now ?? Date.now(), input.run_id, input.record_id);
    return { cleaned: true, conflict: false, reason: "" };
  });
}

export function applyObservation(
  db: Database,
  run_id: string,
  receipt: Observation,
  live: NonNullable<Decision["live"]>,
) {
  const endpoint = live.route;
  if (!receipt.ownership) return rememberLocations(db, live, receipt, !activity(receipt).length);
  const proof = receipt.ownership;
  if (
    !receipt.live_checked ||
    receipt.error ||
    receipt.image_gap ||
    !receipt.counts ||
    activity(receipt).length
  )
    return;
  const { record_id, version, operation, kind } = proof;
  if (kind === "create")
    recordCreated(db, { run_id, record_id, version, operation, endpoint, created_ms: Date.now() });
  else if (isOwnedRecord(db, run_id, record_id)?.endpoint === endpoint)
    markCleanedUp(db, { run_id, record_id, current_version: version, observed_operation: operation });
}
