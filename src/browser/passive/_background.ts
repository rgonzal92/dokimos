import { hash } from "node:crypto";
import { matchesGlob } from "node:path";
import type { Frame, Page, Request, Response } from "playwright-core";
import { allowed, type loadConfig, signInUrl } from "../../core/config.ts";
import { bindApiPath, matchesRoute, pageRoute, passiveApiPath } from "../../core/endpoints.ts";
import { bounded, type clock } from "../_timeout.ts";
import type { PointerGate } from "../types.ts";
import { evaluate, observe, world } from "./_observe.ts";
import { type Operations, object } from "./_operations.ts";

export type ExpectedHttp = {
  status: number;
  routes: string[];
  path?: string;
  method?: string;
  record?: string;
};
function matchesExpectedHttp(exp: ExpectedHttp, request: Request, app: App) {
  const url = new URL(request.url());
  if (
    !allowed(app, url.href, true) ||
    signInUrl(app, url.href) ||
    request.redirectedFrom() ||
    request.method() !== (exp.method || "GET")
  )
    return false;
  if (
    exp.path
      ? !["fetch", "xhr", "document"].includes(request.resourceType())
      : request.resourceType() !== "document"
  )
    return false;
  const routes = exp.path ? [exp.path] : exp.routes;
  return routes.some((route) => {
    const path = pageRoute(route);
    if (!path.includes("/:")) return path === url.pathname;
    if (!exp.record || !/^[a-z0-9][a-z0-9_.-]*$/i.test(exp.record)) return false;
    return path.replace("/:id", `/${exp.record}`) === url.pathname;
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

export type ApiCheck = {
  method: "POST" | "PUT" | "DELETE" | "PATCH";
  path: string;
  status: number;
  requires?: "status" | "json" | "graphql" | "readback";
};
export type ApiResult = { status: number; gap?: never } | { gap: string; status?: never };
type Config = ReturnType<typeof loadConfig>;

const listen = `(() => {
  let count=0;
  function before(event) { if (event.isTrusted) count++; }
  addEventListener("click", before, true);
  globalThis.finish=()=>{
    removeEventListener("click",before,true);
    delete globalThis.finish;
    clearTimeout(expire);
    return count===1;
  };
  const expire=setTimeout(finish,30000);
  return true;
})()`;

export function restriction(check: ApiCheck) {
  if (check.requires === "readback")
    return "Independent API reads are disabled. The saved value remains unverified.";
  if (check.requires === "json" || check.requires === "graphql")
    return "Body values require a separate check. Only HTTP status can be verified here.";
  if (
    !Number.isSafeInteger(check.status) ||
    check.status < 200 ||
    (check.status >= 300 && check.status < 400) ||
    check.status > 599
  )
    return "Use a 2xx, 4xx or 5xx status.";
  if (
    !["PATCH", "POST", "PUT", "DELETE"].includes(check.method) ||
    (check.requires && check.requires !== "status")
  )
    return "Unsupported API check.";
}
function target(cfg: Config, url: string, path: string, selected?: string) {
  if (!allowed(cfg.app, url, true) || signInUrl(cfg.app, url)) return;
  if (!passiveApiPath(path)) return;
  const endpoint = new URL(path, url);
  if (!allowed(cfg.app, endpoint.href)) return;
  if (selected !== undefined) {
    const bound = bindApiPath(pageRoute(selected), new URL(url).pathname, endpoint.pathname);
    if (!bound) return;
    endpoint.pathname = bound;
  }
  if (!signInUrl(cfg.app, endpoint.href) && !cfg.app.graphql_paths.includes(endpoint.pathname))
    return endpoint;
}

export class LiveRequests {
  readonly #known = new Set<Request>();
  #excess = new WeakSet<Request>();
  #count = 0;
  #closed = false;
  add(req: Request) {
    if (this.#closed) return;
    if (this.#known.size < 500) this.#known.add(req);
    else {
      this.#excess.add(req);
      this.#count++;
    }
  }
  delete(req: Request) {
    this.#known.delete(req);
    if (this.#excess.delete(req)) this.#count--;
  }
  get incomplete() {
    return this.#closed || this.#count > 0;
  }
  conflicts(matches: (req: Request) => boolean) {
    for (const req of this.#known) if (matches(req)) return true;
    return this.incomplete;
  }
  close() {
    this.#closed = true;
    this.#known.clear();
    this.#excess = new WeakSet();
    this.#count = 0;
  }
}

export class Denial {
  #candidate?: Request;
  #count = 0;
  readonly #exp: ExpectedHttp;
  readonly #app: App;
  constructor(exp: ExpectedHttp, app: App, live: LiveRequests) {
    this.#exp = exp;
    this.#app = app;
    if (live.conflicts((req) => matchesExpectedHttp(exp, req, app))) this.#count++;
  }
  start(request: Request, dispatched: boolean) {
    if (!matchesExpectedHttp(this.#exp, request, this.#app)) return;
    this.#count++;
    if (dispatched && this.#count === 1) this.#candidate = request;
  }
  get ambiguous() {
    return this.#count > 1;
  }
  expected(response: Response) {
    return (
      !this.ambiguous && this.#candidate === response.request() && this.#exp.status === response.status()
    );
  }
}
class ApiTraffic {
  readonly #live: LiveRequests;
  #url: URL;
  #seen?: Set<string>;
  #request?: Request;
  #ambiguous = false;
  #dispatched = false;
  readonly #settled = Promise.withResolvers<void>();
  #finished = false;
  #status = 0;
  constructor(url: URL, live: LiveRequests) {
    this.#url = url;
    if (url.pathname.includes("/:")) this.#seen = new Set();
    this.#live = live;
    this.#ambiguous = live.conflicts((req) => this.#matches(req));
  }
  bind(url: URL) {
    if (this.#seen?.has(url.pathname)) this.#ambiguous = true;
    this.#url = url;
    this.#seen = undefined;
  }
  #matches(req: Request) {
    if (!["fetch", "xhr"].includes(req.resourceType())) return false;
    const url = new URL(req.url());
    if (this.#url.origin !== url.origin) return false;
    if (!this.#seen) return this.#url.pathname === url.pathname;
    if (!matchesRoute(this.#url.pathname, url.pathname)) return false;
    if (this.#seen.size >= 500) return true;
    this.#seen.add(url.pathname);
    return false;
  }
  #start = (req: Request) => {
    if (!this.#dispatched && this.#live.incomplete) this.#ambiguous = true;
    if (this.#ambiguous || !this.#matches(req)) return;
    if (this.#request || !this.#dispatched) this.#ambiguous = true;
    else this.#request = req;
  };
  #response = (reply: Response) => {
    if (reply.request() === this.#request && !reply.fromServiceWorker()) this.#status = reply.status();
  };
  #end = (req: Request) => {
    if (req !== this.#request) return;
    this.#finished = true;
    this.#settled.resolve();
  };
  async wait() {
    if (this.#dispatched && !this.#ambiguous) await this.#settled.promise;
  }
  get ambiguous() {
    return this.#ambiguous;
  }
  async act(click: (dispatch: PointerGate) => Promise<void>) {
    let open = true;
    try {
      await click((phase) => {
        if (!open || this.#dispatched || this.#ambiguous || this.#live.incomplete) return false;
        if (phase === "click") this.#dispatched = true;
        return true;
      });
    } finally {
      open = false;
    }
  }
  async watch(page: Page, work: () => Promise<ApiResult>): Promise<ApiResult> {
    const moved = (frame: Frame) => {
      if (!this.#dispatched && frame === page.mainFrame()) this.#ambiguous = true;
    };
    try {
      page.on("framenavigated", moved);
      page.on("request", this.#start).on("response", this.#response).on("requestfinished", this.#end);
      const result = await work();
      return this.#ambiguous ? { gap: "ambiguous" } : result;
    } finally {
      page.off("framenavigated", moved);
      page.off("request", this.#start).off("response", this.#response).off("requestfinished", this.#end);
    }
  }
  result(page: Page, method: string, attributed: boolean): ApiResult {
    const req = this.#request,
      status = this.#status;
    if (!req || req.method() !== method || !this.#finished || status < 200 || status > 599)
      return { gap: "incomplete" };
    if (req.redirectedFrom() || req.redirectedTo() || (status >= 300 && status < 400))
      return { gap: "redirect" };
    if (!attributed || req.frame() !== page.mainFrame()) return { gap: "unattributed" };
    return { status };
  }
}

export async function api(
  page: Page,
  cfg: Config,
  active: LiveRequests,
  check: ApiCheck,
  route: string | (() => Promise<string>),
  action: {
    time: typeof clock;
    verify: () => Promise<void>;
    click: (dispatch: PointerGate) => Promise<void>;
  },
): Promise<ApiResult> {
  const initial = page.url();
  const probe = target(cfg, initial, check.path, typeof route === "string" ? route : undefined);
  const unsupported = { gap: "Unsupported API path. Open the selected Page on the application origin." };
  if (!probe) {
    if (typeof route === "function") await route();
    return unsupported;
  }
  const traffic = new ApiTraffic(probe, active);
  return traffic.watch(page, async () => {
    if (typeof route === "function") {
      const selected = await route();
      const url = target(cfg, initial, check.path, selected);
      if (!url) return unsupported;
      traffic.bind(url);
    }
    await action.verify();
    if (traffic.ambiguous || initial !== page.url()) return { gap: "ambiguous" };
    const act = async (ready: boolean) => {
      if (!ready) return;
      await action.verify();
      if (traffic.ambiguous || initial !== page.url()) return;
      await traffic.act(action.click);
    };
    return observe<ApiResult>(
      page,
      act,
      async (cdp, onCancel) => {
        const { context } = await world(cdp);
        if (!Number.isSafeInteger(context) || context <= 0) throw new Error();
        onCancel(() => evaluate(cdp, context, "globalThis.finish?.()"));
        if ((await evaluate(cdp, context, listen)).value !== true) throw new Error();
        return async () => {
          await bounded(
            traffic.wait(),
            cfg.browser.settle_timeout_seconds * 1000,
            undefined,
            action.time,
          ).catch(() => {});
          const clicked = await evaluate(cdp, context, "finish()", true);
          return traffic.result(page, check.method, clicked.value === true && initial === page.url());
        };
      },
      () => ({ gap: "unavailable" }),
      action.time,
    );
  });
}
