import { extname, resolve } from "node:path";
import { parseArgs } from "node:util";
import { loadConfig } from "../core/config.ts";
import { fence, isPrivate, shown } from "../core/sanitize.ts";
import { readMap } from "../store/codemap/lookup.ts";
import { declarations, publishDeclarations } from "../store/codemap/lookup-grants.ts";
import { RefreshConflict, verifiedGeneration } from "../store/codemap/publish.ts";
import { connectLedger } from "../store/db.ts";
import { invalidateFactsByFiles } from "../store/facts.ts";
import { lookupMap } from "./map-lookup.ts";

export const paths = () => ({ map: resolve(".dokimos/map.db"), ledger: resolve(".dokimos/ledger.db") });
export function requireOption(x: unknown, msg = "Check the command arguments."): asserts x {
  if (!x) throw new Error(msg);
}
function proposal(file: string) {
  const { map, ledger } = paths();
  const { entries } = declarations(process.cwd(), loadConfig(undefined, { safe: true }), file);
  const item = entries[0];
  requireOption(item);
  const { row, grant } = item;
  requireOption(
    readMap(
      map,
      200,
      ledger,
      (m) => !!m.generation && (row.purpose !== "link" || m.digest(row.repo, row.path) === row.digest),
    ),
    "Refresh the map first.",
  );
  return `${fence(row.declaration)}\nUnreviewed proposal. Review personally before granting this digest: ${grant}`;
}
type Sync = ReturnType<typeof import("../codemap/sync.ts").syncMap>;
function sourceReport(result: Sync, detailed: boolean) {
  const { sources, generation } = result;
  const heading = detailed ? [`Generation ${generation}`] : [];
  for (const [i, { id, missing, files, nodes }] of sources.entries()) {
    if (missing) heading.push(`Gap: Source ${i + 1} (${shown(id)}) offline. Run map sync when available.`);
    else if (detailed && i < 20) heading.push(`Source ${i + 1} files=${files} nodes=${nodes} (${shown(id)})`);
  }
  if (!detailed) return heading;
  if (sources.length > 20) heading.push(`${sources.length - 20} additional source summaries omitted.`);
  return [...heading, ...warningReport(result)];
}
function warningReport({ sources, warnings }: Sync) {
  const notes = new Map<string, number>();
  const skipped: string[] = [];
  let extra = 0;
  const indexes = new Map(sources.map(({ id }, i) => [id, i + 1]));
  for (const { repo, reason, path, kind } of warnings) {
    if (reason === "Gap: repository unavailable") continue;
    if (kind === "oversized") {
      if (skipped.length < 20)
        skipped.push(
          `Note: Source ${indexes.get(repo)} (${shown(repo)}) ${shown(path)} — ${reason.replace(/^Note: /, "")}`,
        );
      else extra++;
      continue;
    }
    const label = reason.startsWith("Note: ") ? "Note" : "Gap";
    const text = isPrivate(reason)
      ? "[withheld]"
      : reason
          .slice(0, 128)
          .replace(/^(?:Gap|Note): /, "")
          .replace(/[^a-zA-Z0-9 ,./_-]/g, " ");
    const ext = shown(extname(path) || "other");
    const key = `${label}: Source ${indexes.get(repo)} ${ext} ${text}`;
    notes.set(key, (notes.get(key) ?? 0) + 1);
  }
  const heading = [...notes].slice(0, 20).map(([key, n]) => `${key}=${n}`);
  if (notes.size > 20) heading.push("Gap: Additional warning groups omitted. Use map unresolved --source.");
  if (extra)
    skipped.push(`Note: ${extra} more oversized paths omitted. Use map unresolved --source N --files.`);
  return [...skipped, ...heading];
}
export async function refresh({ full = false, detailed = false, json = false } = {}) {
  const { map, ledger } = paths();
  const cfg = loadConfig(undefined, { safe: true });
  const { entries, gaps } = declarations(process.cwd(), cfg);
  const db = connectLedger(ledger);
  try {
    publishDeclarations(
      db,
      entries.map((e) => e.row),
    );
  } finally {
    db.close();
  }
  const { syncMap, IndexFailure } = await import("../codemap/sync.ts");
  let result: Sync;
  try {
    result = syncMap(map, cfg.repos, { full, setup: json, frameRoutes: cfg.map.frame_routes });
  } catch (error) {
    const conflict = error instanceof RefreshConflict;
    if (!json || (!conflict && !(error instanceof IndexFailure))) throw error;
    const generation = verifiedGeneration(map, ledger);
    if (conflict && !generation) throw error;
    return { status: conflict ? "conflict" : "historical", generation, lines: undefined };
  }
  const db2 = connectLedger(ledger);
  try {
    invalidateFactsByFiles(db2, result.fileHashes);
  } finally {
    db2.close();
  }
  const { pages, parsed, reused, warnings } = result;
  const lines = [
    `map synced pages=${pages} parsed=${parsed} reused=${reused} warnings=${warnings.length}`,
    ...sourceReport(result, detailed),
    ...gaps,
  ];
  return { status: "synced", generation: result.generation, lines };
}
const str = { type: "string" } as const,
  flag = { type: "boolean" } as const;
function query(mode: "unresolved" | "trace" | "find" | "impact", args: string[]) {
  const { values, positionals } = parseArgs({
    args,
    allowPositionals: true,
    options: {
      top: str,
      source: str,
      files: flag,
      details: flag,
      reason: str,
      after: str,
      page: str,
      focus: str,
      gaps: str,
      criterion: str,
      setting: str,
      cite: str,
      timeout: str,
      "max-nodes": str,
    },
  });
  const [target, ...extra] = positionals;
  requireOption(!extra.length && (mode !== "unresolved" || values.source));
  const number = (s?: string) => (s === undefined ? undefined : Number(s));
  const { top, source, page, timeout, "max-nodes": max, ...rest } = values;
  return {
    mode,
    target,
    ...rest,
    top: number(top),
    page: number(page),
    source: number(source),
    timeout: number(timeout),
    max_nodes: number(max),
  };
}
export async function mapping(cmd: string, args: string[]) {
  if (cmd === "knowledge") {
    const file = args[1];
    requireOption(args[0] === "record" && args.length === 2 && file);
    return proposal(file);
  }
  if (cmd === "map" && args[0] === "sync") {
    const json = args.length === 2 && args[1] === "--json";
    requireOption(json || args.length === 1 || (args.length === 2 && args[1] === "--full"));
    const { lines, ...result } = await refresh({ full: args[1] === "--full", detailed: true, json });
    const report = lines?.join("\n");
    return json ? JSON.stringify({ ...result, report }) : (report ?? "");
  }
  const mode = cmd === "map" ? args.shift() : cmd;
  requireOption(
    mode === "trace" || mode === "find" || mode === "impact" || (cmd === "map" && mode === "unresolved"),
  );
  const q = query(mode, args),
    { map, ledger } = paths();

  return lookupMap(map, ledger, q, { strict: true });
}
