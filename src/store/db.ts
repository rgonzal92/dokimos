import { spawnSync } from "node:child_process";
import { join } from "node:path";
import type { Database } from "better-sqlite3";
import { runLock } from "../core/private.ts";
import { openDatabase } from "./_open.ts";
import type { ReadRequest } from "./_reader.ts";
import { initialize } from "./_schema.ts";
import { runReader } from "./read-process.ts";

type Wait = { clock?: () => number; sleep?: (milliseconds: number) => void };

function pause(milliseconds: number) {
  Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, milliseconds);
}

function enableWal(db: Database, { clock = () => performance.now(), sleep = pause }: Wait = {}) {
  const deadline = clock() + 5000;
  db.pragma("busy_timeout=0");
  while (true) {
    try {
      if (db.pragma("journal_mode=WAL", { simple: true }) !== "wal")
        throw new Error("SQLite WAL mode unavailable");
      break;
    } catch (error) {
      const remaining = deadline - clock();
      const code = (error as NodeJS.ErrnoException).code;
      if ((code !== "SQLITE_BUSY" && code !== "SQLITE_BUSY_RECOVERY") || remaining <= 0) throw error;
      sleep(Math.min(remaining, 10));
    }
  }
  db.pragma("busy_timeout=5000");
}

function connect(path: string, kind: "map" | "ledger", wait?: Wait) {
  const db = openDatabase(path);
  try {
    db.pragma("foreign_keys=ON");
    db.pragma("recursive_triggers=ON");
    db.pragma("trusted_schema=OFF");
    enableWal(db, wait);
    db.pragma(kind === "map" ? "synchronous=NORMAL" : "synchronous=FULL");
    initialize(db, kind);
    return db;
  } catch (error) {
    db.close();
    throw error;
  }
}

export function connectMap(path: string, wait?: Wait) {
  return connect(path, "map", wait);
}
export function connectLedger(path: string, wait?: Wait) {
  return connect(path, "ledger", wait);
}

type Snapshot = { rows: Record<string, unknown>[]; gap?: never } | { gap: string; rows?: never };
type SnapshotOptions = Pick<ReadRequest, "sql" | "params"> & { kind?: "map" | "ledger"; seconds?: number };

export function snapshot(
  path: string,
  { seconds = 0.25, kind = "map", ...query }: SnapshotOptions = {},
  run = spawnSync,
): Snapshot {
  const input = JSON.stringify({ path, kind, ...query });
  if (!Number.isFinite(seconds) || seconds <= 0 || seconds > 60 || Buffer.byteLength(input) > 1048576)
    return { gap: "Gap: Invalid read request." };
  const result = runReader(run, "_reader", input, Math.ceil(seconds * 1000));
  if ((result.error as NodeJS.ErrnoException | undefined)?.code === "ETIMEDOUT")
    return { gap: "Gap: Read deadline exceeded." };
  if (result.status !== 0) return { gap: "Gap: Could not read the saved database." };
  return JSON.parse(result.stdout);
}

export function write<T>(db: Database, save: () => T, busyMs?: number): T {
  const transaction = db.transaction(save);
  if (busyMs === undefined) return transaction.immediate();
  const previous = Number(db.pragma("busy_timeout", { simple: true }));
  try {
    db.pragma(`busy_timeout=${Math.max(0, Math.floor(busyMs))}`);
    return transaction.immediate();
  } finally {
    db.pragma(`busy_timeout=${previous}`);
  }
}

export function runLedger(workspace: string) {
  const release = runLock(workspace);
  try {
    const db = connectLedger(join(workspace, ".dokimos/ledger.db"));
    return {
      db,
      close() {
        try {
          db.close();
        } finally {
          release();
        }
      },
    };
  } catch (e) {
    release();
    throw e;
  }
}
