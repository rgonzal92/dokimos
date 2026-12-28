import type { CDPSession, Frame, Page, Response } from "playwright-core";
import { allowed, type loadConfig, signInUrl } from "../../core/config.ts";
import { bounded } from "../_timeout.ts";
import { noise } from "./_background.ts";

type Config = ReturnType<typeof loadConfig>;
const local401 = "HTTP 401 interrupted the action. Sign-in verified. Never replay.";
const unknown401 =
  "Sign-in verification inconclusive. Check sign-in and reset before continuing. Never replay.";
const tabStop =
  "Popup request or extra page detected. Browser actions stopped. Document unverified. An approved reset closes all managed tabs. Never replay.";
export class HealthError extends Error {}

export { bounded };

function top(page: Page, response: Response) {
  try {
    return response.request().isNavigationRequest() && response.frame() === page.mainFrame();
  } catch {
    return false;
  }
}
function unsafe(page: Page, cfg: Config, reply: Response, baseOnly: boolean) {
  if (!top(page, reply)) return false;
  let request = reply.request().redirectedFrom();
  while (request) {
    if (!allowed(cfg.app, request.url(), baseOnly) || signInUrl(cfg.app, request.url())) return true;
    request = request.redirectedFrom();
  }
  return false;
}

function verified(reply: Response | null, pending: number) {
  if (!reply?.ok()) {
    const code = reply ? `HTTP ${reply.status()}` : "no response";
    throw new HealthError(`Application returned ${code}. Cannot verify sign-in.`);
  }
  if (pending) throw new HealthError("Verification did not finish.");
  return "VALID" as const;
}

export async function verifyPage(page: Page, cfg: Config): Promise<"VALID" | "EXPIRED"> {
  let expired = false;
  const pending = new Set<object>();
  const onResponse = (reply: Response) => {
    expired ||= (allowed(cfg.app, reply.url()) && reply.status() === 401) || unsafe(page, cfg, reply, true);
  };
  const onFrame = (frame: Frame) => {
    expired ||= frame === page.mainFrame() && signInUrl(cfg.app, frame.url());
  };
  const started = (req: import("playwright-core").Request) => {
    if (["fetch", "xhr"].includes(req.resourceType()) && !noise(cfg.app, req.url())) pending.add(req);
  };
  const done = (req: object) => {
    pending.delete(req);
  };
  page
    .on("response", onResponse)
    .on("framenavigated", onFrame)
    .on("request", started)
    .on("requestfinished", done)
    .on("requestfailed", done);
  try {
    const reply = await page.goto(cfg.app.base_url, { waitUntil: "domcontentloaded", timeout: 30000 });
    const deadline = performance.now() + cfg.browser.settle_timeout_seconds * 1000;
    do {
      await new Promise((resolve) => setTimeout(resolve, 50));
    } while (pending.size && performance.now() < deadline);
    if (expired || !allowed(cfg.app, page.url(), true) || signInUrl(cfg.app, page.url())) return "EXPIRED";
    return verified(reply, pending.size);
  } catch (error) {
    if (expired) return "EXPIRED";
    if (error instanceof HealthError) throw error;
    throw new HealthError("Cannot verify sign-in.");
  } finally {
    page
      .off("response", onResponse)
      .off("framenavigated", onFrame)
      .off("request", started)
      .off("requestfinished", done)
      .off("requestfailed", done);
  }
}

export class Health {
  readonly #page: Page;
  readonly #cfg: Config;
  readonly #now: () => number;
  readonly #ready: Promise<CDPSession | undefined>;
  readonly #count: (key: string) => void;
  #login = "";
  #pending = "";
  #tabs?: Page[];
  #children = new Map<Page, () => void>();
  phase = "idle, no action started";
  unverified = false;
  stopped = false;
  popupPending = false;
  constructor(page: Page, cfg: Config, now: () => number, count: (key: string) => void) {
    this.#page = page;
    this.#cfg = cfg;
    this.#now = now;
    this.#count = count;
    this.stopped = page.context().pages().length > 1;
    page.context().on("page", this.#extra);
    page.on("framenavigated", this.#navigate).on("popup", this.#popup);
    this.#ready = this.#watch().catch(() => undefined);
  }
  get expired() {
    return !!this.#login;
  }
  async #watch() {
    const cdp = await this.#page.context().newCDPSession(this.#page);
    cdp.on("Page.windowOpen", this.#opened);
    try {
      await cdp.send("Page.enable");
      return cdp;
    } catch (error) {
      await cdp.detach();
      throw error;
    }
  }
  #opened = () => {
    this.stopped = this.popupPending = true;
  };
  #extra = (tab: Page) => {
    if (this.#tabs) this.#tabs.push(tab);
    else this.stopped = true;
  };
  #popup = (child: Page) => {
    this.stopped = true;
    this.popupPending = false;
    this.#count("popup");
    const cleanup = () => {
      child.off("framenavigated", watch).off("close", cleanup);
      this.#children.delete(child);
    };
    const watch = (frame: Frame) => {
      if (frame !== child.mainFrame() || !frame.url().startsWith("blob:")) return;
      cleanup();
      this.#count("popup_blob_seen");
    };
    this.#children.set(child, cleanup);
    child.on("framenavigated", watch).once("close", cleanup);
    watch(child.mainFrame());
  };
  async withManagedTab<T>(op: () => Promise<T>): Promise<T> {
    if (this.#tabs) throw new HealthError("Finish the current tab operation first.");
    const tabs: Page[] = [];
    this.#tabs = tabs;
    try {
      return await op();
    } finally {
      this.#tabs = undefined;
      this.stopped ||= tabs.length > 1;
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
    if (!(await bounded(this.#ready, 2000).catch(() => undefined)))
      throw new HealthError("Cannot verify the active window. Call browser_reset.");
    this.#require();
    if (!this.#pending) return;
    const status = await bounded(this.#verify(), 35000).catch(() => undefined);
    if (status === "EXPIRED") this.#login ||= this.#pending;
    this.unverified = !status;
    this.#pending = "";
    this.#require();
    throw new HealthError(local401);
  }
  async close() {
    this.#page.context().off("page", this.#extra);
    this.#page.off("framenavigated", this.#navigate).off("popup", this.#popup);
    for (const cleanup of this.#children.values()) cleanup();
    const detached = this.#ready.then((cdp) => cdp?.off("Page.windowOpen", this.#opened).detach());
    await bounded(detached, 2000).catch(() => {});
  }
}
