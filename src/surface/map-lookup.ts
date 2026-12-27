import {
  type SpawnSyncOptionsWithStringEncoding,
  type SpawnSyncReturns,
  spawnSync,
} from "node:child_process";
import { fileURLToPath } from "node:url";
import * as v from "valibot";
import { buildHash } from "../core/build.ts";
import { mapQuery } from "../core/models.ts";
import { fence } from "../core/sanitize.ts";
import { recordUsage } from "../store/usage.ts";
import { VERSION } from "../version.ts";
import { emptyInventory } from "./context-packet.ts";
import type { Answer, Request } from "./map-report.ts";

const schema = v.strictObject({ ...mapQuery.entries, inventory: v.optional(v.boolean(), false) });
type Runner = (
  command: string,
  args: string[],
  options: SpawnSyncOptionsWithStringEncoding,
) => SpawnSyncReturns<string>;
type Query = v.InferOutput<typeof schema>;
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

function answer(map: string, ledger: string, input: v.InferInput<typeof schema>, run: Runner): Answer {
  const parsed = v.safeParse(schema, input);
  if (!parsed.success) return { text: "Check the Map Lookup options.", outcome: "invalid" };
  const q = parsed.output;
  const error = invalid(q);
  return error ? { text: error, outcome: "invalid" } : guarded({ map, ledger, q }, run);
}

export function lookupMap(
  mapDbPath: string,
  ledgerDbPath: string,
  query: v.InferInput<typeof schema>,
  {
    surface = "cli",
    clock = () => performance.now(),
    run = spawnSync,
  }: { surface?: "cli" | "mcp"; clock?: () => number; run?: Runner } = {},
) {
  const start = clock();
  const result = answer(mapDbPath, ledgerDbPath, query, run);
  if (query.mode === "context" && (query.details || query.inventory) && result.outcome !== "ok")
    result.text = emptyInventory(result.text);
  if (result.saved !== undefined)
    result.text += footer(result.saved, result.text, Math.round(clock() - start), query.mode === "context");
  recordUsage(
    mapDbPath,
    surface,
    query.mode,
    result.outcome,
    Buffer.byteLength(result.text),
    Math.max(0, Math.round(clock() - start)),
  );
  return result.text;
}

function contextTarget(q: Query) {
  const value = q.target ?? "";
  if (value.startsWith("/")) return true;
  const file =
    /\.(?:[mc]?[tj]sx?|cs|gql|graphql|json)$/i.test(value) &&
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
      if (!q.target?.trim() || q.top < 1 || extra("target", "top", "after"))
        return "Impact needs a target and a positive top. Only after is optional.";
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

function guarded(request: Request, run: Runner): Answer {
  const input = JSON.stringify(request);
  if (Buffer.byteLength(input) > 1048576) return { text: "Shorten this Map Lookup.", outcome: "invalid" };
  const timeout = Math.round((request.q.timeout ?? 0.25) * 1000);
  const result = run(process.execPath, [fileURLToPath(new URL("./map-report.ts", import.meta.url))], {
    input,
    timeout,
    killSignal: "SIGKILL",
    maxBuffer: 1048576,
    encoding: "utf8",
  });
  if ((result.error as NodeJS.ErrnoException | undefined)?.code === "ETIMEDOUT")
    return {
      text: fence(
        `Gap: Read deadline exceeded. Lookup stopped (${timeout} ms deadline). Paths remaining unknown.`,
      ),
      outcome: "timeout",
    };
  if (result.status !== 0)
    return {
      text: "Gap: Could not read the saved map. Check permissions and run /dokimos:map.",
      outcome: "failed",
    };
  return JSON.parse(result.stdout);
}
