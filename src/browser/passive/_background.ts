import { hash } from "node:crypto";
import { matchesGlob } from "node:path";
import type { Request } from "playwright-core";
import type { loadConfig } from "../../core/config.ts";
import { pageRoute } from "../../core/endpoints.ts";
import { type Operations, object } from "./_operations.ts";

export type ExpectedHttp = { status: number; routes: string[]; path?: string };
export function matchesExpectedHttp(exp: ExpectedHttp | undefined, status: number, url: string) {
  if (!exp || status !== exp.status) return false;
  const pathname = new URL(url).pathname;
  const norm = pageRoute(pathname);
  if (exp.path) return norm === pageRoute(exp.path);
  return exp.routes.some((r) => {
    const target = pageRoute(r);
    return norm === target || norm === `/api${target}` || pathname === r || pathname === `/api${r}`;
  });
}

type App = ReturnType<typeof loadConfig>["app"];
export function noise(app: App, address: string) {
  const { host, hostname, pathname } = new URL(address);
  return app.ignore_noise.some((pattern) =>
    pattern.startsWith("/")
      ? matchesGlob(pathname, pattern)
      : matchesGlob(host + pathname, pattern) || matchesGlob(hostname + pathname, pattern),
  );
}

const quiet = 1000;
const recent = 60000;
const trace = /^(?:client_?request|trace|correlation)_?id$|^(?:nonce|_|cache_?bust(?:er)?)$/i;
const random = /^[0-9a-f]{8}-[0-9a-f-]{27}$|^[\w-]{20,}$/i;
const cursor = /^(?:after|before|cursor|since|(?:next|page|continuation)_?token|last_?(?:event|seen)_?id)$/i;
function current(value: unknown, now: number) {
  let time = Number.NaN;
  if (typeof value === "number") time = value;
  else if (typeof value === "string" && /^\d{10}(?:\d{3})?$/.test(value)) time = Number(value);
  else if (typeof value === "string" && /^\d{4}-\d\d-\d\dT\d\d:\d\d/.test(value)) time = Date.parse(value);
  return Math.abs(time - now) < recent || Math.abs(time * 1000 - now) < recent;
}
function changes([key, value]: [string, unknown]) {
  return trace.test(key) || cursor.test(key) || (/^request_?id$/i.test(key) && random.test(String(value)));
}
function normalize(value: unknown, now: number): unknown {
  if (current(value, now)) return "[now]";
  if (Array.isArray(value)) return value.map((item) => normalize(item, now));
  if (!object(value)) return value;
  const rows = Object.entries(value)
    .filter((entry) => !changes(entry))
    .map(([key, item]) => [key, normalize(item, now)] as const);
  return rows.sort(([a], [b]) => (a < b ? -1 : 1));
}

export type Traffic = { quiet: boolean; alone: boolean; key: string };
export class Background {
  readonly #app: App;
  readonly #now: () => number;
  #acting = false;
  #acted = Number.NEGATIVE_INFINITY;
  #ended = Number.NEGATIVE_INFINITY;
  readonly #seen = new Map<string, { count: number; after: number }>();
  constructor(app: App, now: () => number) {
    this.#app = app;
    this.#now = now;
  }
  gesture(active: boolean) {
    this.#acting = active;
    this.#acted = this.#now();
  }
  #sign(request: Request, graph: Operations | undefined) {
    const url = new URL(request.url());
    const found = graph?.entries;
    let parts: unknown;
    if (found?.length && found.every((o) => o.kind === "query"))
      parts = found.map(({ name, text, variables }) => [name, text.replace(/\s+/g, " "), variables]);
    else if (!graph && request.method() === "GET")
      parts = [...url.searchParams].map(([name, value]) => ({ [name]: value }));
    if (!parts) return "";
    try {
      const data = JSON.stringify([url.origin + url.pathname, normalize(parts, this.#now())]);
      return hash("sha256", data);
    } catch {
      return "";
    }
  }
  start(request: Request, graph: Operations | undefined, waiting: boolean): Traffic {
    const found = graph?.entries ?? [];
    const listed = ({ name }: { name: string }) =>
      this.#app.background_operations.some((pattern) => matchesGlob(name, pattern));
    const key = this.#sign(request, graph);
    const after = this.#now() - this.#acted;
    const alone = !this.#acting && !waiting && after >= quiet && this.#now() - this.#ended >= quiet;
    if (alone && key) this.#learn(key, after);
    const kept = found.length > 0 && found.every((o) => o.kind === "subscription" || listed(o));
    return { key, alone, quiet: kept };
  }
  #learn(key: string, after: number) {
    const last = this.#seen.get(key);
    if (last && Math.abs(last.after - after) < 250) return;
    if (this.#seen.size >= 500) this.#seen.clear();
    this.#seen.set(key, { count: (last?.count ?? 0) + 1, after });
  }
  end({ alone, quiet: kept }: Traffic) {
    if (!alone && !kept) this.#ended = this.#now();
  }
  repeats({ alone, key }: Traffic) {
    return alone && (this.#seen.get(key)?.count ?? 0) >= 2;
  }
}
