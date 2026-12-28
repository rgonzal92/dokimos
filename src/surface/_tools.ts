import { join } from "node:path";
import * as v from "valibot";
import type { Command, StepResult } from "../browser/types.ts";
import { act, mapQuery, reset, snapshot } from "../core/models.ts";
import { recordUsage } from "../store/usage.ts";
import type { BrowserPort, Options } from "./_protocol.ts";
import { buildInfo, content, error, hint, object, type Payload } from "./_protocol.ts";
import { lookupMap } from "./map-lookup.ts";

const schemas = { browser_act: act, browser_snapshot: snapshot, browser_reset: reset, map_query: mapQuery };
const optional = <T extends v.ObjectEntries>(entries: T) =>
  v.optional(v.pipe(v.custom<Record<string, unknown>>(object), v.looseObject(entries)));
const envelope = v.object({
  name: v.string(),
  arguments: optional({}),
  task: optional({ ttl: v.optional(v.number()) }),
  _meta: optional({
    progressToken: v.optional(v.union([v.string(), v.pipe(v.number(), v.safeInteger())])),
    "io.modelcontextprotocol/related-task": optional({ taskId: v.string() }),
  }),
});
const elapsed = (start: number) => Math.floor(performance.now() - start);
function measured(start: number, text: string, failed = false) {
  return content(`${text}\nusage bytes=${Buffer.byteLength(text)} ms=${elapsed(start)}`, failed);
}
function localTime(date: Date) {
  const minutes = -date.getTimezoneOffset();
  const local = new Date(date.valueOf() + minutes * 60000).toISOString().slice(0, -1);
  const two = (n: number) => String(Math.abs(n)).padStart(2, "0");
  return `${local + (minutes >= 0 ? "+" : "-") + two(Math.trunc(minutes / 60))}:${two(minutes % 60)}`;
}
function compact(result: StepResult, start: number) {
  const keep = new Set(["ok", "steps_completed", "current_url", "errors_observed", "evidence", "cache"]);
  const body = Object.fromEntries(
    Object.entries(result).filter(
      ([k, v]) => keep.has(k) || (v != null && v !== false && (!Array.isArray(v) || v.length)),
    ),
  );
  const usage = [Buffer.byteLength(JSON.stringify(body)), elapsed(start)];
  return content(JSON.stringify({ ...body, usage }), !result.ok || !!result.unattempted?.length);
}
export class Dispatch {
  #workspace: string;
  #options: Options;
  #browser?: BrowserPort;
  #map: string;
  #build = buildInfo();
  constructor(workspace: string, options: Options) {
    this.#workspace = workspace;
    this.#options = options;
    this.#map = join(workspace, ".dokimos/map.db");
    this.#browser = options.browser;
  }
  async #host() {
    if (!this.#browser) {
      const { Browser } = await import("../browser/hosts/index.ts");
      this.#browser = new Browser(this.#workspace);
    }
    return this.#browser;
  }
  async #info(start: number) {
    const settings = await (await this.#host()).info();
    let installed = "unknown";
    try {
      installed = buildInfo(this.#options.plugin) === this.#build ? "match" : "changed";
    } catch {
      installed = "changed";
    }
    const [mode, page] = settings.split("\n");
    const now = localTime(this.#options.clock?.() ?? new Date());
    return measured(
      start,
      `${this.#build}\n${mode} installed=${installed}\nnow=${now}\n${page ?? "page=none"}`,
    );
  }
  async #execute(cmd: Command, start: number) {
    const result = await (await this.#host()).execute(cmd);
    if (result.error) return content(result.error, true);
    return result.result ? compact(result.result, start) : measured(start, result.text);
  }
  #lookup(query: v.InferOutput<typeof mapQuery>, start: number) {
    const lookup =
      this.#options.lookup ??
      ((map: string, ledger: string, query: v.InferOutput<typeof mapQuery>) =>
        lookupMap(map, ledger, query, { surface: "mcp" }));
    const answer = lookup(this.#map, join(this.#workspace, ".dokimos/ledger.db"), query);
    return typeof answer === "string" ? measured(start, answer) : measured(start, answer.text, answer.failed);
  }
  async call(params: Record<string, unknown>): Promise<Payload> {
    const start = performance.now();
    const request = v.safeParse(envelope, params);
    if (!request.success) return error(-32602, "Expected tool name and arguments in an object.");
    const { name } = request.output;
    if (!Object.hasOwn(schemas, name)) return error(-32602, "Unknown tool");
    const args = params.arguments ?? {};
    if (name === "browser_snapshot" && object(args) && "info_only" in args) {
      if (Object.keys(args).length !== 1 || args.info_only !== true)
        return error(-32602, "Use info_only=true alone.");
      return { result: await this.#info(start) };
    }
    const parsed = v.safeParse(schemas[name as keyof typeof schemas], args);
    if (!parsed.success) {
      const message = hint(name, parsed.issues[0]?.path?.map((p) => p.key) ?? []);
      if (name === "map_query") {
        const mode = object(args) && typeof args.mode === "string" ? args.mode : "unknown";
        recordUsage(this.#map, "mcp", mode, "invalid", Buffer.byteLength(message), elapsed(start));
      }
      return error(-32602, message);
    }
    const cmd = parsed.output;
    return { result: "mode" in cmd ? this.#lookup(cmd, start) : await this.#execute(cmd, start) };
  }
  async close() {
    await this.#browser?.close();
  }
}
