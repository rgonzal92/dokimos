import { spawnSync } from "node:child_process";
import * as v from "valibot";
import { buildHash } from "../core/build.ts";
import { mapQuery } from "../core/models.ts";
import { dossier } from "../core/plan/index.ts";
import { fence, fenceJson } from "../core/sanitize.ts";
import { type Runner, runReader } from "../store/read-process.ts";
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
    [q.target, q.setting, q.criterion, q.cite].filter(Boolean).length !== 1 ||
    (q.focus !== null && !(q.focus && q.target)) ||
    (q.gaps !== null && q.cite) ||
    (q.page !== null && (!q.cite || q.page < 1))
  )
    return "Select one trace target. Use focus with a route or page with cite.";
}

export function answer(
  map: string,
  ledger: string,
  input: v.InferInput<typeof schema> | "generation",
  run: Runner = spawnSync,
  forTicket?: boolean,
): Answer {
  if (input === "generation") return guarded({ map }, run);
  const parsed = v.safeParse(schema, input);
  if (!parsed.success) return { text: "Check the Map Lookup options.", outcome: "invalid" };
  const q = parsed.output;
  const error = invalid(q);
  return error ? { text: error, outcome: "invalid" } : guarded({ map, ledger, q, forTicket }, run);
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
    if (query.details) {
      const data = v.safeParse(dossier, result.data);
      if (!data.success) return emptyInventory([...gaps, failed.text]) + label();
      return (
        fenceJson({ ...data.output, gaps: [...new Set([...gaps, ...data.output.gaps])] }) +
        label(result.generation)
      );
    }
  }
  return mapText(result, query.mode === "context", Math.round(clock() - start)) + label(result.generation);
}

export function mapText(result: Answer, context: boolean, elapsed = 0) {
  if (result.outcome === "timeout") return fence(result.text);
  if (result.saved !== undefined) return result.text + footer(result.saved, result.text, elapsed, context);
  return result.text;
}

export function contextTarget(q: { target: string | null; details?: boolean }) {
  const value = q.target ?? "";
  if (value.startsWith("/")) return true;
  const file =
    /\.(?:[mc]?[tj]sx?|cs|gql|graphql|json|ya?ml)$/i.test(value) &&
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
  if (!q.target?.trim() || extra("target", "gaps", "timeout", "max_nodes"))
    return "Find needs a target and takes only gaps, a timeout and a node limit.";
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
function guarded(request: Request, run: Runner): Answer {
  const input = JSON.stringify(request);
  if (Buffer.byteLength(input) > 1048576) return { text: "Shorten this Map Lookup.", outcome: "invalid" };
  const timeout = Math.round((request.q?.timeout ?? 0.25) * 1000);
  const result = runReader(run, "map-report", input, timeout);
  if ((result.error as NodeJS.ErrnoException | undefined)?.code === "ETIMEDOUT")
    return {
      text: `Gap: Read deadline exceeded. Lookup stopped (${timeout} ms deadline). Paths remaining unknown.`,
      outcome: "timeout",
    };
  if (result.status !== 0) return failed;
  try {
    const row: Answer = JSON.parse(result.stdout);
    if (
      request.q?.mode === "context" &&
      request.q.details &&
      (row.outcome !== "ok" || typeof row.text !== "string")
    )
      return failed;
    return row;
  } catch {
    return failed;
  }
}
