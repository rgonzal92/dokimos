import { setTimeout as sleep } from "node:timers/promises";
import type { CDPSession, Frame, Page, Request, Response } from "playwright-core";
import { allowed, type loadConfig, signInUrl } from "../../core/config.ts";
import { bounded } from "../_timeout.ts";
import { noise } from "./_background.ts";
import { type ChildOptions, Children } from "./_children.ts";

type Config = ReturnType<typeof loadConfig>;
const local401 = "HTTP 401 interrupted the action. Sign-in verified.";
const unknown401 =
  "Sign-in verification inconclusive. Check sign-in and reset before continuing. Never replay.";
const tabStop =
  "A tab is open that Dokimos may not close. Browser actions stopped. An approved reset closes all managed tabs. Never replay.";
export class HealthError extends Error {
  readonly beforeStep: string | undefined;
  constructor(message: string, beforeStep?: string) {
    super(message);
    this.beforeStep = beforeStep;
  }
}

export { bounded };

function top(page: Page, response: Response) {
  try {
    return response.request().isNavigationRequest() && response.frame() === page.mainFrame();
  } catch {
    return false;
  }
}
function blocked(cfg: Config, url: string, baseOnly = true) {
  return !allowed(cfg.app, url, baseOnly) || signInUrl(cfg.app, url);
}
function unsafe(page: Page, cfg: Config, reply: Response, baseOnly: boolean) {
  if (!top(page, reply)) return false;
  let request = reply.request().redirectedFrom();
  while (request) {
    if (blocked(cfg, request.url(), baseOnly)) return true;
    request = request.redirectedFrom();
  }
  return false;
}

function requireOk(reply: Response | null) {
  if (!reply?.ok()) {
    const code = reply ? `HTTP ${reply.status()}` : "no response";
    throw new HealthError(`Application returned ${code}. Cannot verify sign-in.`);
  }
}

function watchVerification(page: Page, cfg: Config, stop: AbortController) {
  const pending = new Map<Request, Response | null>();
  let failed: Response | null | undefined;
  let expired = false;
  const cancel = () => stop.abort();
  const expire = () => {
    expired = true;
    cancel();
  };
  const onResponse = (reply: Response) => {
    const req = reply.request();
    if (allowed(cfg.app, reply.url()) && reply.status() === 401) expire();
    if (req.isNavigationRequest() && pending.has(req)) {
      if (blocked(cfg, reply.url()) || unsafe(page, cfg, reply, true)) expire();
      pending.set(req, reply);
    }
  };
  const onFrame = (frame: Frame) => {
    if (frame === page.mainFrame() && signInUrl(cfg.app, frame.url())) expire();
  };
  const started = (req: Request) => {
    if (req.isNavigationRequest()) {
      try {
        if (req.frame() !== page.mainFrame()) return;
        const previous = req.redirectedFrom();
        if (previous) pending.delete(previous);
        pending.set(req, null);
      } catch {
        failed ??= null;
      }
    } else if (["fetch", "xhr"].includes(req.resourceType()) && !noise(cfg.app, req.url()))
      pending.set(req, null);
  };
  const done = (req: Request) => {
    const reply = pending.get(req);
    if (reply !== undefined && req.isNavigationRequest()) {
      if (!reply || req.failure()) failed ??= null;
      else if (!reply.ok()) {
        const waitingForRedirect = reply.status() >= 300 && reply.status() < 400;
        if (waitingForRedirect) return;
        failed ??= reply;
      }
    }
    pending.delete(req);
  };
  page
    .on("response", onResponse)
    .on("framenavigated", onFrame)
    .on("request", started)
    .on("requestfinished", done)
    .on("requestfailed", done)
    .on("close", cancel)
    .on("crash", cancel);
  const detach = () =>
    page
      .off("response", onResponse)
      .off("framenavigated", onFrame)
      .off("request", started)
      .off("requestfinished", done)
      .off("requestfailed", done)
      .off("close", cancel)
      .off("crash", cancel);
  return {
    detach,
    get pending() {
      return pending.size > 0;
    },
    get expired() {
      return expired;
    },
    check() {
      if (failed !== undefined) requireOk(failed);
      if (pending.size) throw new HealthError("Verification did not finish.");
    },
  };
}

const time = {
  now: () => performance.now(),
  sleep: (ms: number, signal: AbortSignal) => sleep<void>(ms, undefined, { signal }),
};
export async function verifyPage(page: Page, cfg: Config, clock = time): Promise<"VALID" | "EXPIRED"> {
  const stop = new AbortController();
  const watch = watchVerification(page, cfg, stop);
  try {
    const reply = await page.goto(cfg.app.base_url, { waitUntil: "domcontentloaded", timeout: 30000 });
    const deadline = clock.now() + cfg.browser.settle_timeout_seconds * 1000;
    stop.signal.throwIfAborted();
    if (blocked(cfg, page.url())) return "EXPIRED";
    requireOk(reply);
    let interval = 250;
    do {
      const remaining = Math.floor(deadline - clock.now());
      if (remaining <= 0) break;
      await clock.sleep(Math.min(interval, remaining), stop.signal);
      interval = 50;
    } while (watch.pending);
    stop.signal.throwIfAborted();
    watch.check();
    return blocked(cfg, page.url()) ? "EXPIRED" : "VALID";
  } catch (error) {
    if (watch.expired) return "EXPIRED";
    if (error instanceof HealthError) throw error;
    throw new HealthError("Cannot verify sign-in.");
  } finally {
    watch.detach();
  }
}

export class Health {
  readonly #page: Page;
  readonly #cfg: Config;
  readonly #now: () => number;
  readonly #ready: Promise<CDPSession | undefined>;
  readonly children: Children;
  #login = "";
  #pending = "";
  #tabs?: Page[];
  phase = "idle, no action started";
  unverified = false;
  #stopped: boolean;
  constructor(page: Page, cfg: Config, now: () => number, options: ChildOptions) {
    this.#page = page;
    this.#cfg = cfg;
    this.#now = now;
    this.children = new Children(page, cfg.app, options);
    this.#stopped = page.context().pages().length > 1;
    page.context().on("page", this.#extra);
    page.on("framenavigated", this.#navigate).on("popup", this.children.popup);
    this.#ready = this.#watch().catch(() => undefined);
  }
  get expired() {
    return !!this.#login;
  }
  get stopped() {
    return this.#stopped || this.children.stopped;
  }
  async #watch() {
    const cdp = await this.#page.context().newCDPSession(this.#page);
    cdp.on("Page.windowOpen", this.children.requested);
    try {
      await cdp.send("Page.enable");
      return cdp;
    } catch (error) {
      await cdp.detach();
      throw error;
    }
  }
  #extra = (tab: Page) => {
    if (this.#tabs) this.#tabs.push(tab);
    else this.children.opened(tab);
  };
  async withManagedTab<T>(op: () => Promise<T>): Promise<T> {
    if (this.#tabs) throw new HealthError("Finish the current tab operation first.");
    const tabs: Page[] = [];
    this.#tabs = tabs;
    try {
      return await op();
    } finally {
      this.#tabs = undefined;
      this.#stopped ||= tabs.length > 1;
    }
  }
  #signal(event: string) {
    const at = new Date(this.#now()).toISOString().slice(0, 19).replace("T", " ");
    return `${event} during ${this.phase} at ${at} UTC`;
  }
  #navigate = (frame: Frame) => {
    if (frame === this.#page.mainFrame() && signInUrl(this.#cfg.app, frame.url()))
      this.#login ||= this.#signal("login navigation");
  };
  response(reply: Response) {
    const { app } = this.#cfg;
    if (
      top(this.#page, reply) &&
      (signInUrl(app, reply.url()) || unsafe(this.#page, this.#cfg, reply, false))
    )
      this.#login ||= this.#signal("login redirect");
    if (allowed(app, reply.url()) && reply.status() === 401) {
      if (top(this.#page, reply)) this.#login ||= this.#signal("HTTP 401");
      else this.#pending ||= this.#signal("HTTP 401");
    }
  }
  async #verify() {
    const tab = await this.withManagedTab(() => this.#page.context().newPage());
    try {
      return await verifyPage(tab, this.#cfg);
    } finally {
      await tab.close();
    }
  }
  #require() {
    const page = this.#page;
    if (signInUrl(this.#cfg.app, page.url())) this.#login ||= this.#signal("login page");
    if (this.#login)
      throw new HealthError(
        `Saved sign-in unverified. Check auth status --live. First signal: ${this.#login}. Never replay.`,
      );
    if (this.unverified) throw new HealthError(unknown401);
    if (this.stopped) throw new HealthError(tabStop);
    if (page.isClosed()) throw new HealthError("Window closed. Call browser_reset.");
    if (page.url() !== "about:blank" && !allowed(this.#cfg.app, page.url()))
      throw new HealthError("Outside configured application. Call browser_reset.");
  }
  async check() {
    this.#require();
    await bounded(this.children.settled(), 10000).catch(() => {});
    if (!(await bounded(this.#ready, 2000).catch(() => undefined)))
      throw new HealthError("Cannot verify the active window. Call browser_reset.");
    this.#require();
    if (!this.#pending) return;
    const status = await bounded(this.#verify(), 35000).catch(() => undefined);
    if (status === "EXPIRED") this.#login ||= this.#pending;
    this.unverified = !status;
    this.#pending = "";
    this.#require();
    throw new HealthError(`${local401} Never replay.`, local401);
  }
  async close() {
    this.#page.context().off("page", this.#extra);
    this.#page.off("framenavigated", this.#navigate).off("popup", this.children.popup);
    this.children.close();
    const detached = this.#ready.then((cdp) => cdp?.off("Page.windowOpen", this.children.requested).detach());
    await bounded(detached, 2000).catch(() => {});
  }
}
