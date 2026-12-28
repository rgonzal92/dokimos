import { execFile } from "node:child_process";
import { hash } from "node:crypto";
import {
  chmodSync,
  existsSync,
  linkSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  statSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { promisify } from "node:util";
import Database from "better-sqlite3";
import * as fc from "fast-check";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { connectLedger, connectMap, snapshot, write } from "../src/store/db.ts";
import { verifyRuntime } from "../src/store/runtime.ts";

let dir: string, mapPath: string, ledgerPath: string;
beforeEach(() => {
  dir = mkdtempSync(join(tmpdir(), "dokimos-store-"));
  mapPath = join(dir, "map.db");
  ledgerPath = join(dir, "ledger.db");
});
afterEach(() => rmSync(dir, { recursive: true, force: true }));

test("map search stems words, tracks edits and removes deleted source files", () => {
  const db = connectMap(mapPath);
  try {
    expect(statSync(mapPath).mode & 0o777).toBe(0o600);
    expect(db.pragma("journal_mode", { simple: true })).toBe("wal");
    expect(db.pragma("synchronous", { simple: true })).toBe(1);
    db.exec(`INSERT INTO repos(repo_id,root,role) VALUES('web','.','frontend');
      INSERT INTO indexed_files VALUES('web','a.ts','hash','ts',1,NULL);
      INSERT INTO code_nodes VALUES(1,'web','a.ts','component','Editor','save',1,NULL)`);
    const search = db.prepare("SELECT name FROM code_fts(?)");
    expect(search.all("saving")).toEqual([{ name: "Editor" }]);
    db.exec("UPDATE code_nodes SET terms='submit'");
    expect(search.all("save")).toEqual([]);
    expect(search.all("submit")).toEqual([{ name: "Editor" }]);
    db.exec("DELETE FROM repos");
    expect(search.all("submit")).toEqual([]);
  } finally {
    db.close();
  }
});

test("ledger stores append-only run history separately and refuses changed migrations", () => {
  const path = join(dir, "ledger.db");
  let db = connectLedger(path);
  try {
    expect(statSync(path).mode & 0o777).toBe(0o600);
    expect(db.pragma("synchronous", { simple: true })).toBe(2);
    expect(() => db.prepare("SELECT * FROM code_nodes")).toThrow(/no such table/);
    db.exec(`INSERT INTO runs(run_id,started_ms) VALUES('check',1);
             INSERT INTO run_events VALUES('check',1,'{"kind":"start"}')`);
    for (const sql of [
      "UPDATE run_events SET event='{}'",
      "DELETE FROM run_events",
      "INSERT OR REPLACE INTO run_events VALUES('check',1,'{}')",
    ])
      expect(() => db.exec(sql)).toThrow(/append-only/);
    db.close();
    expect(() => connectMap(path)).toThrow(/Source Map/);
    db = connectLedger(path);
    expect(db.prepare("SELECT event FROM run_events").pluck().all()).toEqual(['{"kind":"start"}']);
    expect(() =>
      db
        .prepare("INSERT INTO run_events VALUES('check',2,?)")
        .run(JSON.stringify({ kind: "observation", changed_pixels: 4, total_pixels: 3 })),
    ).toThrow(/visual comparison/);
    db.exec("UPDATE schema_migrations SET sha256=lower(hex(zeroblob(32))) WHERE version=1");
    expect(() => connectLedger(path)).toThrow(/migration/);
  } finally {
    db.close();
  }
});

test("snapshot sees committed WAL data only, refuses writes and interrupts expensive queries", () => {
  const db = connectLedger(ledgerPath);
  try {
    db.exec(
      "INSERT INTO runs(run_id,started_ms) VALUES('a',1); BEGIN IMMEDIATE; UPDATE runs SET started_ms=2",
    );
    expect(
      snapshot(
        ledgerPath,
        "SELECT started_ms,query_only,trusted_schema FROM runs,pragma_query_only,pragma_trusted_schema",
      ),
    ).toEqual({ rows: [{ started_ms: 1, query_only: 1, trusted_schema: 0 }] });
    expect(snapshot(ledgerPath, "DELETE FROM runs RETURNING run_id").gap).toMatch(/read/);
    const runaway = "WITH RECURSIVE n(i) AS (VALUES(1) UNION ALL SELECT i+1 FROM n) SELECT sum(i) FROM n";
    const started = performance.now();
    expect(snapshot(ledgerPath, runaway).gap).toMatch(/deadline/);
    expect(performance.now() - started).toBeLessThan(1500);
    db.exec("ROLLBACK");
    expect(db.prepare("SELECT started_ms FROM runs").get()).toEqual({ started_ms: 1 });
  } finally {
    db.close();
  }
});

test.each(["", "-wal", "-shm", "-journal"])("refuse links on SQLite file %s before opening", (suffix) => {
  const target = join(dir, "target");
  writeFileSync(target, "", { mode: 0o600 });
  for (const [kind, link] of [
    ["symlink", symlinkSync],
    ["hardlink", linkSync],
  ] as const) {
    const path = join(dir, `${kind}.db`);
    if (suffix) connectLedger(path).close();
    link(target, path + suffix);
    expect(snapshot(path, "SELECT 1", 1).gap).toMatch(/read/);
    expect(() => connectLedger(path)).toThrow(/unsafe/i);
    expect(statSync(target).size).toBe(0);
  }
});

test("snapshots leave missing files absent and ledger writes refuse unsafe modes", () => {
  expect(snapshot(ledgerPath, "SELECT 1").gap).toMatch(/read/);
  expect(existsSync(ledgerPath)).toBe(false);
  connectLedger(ledgerPath).close();
  chmodSync(ledgerPath, 0o644);
  expect(() => connectLedger(ledgerPath)).toThrow(/unsafe/i);
  expect(snapshot(ledgerPath, "SELECT 1").gap).toMatch(/read/);
});

test("interrupted groups never leak partial run events to a concurrent reader", async () => {
  const path = join(dir, "ledger.db");
  const db = connectLedger(path),
    other = connectLedger(path);
  try {
    db.exec("INSERT INTO runs(run_id,started_ms) VALUES('A',0)");
    const count = () => Number(other.prepare("SELECT count(*) FROM run_events").pluck().get());
    await fc.assert(
      fc.property(fc.integer({ min: 1, max: 12 }), fc.nat(12), fc.boolean(), (n, at, reverse) => {
        const [writer, reader] = reverse ? [other, db] : [db, other];
        const before = count();
        const save = () =>
          write(writer, () => {
            for (let i = 0; i < n; i++) {
              writer.prepare("INSERT INTO run_events VALUES('A',?,'{}')").run(before + i + 1);
              expect(reader.prepare("SELECT count(*) FROM run_events").pluck().get()).toBe(before);
              if (i === at) throw new Error("interrupted");
            }
          });
        if (at < n) expect(save).toThrow(/interrupted/);
        else save();
        expect(count()).toBe(before + (at < n ? 0 : n));
      }),
      { seed: 544, numRuns: 80 },
    );
  } finally {
    db.close();
    other.close();
  }
});

test("independent first opens serialize and an abruptly stopped writer leaves no partial history", async () => {
  const path = join(dir, "ledger.db");
  const code = `
   import {connectLedger,write} from "./src/store/db.ts"
   const [path,id]=process.argv.slice(1)
   const db=connectLedger(path)
   write(db,()=>{
     db.prepare("INSERT INTO runs(run_id,started_ms) VALUES(?,1)").run(id)
     if(id==="stop")process.exit(0)
     db.prepare("INSERT INTO run_events VALUES(?,1,'{}')").run(id)
   })
   db.close()`;
  const open = (name: string) =>
    promisify(execFile)(process.execPath, ["--input-type=module", "-e", code, path, name], { timeout: 6500 });
  await Promise.all(["a", "b", "stop", "c"].map(open));
  const db = connectLedger(path);
  try {
    for (const table of ["runs", "run_events"])
      expect(db.prepare(`SELECT run_id FROM ${table} ORDER BY run_id`).pluck().all()).toEqual([
        "a",
        "b",
        "c",
      ]);
  } finally {
    db.close();
  }
});

test("a current map opens for reading while another writer holds its reservation", () => {
  const writer = connectMap(mapPath);
  try {
    writer.exec("INSERT INTO meta VALUES('k','before'); BEGIN IMMEDIATE; UPDATE meta SET value='next'");
    const reader = connectMap(mapPath);
    try {
      expect(reader.prepare("SELECT value FROM meta").pluck().get()).toBe("before");
    } finally {
      reader.close();
    }
  } finally {
    writer.close();
  }
}, 7000);

test("map connections reject legacy mixed databases and a missing trigger blocks the ledger", () => {
  const map = connectMap(mapPath);
  map.exec("CREATE TABLE findings (id INTEGER PRIMARY KEY) STRICT");
  map.close();
  expect(() => connectMap(mapPath)).toThrow(/schema/);
  const ledger = join(dir, "ledger.db");
  const db = connectLedger(ledger);
  db.exec("DROP TRIGGER run_events_update");
  db.close();
  expect(() => connectLedger(ledger)).toThrow(/schema/);
});

test("opening a database retries when another writer briefly blocks WAL setup", () => {
  const writer = connectMap(mapPath);
  try {
    writer.exec("PRAGMA journal_mode=DELETE; BEGIN IMMEDIATE; INSERT INTO meta VALUES('started','yes')");
    const reader = connectMap(mapPath, { sleep: () => writer.exec("COMMIT") });
    try {
      expect(reader.pragma("journal_mode", { simple: true })).toBe("wal");
      expect(reader.pragma("busy_timeout", { simple: true })).toBe(5000);
      expect(reader.prepare("SELECT value FROM meta").pluck().get()).toBe("yes");
    } finally {
      reader.close();
    }
  } finally {
    writer.close();
  }
}, 7000);

test("a second opener waits for WAL recovery after an interrupted writer", () => {
  const pragma = Database.prototype.pragma;
  let recovering = true;
  const busy = new Database.SqliteError("database is locked", "SQLITE_BUSY_RECOVERY");
  using _restore = vi.spyOn(Database.prototype, "pragma").mockImplementation(function (
    this: Database.Database,
    sql,
    options,
  ) {
    if (sql === "journal_mode=WAL" && recovering) throw busy;
    return pragma.call(this, sql, options);
  });
  const wait = vi.fn(() => {
    recovering = false;
  });
  const db = connectLedger(join(dir, "ledger.db"), { sleep: wait });
  try {
    expect(wait).toHaveBeenCalledExactlyOnceWith(10);
    expect(db.pragma("journal_mode", { simple: true })).toBe("wal");
    expect(db.pragma("busy_timeout", { simple: true })).toBe(5000);
  } finally {
    db.close();
  }
});

test("upgrading a version 3 ledger preserves every original observation byte", () => {
  const path = join(dir, "ledger.db");
  const old = new Database(path, { nativeBinding: verifyRuntime() });
  chmodSync(path, 0o600);
  const event = '{"kind":"observation", "screenshot":null}';
  try {
    const files = ["001-ledger.sql", "002-findings.sql", "003-import.sql"];
    for (const [i, name] of files.entries()) {
      const sql = readFileSync(join("src/store/migrations", name), "utf8");
      old.exec(sql);
      old.prepare("INSERT INTO schema_migrations VALUES(?,?)").run(i + 1, hash("sha256", sql));
    }
    old.pragma("user_version=3");
    old.exec("INSERT INTO runs(run_id,started_ms) VALUES('prior',1)");
    old.prepare("INSERT INTO run_events VALUES('prior',1,?)").run(event);
  } finally {
    old.close();
  }
  const upgraded = connectLedger(path);
  try {
    expect(upgraded.pragma("user_version", { simple: true })).toBeGreaterThanOrEqual(4);
    expect(upgraded.prepare("SELECT event FROM run_events").pluck().all()).toEqual([event]);
  } finally {
    upgraded.close();
  }
});
