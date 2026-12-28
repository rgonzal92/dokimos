// Opt-in child process. Report counts and durations only, never SQL or parameter values.
import assert from "node:assert/strict";
import cp from "node:child_process";
import fs from "node:fs";
import { syncBuiltinESMExports } from "node:module";
import Database from "better-sqlite3";
import { verifiedBinding } from "../src/store/_native.ts";

assert(process.env.HOME && process.cwd() === `${process.env.HOME}/project`);
const startupMs = performance.now();
const metrics = {
  queries: 0,
  writes: 0,
  statementMs: 0,
  beginImmediateMs: 0,
  writeTransactions: 0,
  refreshes: 0,
  markdownRenames: 0,
  reportRenames: 0,
  reportImageReads: 0,
  renameMs: 0,
  readerCalls: 0,
  readerMs: 0,
  remoteCalls: 0,
  remoteMs: 0,
  observationLosses: 0,
};
const db = new Database(":memory:", { nativeBinding: verifiedBinding() });
const statement = Object.getPrototypeOf(db.prepare("SELECT 1"));
db.close();
for (const method of ["run", "get", "all", "iterate"]) {
  statement[method] = new Proxy(statement[method], {
    apply(target, self: Database.Statement, args) {
      if (
        process.env.LOSE_OBSERVATION === "1" &&
        self.source.startsWith("INSERT INTO run_events") &&
        typeof args[2] === "string" &&
        JSON.parse(args[2]).kind === "observation"
      ) {
        metrics.observationLosses++;
        throw new Error("Interrupted observation");
      }
      const start = performance.now();
      try {
        return Reflect.apply(target, self, args);
      } finally {
        const ms = performance.now() - start;
        metrics.statementMs += ms;
        if (self.source === "BEGIN IMMEDIATE") {
          metrics.writeTransactions++;
          metrics.beginImmediateMs += ms;
        } else if (self.reader) metrics.queries++;
        else if (!self.readonly) {
          metrics.writes++;
          if (args[0] === "refresh") metrics.refreshes++;
        }
      }
    },
  });
}
if (process.argv[2] === "report" && process.argv[4] !== "--record") {
  fs.readSync = new Proxy(fs.readSync, {
    apply(target, self, args) {
      const bytes = Reflect.apply(target, self, args);
      const buffer = args[1];
      if (
        bytes >= 8 &&
        args[2]?.offset === 0 &&
        Buffer.isBuffer(buffer) &&
        buffer.readBigUInt64BE() === 0x89504e470d0a1a0an
      )
        metrics.reportImageReads++;
      return bytes;
    },
  });
}
fs.renameSync = new Proxy(fs.renameSync, {
  apply(target, self, args) {
    const at = performance.now();
    const result = Reflect.apply(target, self, args);
    if (String(args[1]).endsWith(".md")) {
      metrics.markdownRenames++;
      if (String(args[1]).endsWith("/report.md")) metrics.reportRenames++;
      metrics.renameMs += performance.now() - at;
    }
    return result;
  },
});
cp.spawnSync = new Proxy(cp.spawnSync, {
  apply(target, self, args) {
    const at = performance.now();
    const result = Reflect.apply(target, self, args);
    const argv = args[1];
    if (Array.isArray(argv)) {
      if (String(argv[0]).includes("/dist/map/")) {
        metrics.readerCalls++;
        metrics.readerMs += performance.now() - at;
      }
      if (argv.includes("/bin/acli") || argv.includes("/bin/glab")) {
        metrics.remoteCalls++;
        metrics.remoteMs += performance.now() - at;
      }
    }
    return result;
  },
});
syncBuiltinESMExports();
const beforeImport = performance.now();
const { main } = await import("../src/surface/commands.ts");
const loadMs = performance.now() - beforeImport;
await main(process.argv.slice(2));

fs.appendFileSync("meter.jsonl", `${JSON.stringify({ startupMs, loadMs, ...metrics })}\n`, { mode: 0o600 });
