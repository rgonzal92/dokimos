import { join } from "node:path";
import * as v from "valibot";
import type { Command, StepResult } from "../browser/types.ts";
import { knownId, loadConfig } from "../core/config.ts";
import { act, mapQuery, reset, snapshot } from "../core/models.ts";
import type { BrowserPort, Options } from "./_protocol.ts";
import { content, error, hint, installedBuild, object, type Payload, stale } from "./_protocol.ts";
import { mapReply } from "./map-lookup.ts";

const discovery = v.strictObject({
  ...mapQuery.entries,
  plan_id: v.optional(v.pipe(v.string(), v.check(knownId))),
});
const schemas = { browser_act: act, browser_snapshot: snapshot, browser_reset: reset, map_query: discovery };
type Usage = { calls: number; bytes: number; ms: number };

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
function localTime(date: Date) {
  const minutes = -date.getTimezoneOffset();
  const local = new Date(date.valueOf() + minutes * 60000).toISOString().slice(0, -1);
  const two = (n: number) => String(Math.abs(n)).padStart(2, "0");
  return `${local + (minutes >= 0 ? "+" : "-") + two(Math.trunc(minutes / 60))}:${two(minutes % 60)}`;
}
function compact(result: StepResult) {
  const keep = new Set(["ok", "steps_completed", "current_url", "errors_observed", "evidence"]);
  const cache = result.cache.filter(([, outcome]) => outcome !== "reused");
  const body = Object.fromEntries(
    Object.entries({
      ...result,
      cache,
      matched_route: result.route_status ? null : result.matched_route,
    }).filter(([k, v]) => keep.has(k) || (v != null && v !== false && (!Array.isArray(v) || v.length))),
  );
  return content(JSON.stringify(body), !result.ok || !!result.unattempted?.length);
}
export class Dispatch {
  #workspace: string;
  #options: Options;
  #browser?: BrowserPort;
  #map: string;
  #usage = new Map<string, Usage>();
  #build: string;
  constructor(workspace: string, options: Options, build: string) {
    this.#build = build;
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
  #matches() {
    return this.#build && installedBuild(this.#options.plugin) === this.#build;
  }
  async #info() {
    const settings = await (await this.#host()).info();
    const installed = this.#matches() ? "match" : "changed";
    const [mode, page] = settings.split("\n");
    const now = localTime(this.#options.clock?.() ?? new Date());
    return content(`${this.#build}\n${mode} installed=${installed}\nnow=${now}\n${page ?? "page=none"}`);
  }
  async #execute(cmd: Command) {
    if (!this.#matches()) return stale();
    const result = await (await this.#host()).execute(cmd);
    if (result.error) return content(result.error, true);
    return result.result ? compact(result.result) : content(result.text);
  }
  #lookup({ plan_id: plan, ...query }: v.InferOutput<typeof discovery>) {
    const read = () => {
      const ledger = join(this.#workspace, ".dokimos/ledger.db");
      const answer =
        this.#options.lookup?.(this.#map, ledger, query) ??
        mapReply(this.#map, ledger, query, { scoped: !!plan });
      return typeof answer === "string" ? { text: answer, failed: false } : answer;
    };
    if (!plan) {
      const { text, failed } = read();
      return content(text, failed);
    }
    const limit = loadConfig(join(this.#workspace, ".dokimos/config.toml"), { safe: true }).map
      .discovery_lookups;
    const maxCalls = Math.max(limit * 4, 60);
    const used = this.#usage.get(plan) ?? { calls: 0, bytes: 0, ms: 0 };
    if (!used.calls && this.#usage.size >= 256)
      return content("Gap: Too many active plans. Stop discovery.", true);
    if (used.calls >= maxCalls || used.bytes >= 240000 || used.ms >= 240000)
      return content("Gap: Discovery safety limit reached. Stop and record unresolved work.", true);
    this.#usage.set(plan, used);
    used.calls++;
    const clock = this.#options.elapsed ?? (() => performance.now());
    const start = clock();
    let result: ReturnType<typeof read>;
    try {
      result = read();
    } finally {
      used.ms += clock() - start;
    }
    used.bytes += Buffer.byteLength(result.text);
    const over = used.calls > limit || used.bytes > 30000 || used.ms > 60000;
    const note = over
      ? " · Notice: Discovery budget reached; stop unless a named requirement remains unresolved."
      : "";
    const meter = `MCP only: ${used.calls}/${limit} lookups, ${used.bytes}/30000 bytes, ${Math.ceil(used.ms)}/60000 ms${note}`;
    return content(`${result.text}\n${meter}`, result.failed);
  }
  async call(params: Record<string, unknown>): Promise<Payload> {
    const request = v.safeParse(envelope, params);
    if (!request.success) return error(-32602, "Expected tool name and arguments in an object.");
    const { name } = request.output;
    if (!Object.hasOwn(schemas, name)) return error(-32602, "Unknown tool");
    const args = params.arguments ?? {};
    if (name === "browser_snapshot" && object(args) && "info_only" in args) {
      if (Object.keys(args).length !== 1 || args.info_only !== true)
        return error(-32602, "Use info_only=true alone.");
      return { result: await this.#info() };
    }
    const parsed = v.safeParse(schemas[name as keyof typeof schemas], args);
    if (!parsed.success) {
      return error(-32602, hint(name, parsed.issues[0]?.path?.map((p) => p.key) ?? []));
    }
    const cmd = parsed.output;
    return { result: "mode" in cmd ? this.#lookup(cmd) : await this.#execute(cmd) };
  }
  async close() {
    await this.#browser?.close();
  }
}
