import { join } from "node:path";
import { parseArgs } from "node:util";
import { knownId, loadConfig } from "../core/config.ts";
import { trustWorkspace } from "../core/files.ts";
import { readbackCheck } from "../core/readback.ts";
import { fence } from "../core/sanitize.ts";
import { runLedger } from "../store/db.ts";
import { invalidateFact, queryFacts, saveFact } from "../store/facts.ts";
import { markCleanedUp, ownedRecords, recordCreated } from "../store/records.ts";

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
  const { app } = loadConfig(join(workspace, ".dokimos/config.toml"), { safe: true });
  const res = await readbackCheck(url, app, { method, expectedContext: values.expect });
  if (!res.ok) process.exitCode = 1;
  const head = `readback ${res.ok ? "OK" : "FAILED"} status=${res.status}${res.truncated ? " truncated=true" : ""}${res.error ? ` (${res.error})` : ""}`;
  return res.body ? `${head}\n${fence(res.body)}` : head;
}

function recordsOp(args: string[], workspace: string) {
  const { values: v, positionals } = parseArgs({
    args,
    allowPositionals: true,
    options: { add: str, endpoint: str, version: str, op: str, cleanup: str },
  });
  const [run, ...extra] = positionals;
  if (!run || extra.length || !knownId(run) || (v.add && v.cleanup))
    throw new Error(
      "Use records <run> [--add <id> --endpoint <ep> --version <v>] [--cleanup <id> --version <v>].",
    );
  const { db, close } = runLedger(workspace);
  try {
    if (v.add) {
      recordCreated(db, {
        run_id: run,
        record_id: v.add,
        endpoint: v.endpoint ?? "",
        version: v.version ?? "",
        operation: v.op ?? "",
        created_ms: Date.now(),
      });
      return `Recorded owned record ${v.add} for run ${run}.`;
    }
    if (v.cleanup) {
      const res = markCleanedUp(db, { run_id: run, record_id: v.cleanup, current_version: v.version });
      if (!res.cleaned) process.exitCode = 1;
      return res.cleaned ? `Marked ${v.cleanup} cleaned up.` : `Cleanup skipped: ${res.reason}`;
    }
    return JSON.stringify({ run, ...ownedRecords(db, run) });
  } finally {
    close();
  }
}

function factOp(args: string[], workspace: string) {
  const [action, ...rest] = args;
  const { db, close } = runLedger(workspace);
  try {
    if (action === "invalidate" && rest.length === 1 && rest[0])
      return `Invalidated ${invalidateFact(db, rest[0])} fact(s).`;
    const { values: v } = parseArgs({
      args: rest,
      options: {
        route: str,
        summary: str,
        role: str,
        build: str,
        env: str,
        source: str,
        hash: str,
        stale: flag,
      },
    });
    if (action === "list")
      return fence(
        JSON.stringify(
          queryFacts(db, {
            route_scope: v.route,
            role: v.role,
            build: v.build,
            environment: v.env,
            includeStale: !!v.stale,
          }),
        ),
      );
    if (action === "save")
      return `Saved fact ${saveFact(db, { route_scope: v.route ?? "", summary: v.summary ?? "", role: v.role ?? "", build: v.build ?? "", environment: v.env ?? "", source_ref: v.source ?? "", file_hash: v.hash ?? "", verified_ms: Date.now() })}.`;
    throw new Error("Use fact list|save|invalidate.");
  } finally {
    close();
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
