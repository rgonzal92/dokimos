import { createHash, randomBytes } from "node:crypto";
import {
  closeSync,
  constants,
  fstatSync,
  lstatSync,
  opendirSync,
  renameSync,
  unlinkSync,
  writeFileSync,
} from "node:fs";
import { dirname, join } from "node:path";
import * as v from "valibot";
import {
  ACTIVE_RUN_PREFIX,
  MAX_RUN,
  openDirectory,
  readBounded,
  readRegular,
  safeFile,
} from "../core/files.ts";
import { flock, openAt } from "../core/linux.ts";
import { modes as mapModes } from "../core/operations.ts";
import { snapshot } from "./db.ts";

export const activeRunsSql = `SELECT run_id, EXISTS (
  SELECT 1 FROM run_events e WHERE e.run_id=r.run_id AND e.event_no=1 AND json_extract(e.event,'$.kind')='start'
) AS started FROM runs AS r WHERE NOT EXISTS (
  SELECT 1 FROM run_events e WHERE e.run_id=r.run_id AND json_extract(e.event,'$.kind')='finish'
  AND coalesce(json_extract(e.event,'$.active'),0)=0
)`;

const limit = 1_048_576;
const modes = [...mapModes, "sync", "unknown"];
const bucketPattern = new RegExp(`^(cli|mcp)/(${modes.join("|")})/(ok|invalid|failed|timeout)$`);
const runName = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$/;
const total = v.pipe(v.number(), v.safeInteger(), v.minValue(0));
const counter = v.strictObject({ count: total, total_bytes: total, total_ms: total, max_ms: total });
const counts = v.record(v.pipe(v.string(), v.regex(bucketPattern)), counter);
const usage = v.strictObject({
  workspace: counts,
  runs: v.record(v.pipe(v.string(), v.regex(/^[a-f0-9]{64}$/)), counts),
});
type Usage = v.InferOutput<typeof usage>;

function decode(raw: Buffer) {
  return v.parse(usage, JSON.parse(new TextDecoder("utf8", { fatal: true }).decode(raw)));
}

function runKey(run: string) {
  return createHash("sha256").update(run).digest("hex");
}

export function readUsage(path: string, run?: string) {
  try {
    const data = decode(readRegular(path, { limit }));
    const credit = run && runName.test(run) ? (data.runs[runKey(run)] ?? "unrecorded") : undefined;
    return { workspace: data.workspace, ...(credit ? { run: credit } : {}) };
  } catch {
    return undefined;
  }
}

function entry(folder: number, name: string) {
  return `/proc/self/fd/${folder}/${name}`;
}

function scan(folder: number) {
  const runs = openAt(folder, "runs", constants.O_DIRECTORY);
  try {
    const entries = opendirSync(entry(runs, "."));
    const keys = new Set<string>();
    try {
      for (let i = 0; i < 4096; i++) {
        const item = entries.readSync();
        if (!item) return { keys, complete: true };
        const run = item.name.slice(ACTIVE_RUN_PREFIX.length);
        if (
          item.name.startsWith(ACTIVE_RUN_PREFIX) &&
          runName.test(run) &&
          safeFile(lstatSync(entry(runs, item.name))) &&
          started(runs, run)
        )
          keys.add(runKey(run));
      }
      return { keys, complete: entries.readSync() === null };
    } finally {
      entries.closeSync();
    }
  } finally {
    closeSync(runs);
  }
}

function update(group: Usage["workspace"], bucket: string, size: number, ms: number) {
  group[bucket] ??= { count: 0, total_bytes: 0, total_ms: 0, max_ms: 0 };
  const value = group[bucket];
  value.count++;
  value.total_bytes += size;
  value.total_ms += ms;
  value.max_ms = Math.max(value.max_ms, ms);
  v.assert(counter, value);
}

function optionalOpen(folder: number, name: string, flags: number) {
  try {
    return openAt(folder, name, flags);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return undefined;
    throw error;
  }
}

function locked(fd: number): Usage {
  const info = fstatSync(fd);
  if (!safeFile(info, { limit })) throw new Error("Unsafe usage file.");
  flock(fd, { nonblocking: true });
  return decode(readBounded(fd, info.size));
}

function replace(folder: number, raw: string) {
  const name = `.usage-${randomBytes(12).toString("hex")}`;
  const path = entry(folder, name);
  const temp = openAt(folder, name, constants.O_WRONLY | constants.O_CREAT | constants.O_EXCL);
  try {
    writeFileSync(temp, raw);
    renameSync(path, entry(folder, "usage.json"));
  } catch (error) {
    unlinkSync(path);
    throw error;
  } finally {
    closeSync(temp);
  }
}

export function recordUsage(
  database: string,
  surface: string,
  mode: string,
  outcome: string,
  size: number,
  ms: number,
) {
  const bucket = `${surface}/${modes.includes(mode) ? mode : "unknown"}/${outcome}`;
  if (!bucketPattern.test(bucket) || !v.is(total, size) || !v.is(total, ms)) return;
  let folder: number | undefined, fd: number | undefined;
  try {
    folder = openDirectory(dirname(database));
    const info = fstatSync(folder);
    if (info.uid !== process.getuid?.() || info.mode & 0o022) return;
    flock(folder, { nonblocking: true });
    fd = optionalOpen(folder, "usage.json", constants.O_RDONLY);
    const data: Usage = fd === undefined ? { workspace: {}, runs: {} } : locked(fd);
    update(data.workspace, bucket, size, ms);
    const { keys, complete } = active(folder, join(dirname(database), "ledger.db"));
    const key = keys.values().next().value;
    if (complete && keys.size === 1 && key) {
      data.runs[key] ??= {};
      update(data.runs[key], bucket, size, ms);
    }
    const raw = bounded(data, keys);
    if (Buffer.byteLength(raw) <= limit) replace(folder, raw);
  } catch {
    // ADR-0003 makes recording best effort, including lock contention.
  } finally {
    if (fd !== undefined) closeSync(fd);
    if (folder !== undefined) closeSync(folder);
  }
}

function started(runs: number, run: string) {
  const folder = optionalOpen(runs, run, constants.O_DIRECTORY);
  if (folder === undefined) return true;
  try {
    const journal = lstatSync(entry(folder, "report.jsonl"));
    if (!safeFile(journal, { limit: MAX_RUN })) throw new Error("Unsafe run journal.");
    return journal.size > 0;
  } finally {
    closeSync(folder);
  }
}

function active(folder: number, ledger: string) {
  try {
    if (!lstatSync(entry(folder, "ledger.db"), { throwIfNoEntry: false })) return scan(folder);
    const { rows } = snapshot(ledger, { kind: "ledger", sql: `${activeRunsSql} LIMIT 4097` });
    const keys = new Set<string>();
    for (const { run_id, started } of rows ?? []) {
      if (started === 1 && typeof run_id === "string" && runName.test(run_id)) keys.add(runKey(run_id));
    }
    return { keys, complete: keys.size === rows?.length && keys.size <= 4096 };
  } catch {
    return { keys: new Set<string>(), complete: false };
  }
}

function bounded(data: Usage, active: Set<string>) {
  const raw = JSON.stringify(data);
  let excess = Buffer.byteLength(raw) - limit;
  if (excess <= 0) return raw;
  const keys = Object.keys(data.runs).sort((a, b) => Number(active.has(a)) - Number(active.has(b)));
  for (const key of keys) {
    excess -= Buffer.byteLength(JSON.stringify(data.runs[key])) + key.length + 3;
    delete data.runs[key];
    if (excess <= 0) break;
  }
  return JSON.stringify(data);
}
