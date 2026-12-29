import type { Page, Request, Response } from "playwright-core";
import { allowed, type loadConfig, signInUrl } from "../../core/config.ts";
import { normalizeRoute, pageRoute, recordId } from "../../core/endpoints.ts";
import { isPrivate } from "../../core/sanitize.ts";
import type { PointerGate } from "../types.ts";
import { evaluate, observe, world } from "./_observe.ts";

export type ApiCheck = {
  method: "POST" | "PUT" | "DELETE" | "PATCH";
  path: string;
  status: number;
  requires?: "status" | "json" | "graphql" | "readback";
};
export type ApiResult = { status: number; gap?: never } | { gap: string; status?: never };
type Config = ReturnType<typeof loadConfig>;

const listen = `(() => {
  let start,end,click,count=0;
  function before(event) {
    if (!event.isTrusted) return;
    count++;
    click=event;
    start=performance.now();
  }
  function after(event) {
    if (click===event) end=performance.now();
  }
  addEventListener("click", before, true);
  addEventListener("click", after);
  globalThis.finish=path=>{
    removeEventListener("click",before,true);
    removeEventListener("click",after);
    delete globalThis.finish;
    clearTimeout(expire);
    if (!path||count!==1||end===undefined) return false;
    const matches=performance.getEntriesByName(location.origin + path,"resource")
      .filter(entry=>["fetch","xmlhttprequest"].includes(entry.initiatorType)
        && start<=entry.startTime&&entry.startTime<=end);
    return matches.length===1 && matches[0].workerStart===0;
  };
  const expire=setTimeout(finish,30000);
  return true;
})()`;

export function restriction(check: ApiCheck) {
  if (check.requires === "readback")
    return "Independent API reads are disabled. The saved value remains unverified.";
  if (check.requires === "json" || check.requires === "graphql")
    return "Body values require a separate check. Only HTTP status can be verified here.";
  if (!Number.isSafeInteger(check.status) || check.status < 200 || check.status >= 300)
    return "Only a successful HTTP status can earn credit.";
  if (
    !["PATCH", "POST", "PUT", "DELETE"].includes(check.method) ||
    (check.requires && check.requires !== "status")
  )
    return "Unsupported API check.";
}
function target(cfg: Config, url: string, path: string, route: string) {
  if (!allowed(cfg.app, url, true) || signInUrl(cfg.app, url)) return;
  if (!/^\/[A-Za-z][a-zA-Z_-]{0,39}(?:\/(?:[a-zA-Z][a-zA-Z_-]{0,39}|:id)){0,5}$/.test(path)) return;
  if (isPrivate(path) || /graphql/i.test(path) || signInUrl(cfg.app, new URL(path, url).href)) return;
  if (pageRoute(route) !== normalizeRoute(url)) return;
  if (path.includes(":id")) {
    const id = recordId(pageRoute(route), new URL(url).pathname);
    if (!id || path.indexOf(":id") !== path.lastIndexOf(":id")) return;
    path = path.replace(":id", id);
  }
  if (!cfg.app.graphql_paths.includes(path)) return new URL(path, url);
}

class Traffic {
  readonly #url: URL;
  #request?: Request;
  #ambiguous = false;
  #dispatched = false;
  #finished = false;
  #status = 0;
  constructor(url: URL, live: ReadonlySet<Request>) {
    this.#url = url;
    for (const req of live) {
      if (this.#matches(req)) {
        this.#ambiguous = true;
        break;
      }
    }
  }
  #matches(req: Request) {
    if (!["fetch", "xhr"].includes(req.resourceType())) return false;
    const url = new URL(req.url());
    return this.#url.pathname === url.pathname && this.#url.origin === url.origin;
  }
  #start = (req: Request) => {
    if (!this.#matches(req)) return;
    if (this.#request || !this.#dispatched) this.#ambiguous = true;
    this.#request = req;
  };
  #response = (reply: Response) => {
    if (reply.request() === this.#request && !reply.fromServiceWorker()) this.#status = reply.status();
  };
  #end = (req: Request) => {
    if (req === this.#request) this.#finished = true;
  };
  get ambiguous() {
    return this.#ambiguous;
  }
  dispatch: PointerGate = (phase) => {
    if (this.#ambiguous) return false;
    if (phase === "click") this.#dispatched = true;
    return true;
  };
  async watch(page: Page, work: () => Promise<ApiResult>): Promise<ApiResult> {
    try {
      page.on("request", this.#start).on("response", this.#response).on("requestfinished", this.#end);
      const result = await work();
      return this.#ambiguous ? { gap: "ambiguous" } : result;
    } finally {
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
    if (!attributed || req.frame() !== page.mainFrame() || req.url() !== this.#url.href)
      return { gap: "unattributed" };
    return { status };
  }
}

export async function api(
  page: Page,
  cfg: Config,
  active: ReadonlySet<Request>,
  check: ApiCheck,
  route: string,
  action: { verify: () => Promise<void>; click: (dispatch: PointerGate) => Promise<void> },
): Promise<ApiResult> {
  const initial = page.url();
  const url = target(cfg, initial, check.path, route);
  if (!url) return { gap: "Unsupported API path. Open the selected Page on the application origin." };
  const traffic = new Traffic(url, active);
  return traffic.watch(page, async () => {
    await action.verify();
    if (traffic.ambiguous) return { gap: "ambiguous" };
    const act = async (ready: boolean) => {
      if (!ready) return;
      await action.verify();
      if (traffic.ambiguous || initial !== page.url()) return;
      await action.click(traffic.dispatch);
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
          const clicked = await evaluate(cdp, context, `finish(${JSON.stringify(url.pathname)})`, true);
          return traffic.result(page, check.method, clicked.value === true && initial === page.url());
        };
      },
      () => ({ gap: "unavailable" }),
    );
  });
}
