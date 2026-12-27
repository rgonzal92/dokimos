import {
  chmodSync,
  closeSync,
  linkSync,
  mkdirSync,
  mkdtempSync,
  opendirSync,
  openSync,
  readFileSync,
  renameSync,
  rmSync,
  statSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, expect, test } from "vitest";
import { flock } from "../src/core/linux.ts";
import { readUsage, recordUsage } from "../src/store/usage.ts";

let dir: string, db: string, path: string, runs: string;
beforeEach(() => {
  dir = mkdtempSync(join(tmpdir(), "dokimos-usage-"));
  db = join(dir, "map.db");
  path = join(dir, "usage.json");
  runs = join(dir, "runs");
  mkdirSync(runs, { mode: 0o700 });
});
afterEach(() => rmSync(dir, { recursive: true, force: true }));

function mark(run: string) {
  writeFileSync(join(runs, `.active-${run}`), "", { mode: 0o600 });
}

test("only a single active run gets credit, with no run names or free-form labels saved", () => {
  mark("PRIVATE-123");
  recordUsage(db, "mcp", "find", "ok", 150, 10);
  recordUsage(db, "mcp", "find", "ok", 100, 5);
  mark("another");
  recordUsage(db, "cli", "secret", "timeout", 77, 100);
  const count = { count: 2, total_bytes: 250, total_ms: 15, max_ms: 10 };
  expect(readUsage(path, "PRIVATE-123")).toEqual({
    workspace: {
      "mcp/find/ok": count,
      "cli/unknown/timeout": { count: 1, total_bytes: 77, total_ms: 100, max_ms: 100 },
    },
    run: { "mcp/find/ok": count },
  });
  expect(readUsage(path, "another")?.run).toBe("unrecorded");
  expect(readFileSync(path, "utf8")).not.toMatch(/secret|PRIVATE|another/);
  expect(statSync(path).mode & 0o777).toBe(0o600);
});

test.each([0, 4 * 1024 * 1024 + 1])(
  "skip an ineligible %i-byte journal and still update workspace counters",
  (bytes) => {
    recordUsage(db, "cli", "find", "ok", 1, 1);
    mark("run");
    mkdirSync(join(runs, "run"));
    writeFileSync(join(runs, "run/report.jsonl"), Buffer.alloc(bytes), { mode: 0o600 });
    recordUsage(db, "cli", "find", "ok", 1, 1);
    expect(readUsage(path, "run")?.run).toEqual("unrecorded");
    expect(readUsage(path)?.workspace["cli/find/ok"]?.count).toBe(2);
  },
);

test("evict old run counters at the size cap before dropping active or workspace counts", () => {
  const data = {
    workspace: {},
    runs: Object.fromEntries(Array.from({ length: 14978 }, (_, i) => [i.toString(16).padStart(64, "0"), {}])),
  };
  writeFileSync(path, JSON.stringify(data), { mode: 0o600 });
  mark("current");
  recordUsage(db, "cli", "trace", "ok", 77, 4);
  const counts = { "cli/trace/ok": { count: 1, total_bytes: 77, total_ms: 4, max_ms: 4 } };
  expect(readUsage(path, "current")).toEqual({ workspace: counts, run: counts });
  expect(statSync(path).size).toBeLessThanOrEqual(1048576);
});

test.each(["hardlink", "symlink", "busy", "directory busy", "invalid"])(
  "leave %s usage storage unchanged",
  (kind) => {
    const target = join(dir, "target");
    const linked = kind.endsWith("link");
    const original = kind === "invalid" ? '{"private":1}' : '{"workspace":{},"runs":{}}';
    writeFileSync(linked ? target : path, original, { mode: 0o600 });
    if (linked) (kind === "symlink" ? symlinkSync : linkSync)(target, path);
    const fd = openSync(kind === "directory busy" ? dir : path, "r");
    try {
      if (kind.endsWith("busy")) flock(fd);
      recordUsage(db, "mcp", "find", "ok", 20, 1);
      expect(readFileSync(path, "utf8")).toBe(original);
    } finally {
      closeSync(fd);
    }
  },
);

test("a partial run scan protects known active counters from eviction without granting new credit", () => {
  mark("first");
  mark("second");
  for (let i = 0; i < 4095; i++) writeFileSync(join(runs, String(i)), "");
  const entries = opendirSync(runs);
  let run = "";
  try {
    for (let i = 0; i < 4096; i++) {
      const name = entries.readSync()?.name ?? "";
      if (name.startsWith(".active-")) {
        run = name.slice(8);
        break;
      }
    }
  } finally {
    entries.closeSync();
  }
  chmodSync(join(runs, run === "first" ? ".active-second" : ".active-first"), 0o644);
  const last = join(runs, "0");
  const where = join(dir, "reserved");
  renameSync(last, where);
  recordUsage(db, "cli", "find", "ok", 1, 1);
  const prior = readUsage(path, run)?.run;
  expect(prior).toEqual({ "cli/find/ok": { count: 1, total_bytes: 1, total_ms: 1, max_ms: 1 } });
  const data = JSON.parse(readFileSync(path, "utf8"));
  for (let i = 0; i < 14976; i++) data.runs[i.toString(16).padStart(64, "0")] = {};
  writeFileSync(path, JSON.stringify(data));
  renameSync(where, last);
  recordUsage(db, "cli", "trace", "ok", 10, 2);
  const result = readUsage(path, run);
  expect(result?.workspace["cli/trace/ok"]?.count).toBe(1);
  expect(result?.run).toEqual(prior);
});
