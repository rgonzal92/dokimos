import { spawnSync } from "node:child_process";
import * as v from "valibot";
import { buildHash } from "../core/build.ts";
import { loadConfig } from "../core/config.ts";
import { mapQuery } from "../core/models.ts";
import { dossier, publicInventory } from "../core/plan/index.ts";
import { evidenceText, fence, fenceJson, printable } from "../core/sanitize.ts";
import { factScope } from "../store/facts.ts";
import { type Reply, type Runner, readAsync, runReader } from "../store/read-process.ts";
import { VERSION } from "../version.ts";
import { emptyInventory } from "./context-packet.ts";
import type { Answer, Request } from "./map-report.ts";

const schema = v.strictObject({ ...mapQuery.entries, inventory: v.optional(v.boolean(), false) });
type Query = v.InferOutput<typeof schema>;
export function generationLabel(value?: string) {
  return typeof value === "string" && /^[a-f0-9]{64}$/.test(value) ? value : "unavailable";
}
function traceError(q: Query) {
  if (
    q.top !== 10 ||
    [q.target, q.setting, q.cite].filter(Boolean).length !== 1 ||
    (q.focus !== null && !(q.focus && q.target)) ||
    (q.gaps !== null && q.cite) ||
    (q.page !== null && (!!q.setting || q.page < 1))
  )
    return "Select one trace target. Use focus with a route or page with a target or cite.";
}

export function answer(
  map: string,
  ledger: string,
  input: v.InferInput<typeof schema> | "generation",
  run: Runner = spawnSync,
): Answer {
  const job = prepare(map, ledger, input);
  return typeof job === "string" ? { text: job, outcome: "invalid" } : job.sync(run);
}

function prepare(
  map: string,
  ledger: string,
  input: v.InferInput<typeof schema> | "generation",
  forTicket?: boolean,
) {
  if (input === "generation") return guarded({ map });
  const parsed = v.safeParse(schema, input);
  if (!parsed.success) return "Check the Map Lookup options.";
  const q = parsed.output;
  const scope = q.mode === "context" ? readScope() : undefined;
  return invalid(q) ?? guarded({ map, ledger, q, forTicket, scope });
}
function readScope() {
  try {
    return factScope(loadConfig(undefined, { safe: true }));
  } catch {
    return;
  }
}
export function contextReaders(
  { map, ledger }: { map: string; ledger: string },
  targets: string[],
  inventory: boolean,
  forTicket?: boolean,
) {
  const scope = targets.length ? readScope() : undefined;
  return targets.map((target) => {
    const q = v.parse(schema, { mode: "context", target, inventory });
    const job = invalid(q) ?? guarded({ map, ledger, q, forTicket, scope });
    if (typeof job === "string") throw new Error(job);
    return job;
  });
}

type Options = { scoped?: boolean; strict?: boolean; clock?: () => number; run?: Runner; gaps?: string[] };
export function lookupMap(
  map: string,
  ledger: string,
  query: v.InferInput<typeof schema>,
  options: Options = {},
) {
  const result = mapReply(map, ledger, query, options);
  if (typeof result === "string") return result;
  if (options.strict) throw new Error(result.text);
  return result.text;
}

export function mapReply(
  mapDbPath: string,
  ledgerDbPath: string,
  query: v.InferInput<typeof schema>,
  { scoped = false, gaps = [], clock = () => performance.now(), run = spawnSync }: Options = {},
) {
  const start = clock();
  const result = answer(mapDbPath, ledgerDbPath, query, run);
  const label = (generation?: string) => (scoped ? `\ngeneration=${generationLabel(generation)}` : "");
  if (result.outcome === "invalid") {
    const footer = result.generation === undefined ? "" : label(result.generation);
    return { text: result.text + footer, failed: query.mode === "context" && !!query.details };
  }
  if (query.mode === "context" && (query.details || query.inventory)) {
    if (result.outcome !== "ok") return emptyInventory([...new Set([...gaps, result.text])]) + label();
    const data = v.safeParse(query.details ? dossier : publicInventory, result.data);
    if (!data.success) return emptyInventory([...gaps, failed.text]) + label();
    return (
      fenceJson({ ...data.output, gaps: [...new Set([...gaps, ...data.output.gaps])] }) +
      label(result.generation)
    );
  }
  return mapText(result, query.mode === "context", Math.round(clock() - start)) + label(result.generation);
}

export function mapText(result: Answer, context: boolean, elapsed = 0) {
  if (result.outcome === "timeout") return fence(result.text);
  if (result.saved !== undefined) return result.text + footer(result.saved, result.text, elapsed, context);
  return result.text;
}

function validRoute(target: string) {
  const path = target.split(/[?#]/, 1)[0] ?? "";
  try {
    const decoded = decodeURIComponent(target);
    return (
      printable(decoded) &&
      evidenceText(decoded) === decoded &&
      !/\s|%2f/i.test(path) &&
      !/\\|\/\/|\/\.{1,2}(?:\/|$)/.test(decodeURIComponent(path))
    );
  } catch {
    return false;
  }
}
export function contextTarget(q: { target: string | null; details?: boolean }) {
  const value = q.target ?? "";
  if (value.startsWith("/")) return validRoute(value);
  const file =
    /^(?:[\w.-]+:)?[\p{L}\p{M}\p{N}_. /-]+$/u.test(value) &&
    /[:/.]/.test(value) &&
    value.split(/[:/]/).every((part) => part && part !== "." && part !== "..");
  const symbol = value.split(".").every((part) => /^[$_\p{ID_Start}][$\p{ID_Continue}]*$/u.test(part));
  return !q.details && (file || symbol);
}

function limitError(q: Query) {
  if ((q.timeout !== null || q.max_nodes !== null) && !["trace", "find"].includes(q.mode))
    return "Only find and trace take a timeout or node limit.";
  if (q.timeout !== null && !(q.timeout >= 0.25 && q.timeout <= 5))
    return "Use a timeout from 0.25 to 5.0 seconds.";
  if (q.max_nodes !== null && (q.max_nodes < 100 || q.max_nodes > 50000))
    return "Use a node limit from 100 to 50000.";
}
function invalid(q: Query) {
  const limit = limitError(q);
  if (limit) return limit;
  const defaults = v.parse(schema, { mode: q.mode });
  const extra = (...keys: string[]) =>
    Object.entries(q).some(([key, value]) => !keys.includes(key) && defaults[key as keyof Query] !== value);
  switch (q.mode) {
    case "context":
      if (!contextTarget(q) || extra("target", "details", "inventory"))
        return "Context needs only a route, symbol or file. Use details with a route.";
      break;
    case "impact":
      if (!q.target?.trim() || q.top < 1 || extra("target", "top", "after", "details"))
        return "Impact needs a target and a positive top. After and details are optional.";
      break;
    case "unresolved":
      if (!q.files && (q.reason !== null || q.after !== null || q.details))
        return "Use details, reason and after only with files.";
      if (extra("source", "files", "details", "reason", "after"))
        return "Unresolved takes only source, files, details, reason and after.";
      break;
    default:
      return searchError(q, extra);
  }
}

function searchError(q: Query, extra: (...keys: string[]) => boolean) {
  if (q.source !== null || q.reason !== null || q.after !== null || q.files || q.details || q.inventory)
    return `${q.mode === "trace" ? "Trace" : "Find"} takes no source, files, details, reason or after.`;
  if (q.mode === "trace") return traceError(q);
  if (!q.target?.trim() || (q.page ?? 1) < 1 || extra("target", "gaps", "page", "timeout", "max_nodes"))
    return "Find needs a target and accepts page, gaps, a timeout and a node limit.";
}

let build: string | undefined;
function footer(ms: number, text: string, elapsed: number, context: boolean) {
  const saved = ms ? new Date(ms).toISOString() : "unknown";
  build ??= buildHash();
  if (context)
    return `\nmap saved saved=${saved} version=${VERSION} build=${build} bytes=${Buffer.byteLength(text)}`;
  return `\nmap saved freshness=unchecked bytes=${Buffer.byteLength(text)} ms=${elapsed} saved=${saved} version=${VERSION} build=${build}`;
}

const failed = {
  text: "Gap: Could not read the saved map. Check permissions and run /dokimos:map.",
  outcome: "failed" as const,
};
function guarded(request: Request) {
  const input = JSON.stringify(request);
  if (Buffer.byteLength(input) > 1048576) return "Shorten this Map Lookup.";
  const timeout = Math.round((request.q?.timeout ?? 1) * 1000);
  const decode = (row: Reply) => receive(row, timeout, !!request.q?.details && request.q.mode === "context");
  return {
    sync: (run: Runner = spawnSync) => decode(runReader(run, "map-report", input, timeout)),
    read: async (signal: AbortSignal, launch = readAsync) => decode(await launch(input, timeout, signal)),
  };
}

function receive(result: Reply, timeout: number, details: boolean): Answer {
  if ((result.error as NodeJS.ErrnoException | undefined)?.code === "ETIMEDOUT")
    return {
      text: `Gap: Read deadline exceeded. Lookup stopped (${timeout} ms deadline). Paths remaining unknown.`,
      outcome: "timeout",
    };
  if (result.status !== 0) return failed;
  try {
    const row = JSON.parse(result.stdout);
    if (
      (row?.unavailable === "absent" || row?.unavailable === "incompatible") &&
      Object.keys(row).length === 1
    ) {
      const why = row.unavailable === "absent" ? "No saved map" : "Map extraction changed";
      return { outcome: "unavailable", text: `Gap: ${why}. Run /dokimos:map (map sync) before lookup.` };
    }
    if (typeof row?.text !== "string" || !["ok", "invalid", "failed", "timeout"].includes(row.outcome))
      return failed;
    if (details && row.outcome !== "ok") return failed;
    if (row.data && row.data.generation !== row.generation) return failed;
    return row;
  } catch {
    return failed;
  }
}

export async function readInventories(jobs: ReturnType<typeof contextReaders>, launch = readAsync) {
  const stop = new AbortController();
  const cancel = () => stop.abort(new Error("Lookup interrupted."));
  const signals = ["SIGTERM", "SIGINT", "SIGHUP"] as const;
  for (const signal of signals) process.on(signal, cancel);
  const rows: Answer[] = [];
  let generation: string | undefined;
  async function read(job: (typeof jobs)[number]) {
    const row = await job.read(stop.signal, launch);
    if (row.outcome === "invalid") throw new Error(row.text);
    if (row.outcome === "ok") {
      generation ??= row.generation;
      if (generation !== row.generation) throw new Error("Map changed. Repeat this lookup.");
    }
    return row;
  }
  try {
    while (rows.length < jobs.length) {
      const pair = jobs.slice(rows.length, rows.length + (rows.length ? 2 : 1)).map(read);
      try {
        rows.push(...(await Promise.all(pair)));
      } catch (error) {
        stop.abort(error);
        await Promise.allSettled(pair);
        throw error;
      }
      stop.signal.throwIfAborted();
      if (rows.some((r) => r.outcome === "unavailable")) break;
    }
    return rows;
  } finally {
    for (const signal of signals) process.off(signal, cancel);
  }
}
