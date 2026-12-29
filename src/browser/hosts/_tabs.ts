import { randomBytes, randomInt } from "node:crypto";
import { join } from "node:path";
import type { BrowserContext, Dialog, Page } from "playwright-core";
import { connectMap } from "../../store/db.ts";
import { execute } from "../recorded.ts";
import type { LivePage } from "../session.ts";
import type { Command, Outcome } from "../types.ts";
import { deadline, flush, initial, launch, type Notice } from "./_chrome.ts";
import type { Login } from "./_login.ts";
import { type Config, HostError, hold, type Profile, STOP, UNRESOLVED } from "./_profile.ts";

export const ok = (text: string): Outcome => ({ text, error: "", result: null });
export const fail = (error: string): Outcome => ({ text: "", error, result: null });

export class Activity {
  #counts = new Map<string, number>();
  add(counts: Record<string, number>) {
    for (const [key, value] of Object.entries(counts))
      if (value) this.#counts.set(key, (this.#counts.get(key) ?? 0) + value);
  }
  report(result: Outcome) {
    const prior = this.take();
    if (prior && result.result) result.result.prior_activity = prior;
    else if (prior) result.text += `\n${prior}`;
  }
  take(reset = false) {
    if (!this.#counts.size) return "";
    const text = Array.from(this.#counts.keys())
      .sort()
      .map((k) => `${k}=${this.#counts.get(k)}`)
      .join(" ");
    this.#counts.clear();
    return reset
      ? `\nreset_id=${randomBytes(8).toString("hex")}\n${text}`
      : `Prior activity (not part of this case): ${text}`;
  }
}

export class TabGuard {
  #unsafe = false;
  #cleanup: (() => void)[] = [];
  #created: Page[] = [];
  #stop = () => {
    this.#unsafe = true;
  };
  constructor(context: BrowserContext, swapping = false) {
    const dialog = (d: Dialog) => {
      this.#stop();
      void d.dismiss().catch(() => {});
    };
    const watch = (tab: Page) => {
      this.#created.push(tab);
      this.#watch(tab, swapping, false);
    };
    context.on("page", watch);
    context.on("dialog", dialog);
    this.#cleanup.push(
      () => context.off("page", watch),
      () => context.off("dialog", dialog),
    );
    for (const tab of context.pages()) this.#watch(tab, true, !swapping);
  }
  #watch(tab: Page, nav: boolean, close: boolean) {
    if (nav) tab.on("framenavigated", this.#stop);
    if (close) tab.on("close", this.#stop);
    tab.on("crash", this.#stop);
    tab.on("download", this.#stop);
    this.#cleanup.push(() => {
      tab.off("framenavigated", this.#stop);
      tab.off("close", this.#stop);
      tab.off("crash", this.#stop);
      tab.off("download", this.#stop);
    });
  }
  check(tab: Page, expected: Page[], reason: string) {
    const pages = tab.context().pages();
    if (
      this.#unsafe ||
      this.#created.length !== 1 ||
      this.#created[0] !== tab ||
      pages.length !== expected.length ||
      pages.some((p, i) => p !== expected[i])
    )
      throw new HostError(reason);
  }
  close() {
    for (const cleanup of this.#cleanup) cleanup();
  }
}

const resetFailure = "Tab reset failed. Inspect open tabs and close the browser or request shared release.";
export class Tabs {
  readonly context: BrowserContext;
  readonly profile: Profile | undefined;
  readonly #workspace: string;
  readonly #map: ReturnType<typeof connectMap>;
  readonly #activity: Activity;
  readonly #active?: () => boolean;
  #generation = randomInt(2 ** 40);
  #acted = false;
  #crashed = false;
  #page!: Page;
  #live!: LivePage;
  #retired = false;
  #failed = "";
  #cfg: Config;
  private constructor(
    context: BrowserContext,
    workspace: string,
    cfg: Config,
    activity: Activity,
    profile?: Profile,
    active?: () => boolean,
  ) {
    this.context = context;
    this.profile = profile;
    this.#active = active;
    this.#workspace = workspace;
    this.#cfg = cfg;
    this.#activity = activity;
    this.#map = connectMap(join(workspace, ".dokimos/map.db"));
  }
  static async open(
    workspace: string,
    cfg: Config,
    activity: Activity,
    temporary: boolean,
    shared?: {
      login?: Notice;
      budget?: Login;
      launching: () => void;
      verifyExit: (profile: Profile, cfg: Config) => Promise<void>;
      pin: (context: BrowserContext, path: string) => Promise<void>;
      active: () => boolean;
    },
    active = shared?.active,
  ) {
    const profile = temporary ? undefined : hold(cfg, workspace, !!shared?.login);
    let context: BrowserContext | undefined;
    let tabs: Tabs | undefined;
    try {
      shared?.budget?.remaining();
      shared?.launching();
      context = await launch(cfg, workspace, profile, cfg.browser.headless, !!shared, shared?.budget);
      if (shared && profile) await shared.pin(context, profile.path);
      tabs = new Tabs(context, workspace, cfg, activity, profile, active);
      const page = await initial(context, shared?.login, shared?.budget);
      await tabs.#install(page);
      return tabs;
    } catch (error) {
      if (tabs) tabs.#map.close();
      try {
        await context?.close();
        if (context && profile) await shared?.verifyExit(profile, cfg);
      } finally {
        profile?.close();
      }
      throw error;
    }
  }
  async #install(page: Page) {
    const { LivePage } = await import("../session.ts");
    this.#live = new LivePage(page, this.#cfg, this.#map, () => ++this.#generation, this.#workspace, {
      temporary: !this.profile,
      active: this.#active,
    });
    this.#live.boot();
    this.#page = page;
    this.#retired = false;
    this.#crashed = this.#acted = false;
    page.once("crash", () => {
      this.#crashed = true;
    });
    page.once("framenavigated", () => {
      this.#acted = true;
    });
  }
  get page() {
    return this.#page;
  }
  get live() {
    return this.#live;
  }
  get blocked() {
    return this.#failed || this.live.undrained;
  }
  async availability() {
    return this.blocked || this.live.availability();
  }
  get gone() {
    return this.#crashed || this.page.isClosed();
  }
  get first() {
    return `snapshot=${this.live.newest}`;
  }
  get blank() {
    return (
      !this.blocked &&
      !this.#acted &&
      !this.gone &&
      this.page.url() === "about:blank" &&
      this.context.pages().length === 1 &&
      !this.live.stopped
    );
  }
  canSwap(cfg: Config) {
    return (
      !this.blocked &&
      this.profile?.matches(cfg) &&
      !this.gone &&
      !this.live.expired &&
      !this.live.stopped &&
      !this.live.unverified &&
      this.context.pages().length === 1
    );
  }
  async execute(cmd: Exclude<Command, { reload_auth: boolean }>) {
    if (this.blocked) return fail(this.blocked);
    if ("steps" in cmd) {
      this.#acted = true;
      return execute(this.live, cmd, this.#workspace);
    }
    return this.live.execute(cmd);
  }
  boundary() {
    if (!this.#retired) this.#activity.add(this.live.drain("client or operation changed"));
  }
  async #retire() {
    if (this.#retired) return;
    this.#retired = true;
    this.#activity.add(this.live.drain());
    await this.live.close();
  }
  async swap(cfg: Config) {
    if (this.blocked) throw new HostError(this.blocked);
    try {
      await deadline(this.#replace(cfg), 5000, resetFailure);
    } catch (error) {
      this.#failed = resetFailure;
      throw error;
    }
  }
  async #replace(cfg: Config) {
    const old = this.context.pages();
    const guard = new TabGuard(this.context, true);
    this.boundary();
    try {
      await this.live.withManagedTab(async () => {
        const tab = await this.context.newPage();
        const check = () => {
          if (this.blocked) throw new HostError(this.blocked);
          guard.check(tab, [...old.filter((p) => !p.isClosed()), tab], STOP);
        };
        check();
        await this.#retire();
        check();
        for (const current of old) {
          await current.close();
          check();
        }
        if (
          tab.url() !== "about:blank" ||
          !(await tab.evaluate(() => !window.opener && history.length === 1))
        )
          throw new HostError(STOP);
        check();
        this.#cfg = cfg;
        await this.#install(tab);
        check();
      });
    } finally {
      guard.close();
    }
  }
  async close(verifyExit?: (profile: Profile, cfg: Config) => Promise<void>) {
    try {
      try {
        await this.#retire();
      } finally {
        if (this.profile && !this.blocked) await flush(this.context);
        await deadline(this.context.close(), 5000, UNRESOLVED);
        if (this.profile) await verifyExit?.(this.profile, this.#cfg);
      }
    } finally {
      this.#map.close();
      this.profile?.close();
    }
  }
}
