import { parseArgs } from "node:util";
import { knownId, workspaceConfig } from "../core/config.ts";
import { trustWorkspace } from "../core/files.ts";
import { readbackCheck } from "../core/readback.ts";
import { fence } from "../core/sanitize.ts";
import { readLedger, runLedger } from "../store/db.ts";
import { factScope, queryFacts, saveFact } from "../store/facts.ts";
import { batchFacts, learn, recovery } from "../store/learning.ts";
import { markCleanedUp, ownedRecords } from "../store/records.ts";
import { evidenceSource } from "../store/report-evidence.ts";

const str = { type: "string" } as const;
const flag = { type: "boolean" } as const;

async function readbackOp(args: string[], workspace: string) {
  const { values, positionals } = parseArgs({
    args,
    allowPositionals: true,
    options: { method: str, expect: str },
  });
  const [url, ...extra] = positionals;
  const method = (values.method ?? "GET").toUpperCase();
  if (!url || extra.length || (method !== "GET" && method !== "HEAD"))
    throw new Error("Use readback <url> [--method GET|HEAD] [--expect <context>].");
  const { app } = workspaceConfig(workspace);
  const res = await readbackCheck(url, app, { method, expectedContext: values.expect });
  if (!res.ok) process.exitCode = 1;
  const head = `readback ${res.ok ? "OK" : "FAILED"} status=${res.status}${res.truncated ? " truncated=true" : ""}${res.error ? ` (${res.error})` : ""}`;
  return res.body ? `${head}\n${fence(res.body)}` : head;
}

function recordsOp(args: string[], workspace: string) {
  const { values: v, positionals } = parseArgs({
    args,
    allowPositionals: true,
    options: { version: str, cleanup: str },
  });
  const [run, ...extra] = positionals;
  if (!run || extra.length || !knownId(run))
    throw new Error("Use records <run>. Cleanup requires a verified browser deletion receipt.");
  const { db, close } = runLedger(workspace);
  try {
    if (v.cleanup) {
      const res = markCleanedUp(db, { run_id: run, record_id: v.cleanup, current_version: v.version });
      process.exitCode = 1;
      return `Cleanup skipped: ${res.reason}`;
    }
    return JSON.stringify({ run, ...ownedRecords(db, run) });
  } finally {
    close();
  }
}

function failure(db: ReturnType<typeof readLedger>, workspace: string, batch?: string) {
  if (!batch || !/^b\.[0-9a-f]{12}\.[a-zA-Z0-9_.-]{1,64}$/.test(batch))
    throw new Error("Use a failed browser batch.");
  const evidence = evidenceSource(db, workspace).read(batch);
  if (evidence?.verdict !== "FAIL" || !evidence.digest)
    throw new Error("Record the failed checkpoint first.");
  return evidence;
}
const factOptions = {
  history: flag,
  stale: flag,
  route: str,
  summary: str,
  role: str,
  env: str,
  build: str,
  source: str,
  hash: str,
};
function factOp(args: string[], workspace: string) {
  const [action, ...rest] = args;
  const id = action === "invalidate" ? rest.shift() : undefined;
  const db = action === "list" ? readLedger(workspace) : undefined;
  const handle = db ? { db, close: () => db.close() } : runLedger(workspace);
  try {
    const { db } = handle;
    if (action === "list" && rest.length === 2 && rest[0] === "--batch")
      return fence(JSON.stringify(batchFacts(db, workspace, rest[1] ?? "")));
    if (action === "list" && rest.length === 2 && rest[0] === "--after")
      return fence(JSON.stringify(recovery(db, workspace, failure(db, workspace, rest[1]))));
    if (action === "save" && rest[0] === "--batch" && rest[2] === "--summary") {
      if (rest.length !== 4 && !(rest.length === 6 && rest[4] === "--after"))
        throw new Error("Check observation options.");
      const failed = rest.length === 6 ? failure(db, workspace, rest[5]) : undefined;
      return learn(db, workspace, rest[1] ?? "", { summary: rest[3] ?? "", failure: failed });
    }
    if (id && rest.length === 4 && rest[0] === "--batch" && rest[2] === "--version")
      return learn(db, workspace, rest[1] ?? "", { id, version: rest[3] ?? "" });
    return manual(db, workspace, action, rest);
  } finally {
    handle.close();
  }
}

export async function runOp(
  cmd: "trust" | "readback" | "records" | "fact",
  args: string[],
  workspace: string,
) {
  if (cmd === "trust") {
    if (args.length) throw new Error("Use trust with no arguments.");
    return `Trusted workspace .dokimos/config.toml (${trustWorkspace(workspace).slice(0, 12)}).`;
  }
  if (cmd === "readback") return readbackOp(args, workspace);
  if (cmd === "records") return recordsOp(args, workspace);
  return factOp(args, workspace);
}
function manual(
  db: ReturnType<typeof readLedger>,
  workspace: string,
  action: string | undefined,
  rest: string[],
) {
  const { values: v } = parseArgs({ args: rest, options: factOptions });
  if (action === "list") {
    const scope = v.history ? { notes: true } : factScope(workspaceConfig(workspace), workspace);
    return fence(JSON.stringify(queryFacts(db, { route_scope: v.route, ...scope, includeStale: !!v.stale })));
  }
  if (action === "save" && v.hash && !/^[0-9a-f]{64}$/.test(v.hash))
    throw new Error("Use the source file digest.");
  if (action === "save")
    return `Saved unverified note ${saveFact(db, { route_scope: v.route ?? "", summary: v.summary ?? "", role: v.role ?? "", build: v.build ?? "", environment: v.env ?? "", source_ref: v.source ?? "", file_hash: v.hash ?? "", verified_ms: 0 })}.`;
  throw new Error("Use fact list|save|invalidate.");
}
