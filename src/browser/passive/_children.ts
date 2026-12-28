import type { BrowserContext, Dialog, Frame, Page, Response } from "playwright-core";
import { allowed, type loadConfig, signInUrl } from "../../core/config.ts";
import { normalizeRoute } from "../../core/endpoints.ts";
import { fence, shown } from "../../core/sanitize.ts";
import { bounded } from "../_timeout.ts";
import { segments } from "./_events.ts";

type App = ReturnType<typeof loadConfig>["app"];
export type ChildOptions = {
  count: (kind: string) => void;
  photo: (tab: Page) => Promise<(() => string) | undefined>;
  dialog: (dialog: Dialog) => void;
  mayClose: () => boolean;
};
function inside(app: App, url: string) {
  if (url === "about:blank") return true;
  const address = url.replace(/^blob:/, "");
  return allowed(app, address) && !signInUrl(app, address);
}
function place(url: string, own: boolean) {
  if (!/^https?:/.test(url)) return url.split(":")[0] ?? "";
  return own ? shown(normalizeRoute(url)) : new URL(url).origin + segments(url);
}

export class Children {
  stopped = false;
  readonly #app: App;
  readonly #context: BrowserContext;
  readonly #options: ChildOptions;
  readonly #claimed = new WeakSet<Page>();
  readonly #requests = new Set<() => void>();
  readonly #jobs = new Set<Promise<void>>();
  readonly #statuses = new Map<string, number>();
  #rows: string[] = [];
  #seen = 0;
  constructor(page: Page, app: App, options: ChildOptions) {
    this.#app = app;
    this.#context = page.context();
    this.#options = options;
    this.#context.on("response", this.#response);
  }
  get busy() {
    return this.#jobs.size > 0;
  }
  async settled() {
    while (this.#jobs.size) await Promise.all(this.#jobs);
  }
  #track(job: Promise<void>) {
    this.#jobs.add(job);
    void job.finally(() => this.#jobs.delete(job));
  }
  #response = (reply: Response) => {
    if (!reply.request().isNavigationRequest()) return;
    if (this.#statuses.size > 100) this.#statuses.clear();
    this.#statuses.set(reply.url(), reply.status());
  };
  requested = () => {
    const { promise, resolve } = Promise.withResolvers<void>();
    const finish = () => {
      clearTimeout(timer);
      this.#requests.delete(finish);
      resolve();
    };
    const timer = setTimeout(() => {
      this.#options.count("popup");
      finish();
    }, 3000);
    this.#requests.add(finish);
    this.#track(promise);
  };
  opened(tab: Page) {
    queueMicrotask(() => {
      if (!this.#claimed.has(tab)) this.stopped = true;
    });
  }
  popup = (tab: Page) => {
    this.#claimed.add(tab);
    const [request] = this.#requests;
    request?.();
    if (!this.#options.mayClose() || ++this.#seen > 5) {
      this.#options.count("popup");
      this.stopped = true;
    } else {
      const job = this.#contain(tab).catch(() => {
        this.stopped = true;
      });
      this.#track(job);
    }
  };
  async #contain(tab: Page) {
    let blob = false;
    const watch = (frame: Frame) => {
      if (blob || frame !== tab.mainFrame() || !frame.url().startsWith("blob:")) return;
      blob = true;
      this.#options.count("popup_blob_seen");
    };
    tab.on("framenavigated", watch).on("popup", this.popup);
    tab.on("dialog", this.#options.dialog);
    tab.on("download", () => this.#options.count("download"));
    await tab.waitForLoadState("load", { timeout: 3000 }).catch(() => {});
    watch(tab.mainFrame());
    const shown = inside(this.#app, tab.url())
      ? await this.#options.photo(tab).catch(() => undefined)
      : undefined;
    const url = tab.url(),
      own = inside(this.#app, url);
    const picture = own ? shown?.() : undefined;
    await bounded(tab.close(), 3000).catch(() => {
      this.stopped = true;
    });
    this.#options.count(own ? "tab_closed" : "popup");
    const row = [own ? "tab" : "blocked tab", place(url, own), this.#statuses.get(url), picture];
    this.#rows.push(fence(row.filter(Boolean).join(" ")));
  }
  take() {
    const rows = this.#rows;
    this.#rows = [];
    this.#seen = 0;
    return rows;
  }
  close() {
    this.#context.off("response", this.#response);
    for (const finish of [...this.#requests]) finish();
  }
}
