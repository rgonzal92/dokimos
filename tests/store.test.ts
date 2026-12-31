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
      INSERT INTO indexed_files(repo_id,rel_path,blake3_hash,lang,last_synced_ms,module_json) VALUES('web','a.ts','hash','ts',1,NULL);
      INSERT INTO code_nodes VALUES(1,1,'component','Editor','save',1,NULL)`);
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

function firstMap() {
  const db = new Database(mapPath, { nativeBinding: verifyRuntime() });
  db.exec(readFileSync("tests/fixtures/map-v1.sql", "utf8"));
  db.exec(`INSERT INTO repos VALUES('web','/app','frontend',NULL,1);
    INSERT INTO indexed_files VALUES('web','a.ts','hash','ts',1,'{}');
    INSERT INTO code_nodes VALUES(4,'web','a.ts','route','/a/:key','save',1,NULL),(5,'web','a.ts','component','Editor','save',1,NULL);
    INSERT INTO code_edges VALUES(4,5,'render');
    INSERT INTO pages(page_id,route_pattern,frame_chain,last_tested_ms) VALUES(21,'/a/:id','#app',9),(22,'/b','#own',NULL);
    INSERT INTO page_nodes VALUES(21,4);
    INSERT INTO route_samples VALUES('/a/:id','/a/7','browser',5),('/gone','/gone','browser',5);
    INSERT INTO locator_cache(page_id,intent,aria_role,aria_name,hit_count,heal_count,a11y_regressed,updated_ms)
      VALUES(21,'learned','button','Learned',5,2,1,1000),(21,'seed','button','Seed',0,0,0,1000);
    INSERT INTO meta VALUES('source:locator:21:seed','{}'),('source:frame:21','#app'),
      ('source:handlers:21','{"seed":"onSeed"}'),('spec_objects:/a/:id','["Page"]'),('git_sources','["web"]'),
      ('extraction_revision','5'),('warnings','[{"repo":"web","path":"a.ts","line":3,"reason":"unresolved reference","target":"X"}]')`);
  db.close();
  chmodSync(mapPath, 0o600);
}

test("a version 1 map is backed up, then upgraded with everything the browser learned", () => {
  firstMap();
  const db = connectMap(mapPath);
  const rows = (sql: string) => db.prepare(sql).all();
  try {
    expect(rows("SELECT name FROM code_fts('saving') ORDER BY name")).toHaveLength(2);
    expect(rows("SELECT src,dst,kind FROM code_edges")).toEqual([{ src: 4, dst: 5, kind: "render" }]);
    expect(rows("SELECT page_id,frame_from_source,page_objects FROM pages LIMIT 2")).toEqual([
      { page_id: 21, frame_from_source: 1, page_objects: '["Page"]' },
      { page_id: 22, frame_from_source: 0, page_objects: null },
    ]);
    expect(rows("SELECT route_pattern,sample_path FROM route_samples JOIN pages USING(page_id)")).toEqual([
      { route_pattern: "/a/:id", sample_path: "/a/7" },
      { route_pattern: "/gone", sample_path: "/gone" },
    ]);
    expect(
      rows(`SELECT p.intent,aria_name,seeded,handler,hit_count,a11y_regressed FROM page_locators p
        JOIN locator_cache USING(locator_id) ORDER BY 1`),
    ).toEqual([
      {
        intent: "learned",
        aria_name: "Learned",
        seeded: 0,
        handler: null,
        hit_count: 5,
        a11y_regressed: 1,
      },
      {
        intent: "seed",
        aria_name: "Seed",
        seeded: 1,
        handler: "onSeed",
        hit_count: 0,
        a11y_regressed: 0,
      },
    ]);
    expect(
      rows(
        "SELECT rel_path,line,target_symbol FROM unresolved_refs JOIN indexed_files USING(file_id,rel_path)",
      ),
    ).toEqual([{ rel_path: "a.ts", line: 3, target_symbol: "X" }]);
    expect(rows("SELECT key FROM meta")).toEqual([{ key: "git_sources" }]);
    expect(db.pragma("foreign_key_check")).toEqual([]);
  } finally {
    db.close();
  }
  const saved = join(dir, "map-v1.db");
  expect(statSync(saved).mode & 0o777).toBe(0o600);
  const backup = new Database(saved, { readonly: true, nativeBinding: verifyRuntime() });
  try {
    expect(backup.pragma("user_version", { simple: true })).toBe(1);
    expect(backup.prepare("SELECT count(*) FROM locator_cache").pluck().get()).toBe(2);
  } finally {
    backup.close();
  }
});

test("an upgrade that fails leaves the version 1 map unchanged", () => {
  firstMap();
  const old = new Database(mapPath, { nativeBinding: verifyRuntime() });
  try {
    old.exec(
      "INSERT INTO meta VALUES('warnings:x','1'); UPDATE meta SET value='{broken' WHERE key='warnings'",
    );
    expect(() => connectMap(mapPath)).toThrow();
    expect(old.pragma("user_version", { simple: true })).toBe(1);
    expect(old.prepare("SELECT hit_count FROM locator_cache WHERE intent='learned'").pluck().get()).toBe(5);
    old.exec("UPDATE meta SET value='[]' WHERE key='warnings'");
  } finally {
    old.close();
  }
  const db = connectMap(mapPath);
  expect(db.pragma("user_version", { simple: true })).toBe(4);
  db.close();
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

test.each([3, 6])("upgrading a version %i ledger preserves every original observation byte", (version) => {
  const path = join(dir, "ledger.db");
  const old = new Database(path, { nativeBinding: verifyRuntime() });
  chmodSync(path, 0o600);
  const event = '{"kind":"observation", "screenshot":null}';
  try {
    const files = [
      "001-ledger.sql",
      "002-findings.sql",
      "003-import.sql",
      "004-visual.sql",
      "005-records-facts.sql",
      "006-drop-write-only.sql",
    ].slice(0, version);
    for (const [i, name] of files.entries()) {
      const sql = readFileSync(join("src/store/migrations", name), "utf8");
      old.exec(sql);
      old.prepare("INSERT INTO schema_migrations VALUES(?,?)").run(i + 1, hash("sha256", sql));
    }
    old.pragma(`user_version=${version}`);
    old.exec("INSERT INTO runs(run_id,started_ms) VALUES('prior',1)");
    old.prepare("INSERT INTO run_events VALUES('prior',1,?)").run(event);
  } finally {
    old.close();
  }
  expect(() => connectLedger(path)).toThrow("setup");
  const upgraded = connectLedger(path, { upgrade: true });
  try {
    expect(upgraded.pragma("user_version", { simple: true })).toBe(7);
    if (version === 6) {
      const backup = new Database(join(dir, "ledger.db.v6.backup"), {
        readonly: true,
        nativeBinding: verifyRuntime(),
      });
      try {
        expect(backup.prepare("SELECT event FROM run_events").pluck().all()).toEqual([event]);
      } finally {
        backup.close();
      }
    }
    expect(upgraded.prepare("SELECT event FROM run_events").pluck().all()).toEqual([event]);
  } finally {
    upgraded.close();
  }
});

test("version 2 keeps locator history and saves a usable backup before upgrading", () => {
  const old = new Database(mapPath, { nativeBinding: verifyRuntime() });
  old.exec(readFileSync("tests/fixtures/map-v2.sql", "utf8"));
  old.exec(`INSERT INTO pages(page_id,route_pattern) VALUES(7,'/orders');
 INSERT INTO locator_cache(locator_id,intent,aria_name) VALUES(5,'save','Save');
 INSERT INTO page_locators VALUES(7,'save',5,'iframe',1,'submit',2,3,1,99)`);
  old.close();
  chmodSync(mapPath, 0o600);
  const db = connectMap(mapPath);
  try {
    expect(db.pragma("user_version", { simple: true })).toBe(4);
    const backup = new Database(join(dir, "map-v2.db"), { readonly: true, nativeBinding: verifyRuntime() });
    try {
      expect(backup.pragma("user_version", { simple: true })).toBe(2);
      const query =
        "SELECT page_id,p.intent,locator_id,p.frame_chain,seeded,handler,hit_count,a11y_regressed,updated_ms,aria_name,route_pattern FROM page_locators p JOIN locator_cache USING(locator_id) JOIN pages USING(page_id)";
      expect(db.prepare(query).get()).toEqual(backup.prepare(query).get());
      expect(db.prepare("SELECT area FROM page_locators").pluck().get()).toBeNull();
    } finally {
      backup.close();
    }
  } finally {
    db.close();
  }
});

test("version 3 map upgrades to version 4 preserving areas and saving a backup", () => {
  const old = new Database(mapPath, { nativeBinding: verifyRuntime() });
  const v3 = readFileSync("tests/fixtures/map-v2.sql", "utf8")
    .replace(
      "    updated_ms INTEGER NOT NULL,\n    PRIMARY KEY(page_id, intent)",
      "    updated_ms INTEGER NOT NULL,\n    area TEXT,\n    PRIMARY KEY(page_id, intent)",
    )
    .replace("PRAGMA user_version = 2;", "PRAGMA user_version = 3;");
  old.exec(v3);
  old.exec(`INSERT INTO pages(page_id,route_pattern) VALUES(7,'/orders');
 INSERT INTO locator_cache(locator_id,intent,aria_name) VALUES(5,'save','Save');
 INSERT INTO page_locators VALUES(7,'save',5,'iframe',1,'submit',2,3,1,99,'dialog')`);
  old.close();
  chmodSync(mapPath, 0o600);
  const db = connectMap(mapPath);
  try {
    expect(db.pragma("user_version", { simple: true })).toBe(4);
    expect(db.prepare("SELECT area,hit_count FROM page_locators").get()).toEqual({
      area: "dialog",
      hit_count: 3,
    });
    const backup = new Database(join(dir, "map-v3.db"), { readonly: true, nativeBinding: verifyRuntime() });
    try {
      expect(backup.pragma("user_version", { simple: true })).toBe(3);
    } finally {
      backup.close();
    }
  } finally {
    db.close();
  }
});
