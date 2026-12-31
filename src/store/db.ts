import { spawnSync } from "node:child_process";
import { join } from "node:path";
import type { Database } from "better-sqlite3";
import { runLock } from "../core/private.ts";
import { backupDatabase, openDatabase, verifiedSnapshot } from "./_open.ts";
import type { ReadRequest } from "./_reader.ts";
import { initialize, ledgerSchema, ledgerVersion } from "./_schema.ts";
import { runReader } from "./read-process.ts";

type Wait = { upgrade?: boolean; clock?: () => number; sleep?: (milliseconds: number) => void };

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
    const version = db.pragma("user_version", { simple: true });
    if (kind === "map" && (version === 1 || version === 2 || version === 3))
      backupDatabase(db, path, `map-v${version}.db`, version);
    if (kind === "ledger" && typeof version === "number" && version > 0 && version < ledgerVersion) {
      if (!wait?.upgrade) throw new Error("Run setup to update the ledger.");
      backupDatabase(db, path, `ledger.db.v${version}.backup`, version);
    }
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

export function snapshot(ledger: string, sql: string, seconds = 0.25): Snapshot {
  const request: ReadRequest = { path: ledger, sql };
  const result = runReader(spawnSync, "_reader", JSON.stringify(request), seconds * 1000);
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

export function runLedger(workspace: string, upgrade = false) {
  const release = runLock(workspace);
  try {
    const db = connectLedger(join(workspace, ".dokimos/ledger.db"), { upgrade });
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

export function readLedger(workspace: string) {
  return verifiedSnapshot(join(workspace, ".dokimos/ledger.db"), ledgerSchema);
}
