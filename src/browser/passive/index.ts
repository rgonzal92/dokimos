import { setTimeout as sleep } from "node:timers/promises";
import { type AccessibilityCheck, accessibility } from "./_accessibility.ts";
import { stability } from "./_stability.ts";

export type { AccessibilityCheck, ScanResult } from "./_accessibility.ts";

import { type ApiCheck, type ApiResult, api, LiveRequests, restriction } from "./_background.ts";

export type { ApiCheck, ApiResult } from "./_background.ts";

import type { ConsoleMessage, Frame, Page, Request, Response } from "playwright-core";
import { allowed, type loadConfig, signInUrl } from "../../core/config.ts";
import { Background, Denial, type ExpectedHttp, noise } from "./_background.ts";
import { Health, HealthError } from "./_health.ts";
import { saveRaw } from "./_raw.ts";

export { HealthError, verifyPage } from "./_health.ts";

import { clock } from "../_timeout.ts";
import type { PointerGate } from "../types.ts";
import { Dialogs } from "./_dialogs.ts";
import { Events, endpoint, graphReply, graphRequest, type State } from "./_events.ts";
import { operations } from "./_operations.ts";

type Config = ReturnType<typeof loadConfig>;
type Photo = (tab: Page, run: string) => Promise<() => string>;

export class Monitor {
  #closed = false;
  readonly #page: Page;
  readonly #cfg: Config;
  readonly #health: Health;
  get stopped() {
    return this.#health.stopped;
  }
  get expired() {
    return this.#health.expired;
  }
  get undrained() {
    return this.#dialogs.undrained;
  }
  during<T>(work: () => Promise<T>) {
    return this.#dialogs.during(work);
  }
  async check() {
    this.#dialogs.requireReady();
    if (this.#closed) throw new HealthError("Browser closed. Call browser_reset.");
    await this.#health.check();
    if (this.#dialogs.pending) {
      await this.#dialogs.pending;
      await this.#health.check();
    }
    this.#dialogs.requireReady();
    if (this.blockedByDialog) throw new HealthError(this.dialogError);
  }
  advance(phase: string) {
    this.#health.phase = phase;
  }
  #label() {
    return this.#run
      ? this.#loading
        ? "page load"
        : (this.#health.phase.split(",")[0] ?? "batch")
      : "background";
  }
  #collect(url: string) {
    const app = this.#cfg.app;
    return !this.expired && allowed(app, url) && !signInUrl(app, url);
  }
  #console = (msg: ConsoleMessage) => {
    if (msg.type() !== "error" || (!msg.args().length && msg.text().startsWith("Failed to load resource:")))
      return;
    const kind = this.#run ? "console" : "unassigned_console";
    this.#events.add(kind, this.#run ? "console.error" : "");
    if (!this.#collect(this.#page.url())) return;
    const row = this.#events.console(kind, msg.timestamp(), this.#label(), msg);
    const source = msg.location().url;
    if (this.#run && this.#cfg.browser.keep_raw_console && (!source || this.#collect(source)))
      this.#events.retain(row, msg, (url) => this.#collect(url));
  };
  #error = (error: Error) => {
    const kind = this.#run ? "page" : "unassigned_page";
    this.#events.add(kind, this.#run ? "pageerror" : "");
    if (this.#collect(this.#page.url())) this.#events.page(kind, this.#now(), this.#label(), error);
  };
  #download = () => this.#events.add(this.#run ? "download" : "unassigned_download");
  #network(request: Request, state: State, reason: string, detail = "") {
    if (this.#collect(request.url())) this.#events.network(request, state, this.#now(), reason, detail);
  }
  withManagedTab<T>(op: () => Promise<T>) {
    return this.#health.withManagedTab(op);
  }
  readonly #now: () => number;
  readonly #clock: typeof clock;
  #events: Events;
  readonly #workspace: string;
  #batch = "";
  #loading = false;
  #sentRequest = false;
  #navigations?: WeakSet<Request>;
  #run = "";
  #last = 0;
  readonly #idle = new Set<Request>();
  readonly #polls: Background;
  readonly #overdue = new WeakSet<Request>();
  #required = false;
  #dispatched = false;
  #denial?: Denial;
  readonly #expectedResponses = new WeakSet<Response>();
  isExpectedHttp(response: Response) {
    return this.#expectedResponses.has(response);
  }
  readonly #live = new LiveRequests();
  readonly #active = new Map<Request, State>();
  readonly #reading = new Map<Request, State>();
  readonly #frames = new Set<Frame>();
  readonly #documents = new Set<Request>();
  #owned = new WeakSet<Request>();
  #spare({ traffic }: State) {
    return traffic.quiet || (!this.#required && this.#polls.repeats(traffic));
  }
  #pending() {
    const active = [...this.#active].filter(([, state]) => state.assigned && state.fetch);
    return new Map([...active, ...this.#reading]);
  }
  get #busy() {
    for (const [request, state] of this.#pending())
      if (!this.#overdue.has(request) && !this.#spare(state)) return true;
    for (const request of this.#documents) if (!this.#overdue.has(request)) return true;
    return this.#health.children.busy || this.#frames.size > 0;
  }
  gesture(state: "waiting" | "start" | "end" | "withdrawn") {
    if ((state === "start" || state === "waiting") && (this.pendingDialogs || this.dialogError))
      throw new Error("Dialog answer pending or failed.");
    if (state !== "end") this.#dialogs.arm(state === "start");
    if (state === "start") this.#dispatched = true;
    this.#polls.gesture(state === "start" || state === "waiting");
  }
  checkpoint() {
    const pending = this.#idle.size;
    this.#idle.clear();
    const { counts } = this.take();
    if (pending) counts.incomplete_requests = pending;
    return Object.fromEntries(Object.entries(counts).filter(([, n]) => n > 0));
  }
  readonly #dialogs: Dialogs;
  expectDialog(rule?: string | null) {
    this.#dialogs.expect(rule);
  }
  get pendingDialogs() {
    return this.#dialogs.settling;
  }
  get blockedByDialog() {
    return this.#dialogs.issue === "idle";
  }
  get dialogError() {
    if (this.undrained) return this.undrained;
    if (this.blockedByDialog)
      return "A dialog answer between calls was unconfirmed. Inspect the current state before browser_reset. Never replay.";
    if (!this.#dialogs.issue) return "";
    return this.#dialogs.issue === "unconfirmed"
      ? "The browser did not confirm the dialog answer. Inspect the current state. Never replay."
      : "The dialog did not contain the expected text, so it was dismissed. Never replay.";
  }
  async dialogMatched() {
    if (await this.#dialogs.appeared()) await this.settle();
    return this.#dialogs.finish();
  }
  constructor(page: Page, cfg: Config, workspace: string, now = Date.now, photo?: Photo, time = clock) {
    this.#page = page;
    this.#cfg = cfg;
    this.#now = now;
    this.#clock = time;
    this.#workspace = workspace;
    this.#events = new Events(now());
    this.#dialogs = new Dialogs(
      page,
      cfg.browser.wait_timeout_seconds * 1000,
      (kind, text) => this.#events.add(kind, text),
      () => !this.#run,
      time,
    );
    this.#polls = new Background(cfg.app, now);
    page.on("console", this.#console).on("pageerror", this.#error).on("download", this.#download);
    this.#health = new Health(page, cfg, now, {
      count: (kind) => this.#events.add(this.#run ? kind : `unassigned_${kind}`),
      photo: async (tab) => (this.#run ? photo?.(tab, this.#run) : undefined),
      dialog: this.#dialogs.stray,
      mayClose: () => !!this.#run || cfg.browser.headless,
    });
    page
      .on("request", this.#start)
      .on("response", this.#response)
      .on("requestfinished", this.#end)
      .on("requestfailed", this.#end)
      .on("dialog", this.#dialogs.handle);
  }
  async close() {
    if (this.#closed) return;
    this.#closed = true;
    this.#live.close();
    this.#page.off("console", this.#console).off("pageerror", this.#error).off("download", this.#download);
    await this.#health.close();
    this.#page
      .off("request", this.#start)
      .off("response", this.#response)
      .off("requestfinished", this.#end)
      .off("requestfailed", this.#end)
      .off("dialog", this.#dialogs.handle);
    this.#dialogs.take();
  }
  get sentRequest() {
    return this.#sentRequest;
  }
  begin(runId: string, batch = runId, required = false, expectedHttp?: ExpectedHttp) {
    this.#required = required;
    this.#dispatched = false;
    this.#denial = expectedHttp ? new Denial(expectedHttp, this.#cfg.app, this.#live) : undefined;
    this.#run = runId;
    this.#batch = batch;
    this.#sentRequest = false;
    this.#health.phase = "batch before actions";
  }
  take(allowRaw = true) {
    if (this.#denial?.ambiguous && this.#events.counts.http_expected) {
      this.#events.add("http_expected", "", -1);
      this.#events.add("http", "Ambiguous expected response");
    }
    this.#dispatched = false;
    this.#denial = undefined;
    if (this.#frames.size || this.#documents.size) this.#events.add("frame_load_incomplete");
    this.#frames.clear();
    this.#documents.clear();
    this.#owned = new WeakSet();
    for (const [request, state] of this.#pending()) this.#unfinished(request, state);
    for (const state of this.#active.values()) state.assigned = false;
    this.#reading.clear();
    this.#endStartup();
    const { counts, errors, details, dropped } = this.#events;
    const raw =
      allowRaw &&
      this.#cfg.browser.keep_raw_console &&
      !this.undrained &&
      !this.stopped &&
      !this.expired &&
      this.#collect(this.#page.url()) &&
      saveRaw(this.#workspace, this.#run, this.#batch, this.#events.raw());
    const dialogs = this.#dialogs.take();
    this.#events = new Events(this.#now());
    this.#run = "";
    this.#required = false;
    this.#sentRequest = false;
    this.#health.phase = Health.idle;
    const tabs = this.#health.children.take();
    return { counts, errors, details, dropped, raw, dialogs, tabs };
  }
  #unfinished(request: Request, state: State) {
    const reading = this.#reading.has(request);
    if (this.#spare(state) && !state.noted) {
      this.#events.background("incomplete", !!state.graph && !state.traffic.quiet);
      this.#network(request, state, "background at cutoff");
      return;
    }
    this.#network(request, state, `${reading ? "reading" : "pending"} at cutoff`);
    if (reading) this.#events.add("incomplete_reading");
    else if (!state.graph) this.#events.add("incomplete_requests");
    else if (!state.status) this.#events.add("incomplete_pending");
  }
  #start = (request: Request) => {
    const fetch = ["fetch", "xhr"].includes(request.resourceType());
    if (fetch) this.#live.add(request);
    const before = request.redirectedFrom();
    const document = request.resourceType() === "document";
    const appDocument = document && allowed(this.#cfg.app, request.url());
    if (document && this.#run && (!before || this.#navigations?.has(before))) {
      this.#navigations ??= new WeakSet();
      this.#navigations.add(request);
      this.#loading ||= appDocument;
    }
    this.#denial?.start(request, this.#dispatched);
    if (!this.#dispatched && noise(this.#cfg.app, request.url())) return;
    const query = fetch ? this.#query(request) : undefined;
    const assigned = !!this.#run && (!before || this.#owned.has(before));
    const traffic = this.#polls.start(request, query, this.#waiting());
    if (assigned) this.#assign(request, appDocument);
    else if (fetch && !traffic.quiet) this.#idle.add(request);
    const state = {
      fetch,
      load: fetch || ["document", "script", "stylesheet"].includes(request.resourceType()),
      graph: query && graphRequest(query, assigned && !traffic.quiet && this.#loading),
      assigned,
      status: 0,
      started: this.#now(),
      phase: this.#label(),
      traffic,
    };
    this.#active.set(request, state);
    if (fetch && !this.#spare(state)) this.#last = this.#now();
    if (query && !traffic.quiet) this.#events.add(assigned ? "graphql_incomplete" : "unassigned_graphql");
  };
  #waiting() {
    for (const [request, { load, traffic }] of this.#active)
      if (load && !traffic.alone && !traffic.quiet && !this.#overdue.has(request)) return true;
    return false;
  }
  #query(request: Request) {
    const { app } = this.#cfg;
    if (request.method() === "OPTIONS" || !allowed(app, request.url())) return;
    const path = new URL(request.url()).pathname;
    if (/graphql/i.test(path) || app.graphql_paths.includes(path)) return operations(request);
  }
  #endStartup() {
    this.#loading = false;
    this.#navigations = undefined;
  }
  #assign(req: Request, appDocument: boolean) {
    this.#sentRequest = true;
    this.#owned.add(req);
    if (!appDocument) return;
    try {
      if (req.frame() === this.#page.mainFrame()) return;
    } catch {}
    this.#documents.add(req);
  }
  #end = (request: Request) => {
    this.#live.delete(request);
    this.#settled(request);
  };
  #settled(request: Request) {
    const state = this.#active.get(request);
    this.#active.delete(request);
    this.#idle.delete(request);
    if (!state) return;
    if (state.load) this.#polls.end(state.traffic);
    if (this.#documents.delete(request) && !request.failure() && !request.redirectedTo()) {
      try {
        this.#frames.add(request.frame());
      } catch {
        this.#events.add("frame_load_incomplete");
      }
    }
    if (state.fetch && !this.#spare(state)) this.#last = this.#now();
    if (request.failure()) this.#failed(request, state);
  }
  #failed(request: Request, state: State) {
    this.#network(request, state, "transport failure");
    const cancelled = request.failure()?.errorText === "net::ERR_ABORTED";
    if (state.traffic.quiet) {
      if (state.status < 400) this.#events.background("failed");
    } else if (state.graph) {
      if (!state.assigned || state.status) return;
      if (cancelled && this.#spare(state)) this.#events.background("incomplete", true);
      else this.#events.add("incomplete_failed");
    } else if (state.fetch && !cancelled) {
      this.#events.add(
        state.assigned ? "http_failed" : "unassigned_http",
        `HTTP transport failure ${endpoint(request)}`,
      );
    }
  }
  #response = (response: Response) => {
    const request = response.request(),
      state = this.#active.get(request);
    const status = response.status();
    const expected = !!state?.assigned && !state.traffic.quiet && !!this.#denial?.expected(response);
    this.#health.response(response, expected, () => this.#events.add("sign_in_path"));

    if (!state) {
      if (status >= 400 && noise(this.#cfg.app, response.url())) this.#events.background("failed");
      return;
    }
    state.status = status;
    const owned = state.assigned;
    if (state.traffic.quiet) return this.#events.poll(state, request, this.#dispatched);
    if (state.status >= 500 || (state.status >= 400 && allowed(this.#cfg.app, response.url()))) {
      if (expected) {
        this.#expectedResponses.add(response);
        this.#events.add("http_expected", `HTTP ${state.status} ${endpoint(request)} (expected)`);
      } else {
        this.#events.add(owned ? "http" : "unassigned_http", `HTTP ${state.status} ${endpoint(request)}`);
        if (!state.graph) this.#network(request, state, "HTTP failure");
      }
    }
    const mime = response.headers()["content-type"]?.split(";")[0]?.trim() ?? "";
    if (mime === "text/event-stream") this.#settled(request);
    if (state.graph && owned) void this.#read(response, mime, this.#events, state);
  };
  async #read(response: Response, mime: string, events: Events, state: State) {
    if (!/[+/]json$/i.test(mime)) {
      state.noted = true;
      events.add("incomplete_unsupported_content");
      this.#network(response.request(), state, "unsupported_content");
      return;
    }
    this.#reading.set(response.request(), state);
    try {
      const outcome = await this.#responseData(response, events, state);
      if (this.#events !== events || outcome === undefined) return;
      const { valid, errors, detail } = outcome;
      if (errors)
        events.add(
          "graphql_errors",
          `GraphQL HTTP ${response.status()} ${endpoint(response.request())} (${errors} errors)`,
          errors,
        );
      if (!valid) {
        events.add("incomplete_unexpected_shape");
        this.#network(response.request(), state, "unexpected_shape", detail);
        return;
      }
      if (errors || state.status >= 400)
        this.#network(response.request(), state, errors ? "errors" : "response", detail);
      events.add("graphql_incomplete", "", -1);
      events.add("graphql_checked");
      if (state.graph?.startup) events.add("graphql_during_load");
    } catch {
      if (this.#events === events) {
        events.add("incomplete_unreadable_json");
        this.#network(response.request(), state, "unreadable_json");
      }
    } finally {
      this.#reading.delete(response.request());
    }
  }
  async #responseData(response: Response, events: Events, state: State) {
    const body = Number(response.headers()["content-length"]) > 4194304 ? null : await response.body();
    if (this.#events !== events) return;
    if (!body || body.length > 4194304) {
      state.noted = true;
      events.add("incomplete_oversized");
      this.#network(response.request(), state, "oversized");
      return;
    }
    return graphReply(JSON.parse(body.toString()), state.graph);
  }
  stability(action: (armed: boolean) => Promise<void>, verify?: () => Promise<void>) {
    return stability(this.#page, action, () => this.check(), this.#clock, verify);
  }
  async scan(check: AccessibilityCheck, action?: () => Promise<void>) {
    await this.settle();
    await this.check();
    const report = await accessibility(this.#page, check, async () => {
      await action?.();
      await this.check();
    });
    await this.check();
    return report;
  }
  async observeApi(
    check: ApiCheck,
    route: string | (() => Promise<string>),
    click: (() => Promise<void>) | { guarded: (dispatch: PointerGate) => Promise<void> },
  ): Promise<ApiResult> {
    const gap = restriction(check);
    if (gap) {
      if (typeof route === "function") await route();
      return { gap };
    }
    const result = await api(this.#page, this.#cfg, this.#live, check, route, {
      time: this.#clock,
      verify: () => this.check(),
      click: async (dispatch) => {
        if (typeof click !== "function") await click.guarded(dispatch);
        else if (dispatch("click")) await click();
        await this.settle();
        await this.check();
      },
    });
    await this.check();
    return result;
  }
  async settle(wait: (ms: number) => Promise<void> = sleep) {
    const start = this.#now(),
      deadline = start + this.#cfg.browser.settle_timeout_seconds * 1000;
    while (!this.#closed && this.#now() < deadline) {
      const frame = this.#frames.values().next().value;
      if (frame) {
        try {
          await frame.waitForLoadState("load", { timeout: Math.max(1, deadline - this.#now()) });
        } catch {
          if (!frame.isDetached()) this.#events.add("frame_load_incomplete");
        }
        this.#frames.delete(frame);
        this.#last = this.#now();
        continue;
      }
      const now = this.#now();
      const quiet = 50 - (now - Math.max(start, this.#last));
      const busy = this.#busy;
      if (!busy && quiet <= 0) {
        this.#endStartup();
        await this.#events.settleRaw(deadline - now);
        return;
      }
      await wait(Math.min(20, busy ? 20 : quiet, deadline - now));
    }
    this.#endStartup();
    for (const request of [...this.#pending().keys(), ...this.#documents]) this.#overdue.add(request);
  }
}
