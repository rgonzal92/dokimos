import { hash } from "node:crypto";
import type { ConsoleMessage, Frame, Page, Request } from "playwright-core";
import { allowed, type loadConfig, signInUrl } from "../../core/config.ts";
import { readAllowlist } from "../../core/files.ts";
import type { Detail, Events } from "./_events.ts";
import { bounded } from "./_health.ts";

type App = ReturnType<typeof loadConfig>["app"];
function digest(...args: unknown[]) {
  return hash("sha256", JSON.stringify(args));
}
function granted(key: string) {
  try {
    return readAllowlist("console.allow").has(key);
  } catch {
    return false;
  }
}
async function exact(msg: ConsoleMessage, app: App) {
  const [first, ...rest] = msg.args();
  if (!first || rest.length >= 100) return;
  const source = await first.evaluate((initial, others) => {
    let shape = "";
    for (const v of [initial, ...others]) {
      if (v === null) shape += "null;";
      else if (typeof v === "string") shape += `s${v.length};`;
      else if (typeof v === "number") shape += v === 0 && 1 / v < 0 ? "-0;" : "n;";
      else if (typeof v === "boolean") shape += "b;";
      else return;
    }
    return [location.origin, shape, location.href];
  }, rest);
  const address = source?.[2];
  if (address && allowed(app, address) && !signInUrl(app, address)) return source?.slice(0, 2);
}

export class Notices {
  readonly #page: Page;
  readonly #app: App;
  #load = "";
  readonly #pending = new Set<Promise<void>>();
  #seen = 0;
  constructor(page: Page, app: App) {
    this.#page = page;
    this.#app = app;
    page.on("request", this.#start).on("framenavigated", this.#navigation);
  }
  step(op: string) {
    if (this.#load === "over") return;
    if (op === "goto") this.#load = "asked";
    else if (!this.#load || !["wait", "check"].includes(op)) this.#load = "over";
  }
  #start = (request: Request) => {
    if (!request.isNavigationRequest() || !["asked", "loaded"].includes(this.#load)) return;
    try {
      if (request.frame() === this.#page.mainFrame()) this.#load = this.#load === "asked" ? "sent" : "over";
    } catch {
      this.#load = "over";
    }
  };
  #navigation = (frame: Frame) => {
    if (frame === this.#page.mainFrame() && ["sent", "loaded"].includes(this.#load))
      this.#load = this.#load === "sent" ? "loaded" : "over";
  };
  check(msg: ConsoleMessage, events: Events, row: Detail, raw: boolean) {
    const source = msg.location().url,
      text = msg.text();
    const startup = this.#load === "loaded";
    if ((!startup && !raw) || this.#seen >= 100 || !text || text.length > 65536 || !text.isWellFormed())
      return;
    const eligible = !(
      !source ||
      source.length > 65536 ||
      /[^\x20-\x7e]/.test(source) ||
      !allowed(this.#app, source) ||
      signInUrl(this.#app, source)
    );
    if (!eligible && (!raw || source)) return;
    const origin = new URL(this.#page.url()).origin;
    this.#seen++;
    const pending = exact(msg, this.#app)
      .then((shape) => {
        if (!shape || !this.#pending.has(pending)) return;
        if (raw) events.retain(row, msg);
        if (!eligible || !startup) return;
        const script = new URL(source);
        const key = digest("startup notice", origin, script.origin + script.pathname, text);
        row.grant = digest(key, shape);
        if (this.#app.known_startup_errors.includes(text) || granted(row.grant)) events.approve(row);
      })
      .catch(() => {})
      .finally(() => this.#pending.delete(pending));
    this.#pending.add(pending);
  }
  async finish(ms: number) {
    if (this.#pending.size)
      await bounded(Promise.all(this.#pending), Math.max(1, Math.min(2000, ms))).catch(() => {});
  }
  drain() {
    this.#pending.clear();
    this.#load = "";
    this.#seen = 0;
  }
  close() {
    this.#page.off("request", this.#start).off("framenavigated", this.#navigation);
    this.drain();
  }
}
