import type { Page } from "playwright-core";
import * as v from "valibot";
import { allowed, workspaceConfig } from "../core/config.ts";
import type { JourneyStep } from "../core/journey.ts";
import { snapshot } from "../core/models.ts";
import { interaction } from "../core/operations.ts";
import { admissionRefusal } from "../core/report/index.ts";
import { commitBurst, locate, mappedRoute } from "../store/navigation.ts";
import { capture, location, pageAddress, routeHash, stopPicture, tabPicture } from "./_capture.ts";
import { checkNavigation, differing, type StartCheck } from "./_start.ts";
import { clock } from "./_timeout.ts";
import { ApprovalError } from "./approval.ts";
import { type Binding, DispatchGuard, exploration } from "./binding.ts";
import { HealthError, Monitor } from "./passive/index.ts";
import type { Act, MapDb, Outcome, Snapshot, Step, StepResult } from "./types.ts";
import { StaleError, type StepObservation, UiError, View } from "./ui/index.ts";
import { initial, refusal, validateAct } from "./validation.ts";

type Config = ReturnType<typeof workspaceConfig>;
class ClientDisconnected extends HealthError {}
function known(error: unknown): error is Error {
  return error instanceof ApprovalError || error instanceof UiError || error instanceof HealthError;
}
function summary(error: unknown) {
  if (known(error)) return error.message;
  return admissionRefusal(error) ?? "Browser interrupted. Inspect the current state. Never replay an action.";
}
const runOf = (cmd: Act) => cmd.run_id.replace(/^b\.[a-f0-9]{12}\./, "");
function summarize(cmd: Act, result: StepResult) {
  if (
    process.env.DOKIMOS_COMPACT !== "1" ||
    cmd.snapshot !== undefined ||
    cmd.find ||
    cmd.scope ||
    cmd.screenshot
  )
    return false;
  if (result.error) return false;
  return cmd.steps.every((step) => interaction(step.op) && !step.dialog);
}
function journal(cmd: Act, binding?: Binding): JourneyStep[] | undefined {
  return binding?.recorded && !cmd.steps.some((step) => step.dialog) ? [] : undefined;
}
function halt(result: StepResult, step: Step, sent: boolean, error: unknown) {
  result.error = summary(error);
  if (["wait", "check"].includes(step.op)) result.halted = "read";
  else if (!sent) {
    result.halted = "unsent";
    result.error = `${known(error) ? error.message : "Control unavailable."} Step ${result.steps_completed + 1} was not sent.`;
  }
}
function learned(result: StepResult, obs: StepObservation) {
  if (obs.healed) result.healed_locators.push(obs.healed);
  if (obs.cache) result.cache.push(obs.cache);
}
function record(result: StepResult, obs: StepObservation) {
  if (obs.check_failed) result.check_failed = true;
  if (obs.error || obs.check_failed) result.error = obs.error || "UI check failed.";
  else result.steps_completed++;
}

export class LivePage {
  readonly #page: Page;
  readonly #cfg: Config;
  readonly #map: MapDb;
  readonly #workspace: string;
  readonly #monitor: Monitor;
  readonly #clock: typeof clock;
  readonly #view: View;
  readonly #temporary: boolean;
  readonly #guard: DispatchGuard;
  readonly #active: () => boolean;
  #expiry = "";
  #pictured = false;
  #matched = "";
  constructor(
    page: Page,
    cfg: Config,
    map: MapDb,
    nextId: () => number,
    workspace: string,
    {
      temporary = false,
      active = () => true,
      clock: timer,
    }: { clock?: Partial<typeof clock>; temporary?: boolean; active?: (() => boolean) | undefined } = {},
  ) {
    this.#page = page;
    this.#cfg = cfg;
    this.#map = map;
    this.#workspace = workspace;
    this.#temporary = temporary;
    this.#active = active;
    this.#clock = { ...clock, ...timer };
    page.setDefaultTimeout(cfg.browser.wait_timeout_seconds * 1000);
    page.setDefaultNavigationTimeout(30000);
    this.#monitor = new Monitor(
      page,
      cfg,
      workspace,
      undefined,
      (tab, run) => tabPicture(this.#target(tab, run)),
      this.#clock,
    );
    const issue = () => {
      if (this.undrained) throw new HealthError(this.undrained);
      return nextId();
    };
    this.#view = new View(page, cfg, map, issue, {
      clock: timer,
      settle: () => this.#monitor.settle(),
      check: () => this.#ready(),
      gesture: (state) => this.#monitor.gesture(state),
      config: () => workspaceConfig(workspace),
      expectedHttp: (reply) => this.#monitor.isExpectedHttp(reply),
      expire: (reason) => {
        this.#expiry = reason;
      },
    });
    this.#guard = new DispatchGuard(
      page,
      this.#view,
      this.#monitor,
      (value = page.url()) => {
        const url = pageAddress(cfg, value, true);
        const route = url ? mappedRoute(map, url) : null;
        return route && (route.includes("#") ? route : route + routeHash(new URL(value).hash));
      },
      cfg.map.frame_routes,
      (step, dest) => exploration(page, workspace, cfg, step, dest),
    );
  }
  #target(page: Page, run: string) {
    return {
      page,
      run,
      workspace: this.#workspace,
      selectors: this.#cfg.browser.mask_selectors,
      time: this.#clock,
      active: () => !this.undrained,
    };
  }
  get expired() {
    return !!this.#expiry || this.#monitor.expired;
  }
  get undrained() {
    return this.#monitor.undrained;
  }
  get blockedByDialog() {
    return this.#monitor.blockedByDialog;
  }
  get stopped() {
    return this.#monitor.stopped;
  }
  boot() {
    return this.#view.boot();
  }
  get blank() {
    return this.#page.url() === "about:blank";
  }
  address(step?: Step) {
    return this.#view.address(step);
  }
  started(run: string, check: StartCheck) {
    return this.#matched === JSON.stringify([run, check]);
  }
  async start(cmd: Act, check: StartCheck, opening: boolean) {
    let missing = check.fields.map((field) => field.name);
    this.#monitor.begin(cmd.run_id, "start-check");
    this.#monitor.advance("start check, no test step ran");
    const result = await this.#during(cmd, async (state) => {
      await this.#ready();
      if (opening) await this.#view.withBinding(this.#guard.explore, () => this.#view.open(check.path));
      await this.#monitor.settle();
      await this.#ready();
      missing = await differing(
        this.#page,
        check,
        opening ? this.#cfg.browser.wait_timeout_seconds * 1000 : 1000,
      );
      await this.#ready();
      location(this.#cfg, this.#map, this.#page, state);
      if (missing.length) state.snapshot = await this.#shot();
    });
    const seen = this.#receipt(result);
    if (!missing.length && !result.error) this.#matched = JSON.stringify([cmd.run_id, check]);
    return { missing, seen, result };
  }
  get newest() {
    return this.undrained ? "" : this.#view.newest;
  }
  accepts(snapshotId: string) {
    return !this.undrained && this.#view.accepts(snapshotId);
  }
  async availability() {
    const pending = this.#monitor.pendingDialogs;
    if (pending) await pending;
    return this.undrained;
  }
  withManagedTab<T>(operation: () => Promise<T>) {
    return this.#monitor.during(() => this.#monitor.withManagedTab(operation));
  }
  async #ready() {
    await this.#check();
    if (this.#monitor.dialogError) throw new UiError(this.#monitor.dialogError);
  }
  #connected() {
    if (this.undrained) throw new HealthError(this.undrained);
    if (!this.#active()) throw new ClientDisconnected("Client disconnected. Never replay an action.");
    if (this.#expiry) throw new HealthError(this.#expiry);
  }
  async #check() {
    this.#connected();
    await this.#monitor.check();
    this.#connected();
  }
  #forget() {
    this.#view.forget();
    this.#matched = "";
  }
  drain(reason?: string) {
    if (reason && !this.undrained) this.#view.clear(reason);
    if (reason) this.#forget();
    return this.#monitor.pendingDialogs ? {} : this.#monitor.checkpoint();
  }
  async close() {
    try {
      if (!(await this.availability())) await this.#view.close();
    } finally {
      await this.#monitor.close();
    }
  }
  async execute(command: Act | Snapshot): Promise<Outcome> {
    if ("steps" in command) return this.#act(command);
    try {
      return await this.#monitor.during(async () => {
        await this.#check();
        await checkNavigation(this.#map, this.#page, this.#cfg, this.#workspace);
        const text = await this.#view.snapshot(command);
        await this.#check();
        return { text, result: null, error: "" };
      });
    } catch (e) {
      return { text: "", error: summary(e), result: null };
    }
  }
  executeRecorded(cmd: Act, binding: Binding) {
    return this.#act(cmd, binding);
  }
  async #act(input: Act, binding?: Binding): Promise<Outcome> {
    if (this.undrained) return refusal(this.undrained);
    const cmd = validateAct(input);
    if (typeof cmd === "string") return refusal(cmd);
    if (
      binding
        ? input.run_id !== binding.id || !/^b\.[0-9a-f]{12}\.[a-zA-Z0-9][\w.-]{0,79}$/.test(input.run_id)
        : input.run_id.startsWith("b.")
    )
      return refusal("Use the latest approved batch for this run.");
    return this.#attempt(cmd, binding);
  }
  async #attempt(cmd: Act, binding?: Binding): Promise<Outcome> {
    const journey = journal(cmd, binding);
    if (!binding) this.#monitor.begin(cmd.run_id);
    const result = await this.#during(
      cmd,
      async (result) => {
        await this.#check();
        await this.#view.begin(cmd);
        if (!binding) {
          const first = cmd.steps[0];
          if (first) await this.#guard.explore(first, this.#view.address(first));
          this.#view.spend(cmd.steps);
        }
        const scan = binding
          ? await this.#guard.run(
              cmd,
              binding,
              () => this.#run(cmd, result, journey),
              () =>
                result.halted === "unsent" ||
                (!!binding.accessibility && !result.steps_completed && !result.check_failed),
              (step) => halt(result, step, false, new UiError("Stability Check could not start.")),
            )
          : await this.#view.withBinding(this.#guard.explore, () => this.#run(cmd, result));
        this.#connected();
        const image = await this.#evidence(cmd, result);
        if (image) binding?.captured?.(image);
        await this.#check();
        if (binding?.accessibility && scan) {
          const gap = (result.check_failed && scan.gap) || "changed state";
          binding.scanned(result.error ? { ...scan, gap, rules: [] } : scan);
          if (scan.gap === "changed state" && result.check_failed) {
            delete result.check_failed;
            result.error = "Page changed. Verify the current state.";
          }
          if (
            scan.gap &&
            (binding.accessibility.required || scan.gap === "changed state" || !result.steps_completed)
          )
            result.error ||= "Gap: accessibility evidence incomplete.";
        }
      },
      binding,
    );
    this.#finish(result, binding, journey, cmd.steps.length);
    if (this.#temporary && result.auth_expired)
      result.error = "Temporary session expired. Reset and verify sign-in. Never replay.";
    result.ok = !result.error;
    return { result, text: "", error: "" };
  }
  async #during(
    cmd: Act,
    perform: (state: StepResult) => Promise<void>,
    binding?: Binding,
  ): Promise<StepResult> {
    const state = initial();
    try {
      return await this.#monitor.during(async () => {
        try {
          await perform(state);
          return state;
        } catch (e) {
          return this.#interrupted(e, state, cmd, binding);
        }
      });
    } catch (error) {
      return { ...initial(), error: summary(error), steps_completed: state.steps_completed };
    }
  }
  get #unsafe() {
    return this.expired || this.stopped;
  }
  async #interrupted(e: unknown, prior: StepResult, cmd: Act, binding?: Binding) {
    if (this.undrained) throw e;
    let result = prior;
    if (e instanceof HealthError || this.#unsafe) {
      const stop_screenshot = await this.#stopped(cmd);
      this.#view.clear();
      if (this.#unsafe || binding?.sessionMismatch) this.#forget();
      result = { ...initial(), auth_expired: this.expired, steps_completed: prior.steps_completed };
      if (stop_screenshot) result.stop_screenshot = stop_screenshot;
    }
    result.error = summary(e);
    if (binding) interrupted(binding, e, result, cmd);
    if (e instanceof StaleError && cmd.snapshot !== false && !prior.steps_completed)
      result.snapshot = await this.#shot().catch(() => undefined);
    return result;
  }
  async #stopped(cmd: Act) {
    const url = this.#page.url();
    const outside = url !== "about:blank" && !allowed(this.#cfg.app, url);
    if (this.#pictured || this.#page.isClosed() || !(this.#unsafe || outside)) return;
    this.#pictured = true;
    return stopPicture(this.#target(this.#page, runOf(cmd)));
  }
  #dialogFailure(result: StepResult, binding?: Binding) {
    if (!this.#monitor.dialogError) return;
    if (binding) binding.interrupted = true;
    if (!this.#unsafe || !result.error) result.error = this.#monitor.dialogError;
    delete result.check_failed;
    delete result.halted;
  }
  #receipt(result: StepResult, binding?: Binding) {
    this.#dialogFailure(result, binding);
    const data = this.#monitor.take(!binding?.sessionMismatch);
    result.errors_observed = data.errors;
    result.evidence = data.counts;
    if (data.dialogs.length) result.dialogs = data.dialogs;
    if (data.tabs.length) result.tabs = data.tabs;
    return data;
  }
  #finish(
    result: StepResult,
    binding: Binding | undefined,
    journey: JourneyStep[] | undefined,
    count: number,
  ) {
    this.#view.end();
    if (binding && !binding.claimed && !this.#unsafe && !this.blockedByDialog) return;
    const data = this.#receipt(result, binding);
    if (result.snapshot && (result.error || data.errors.length || data.dialogs.length || data.tabs.length))
      result.snapshot = this.#view.expandPartial(result.snapshot);
    if (!this.#unsafe && !binding?.sessionMismatch && !this.undrained) {
      const { details, dropped, raw } = data;
      binding?.diagnostics?.({ details, dropped, raw });
      if (journey?.length === count && (!result.error || result.check_failed))
        binding?.recorded?.(journey, this.#page.url());
    }
  }
  async #step(step: Step, cmd: Act, result: StepResult, journey?: JourneyStep[]) {
    await this.#ready();
    await checkNavigation(this.#map, this.#page, this.#cfg, this.#workspace);
    this.#monitor.advance(`step ${result.steps_completed + 1}, action may have run`);
    this.#monitor.expectDialog(step.dialog);
    try {
      const obs = await this.#dispatch(step, cmd, journey);
      record(result, obs);
      if (!result.error && ["goto", "back", "reload"].includes(step.op)) {
        const address = pageAddress(this.#cfg, this.#page, true);
        return () => {
          if (address) locate(this.#map, address);
          return {};
        };
      }
      if (!result.error || obs.check_failed) return obs.commit;
    } finally {
      this.#monitor.expectDialog();
    }
  }
  async #dispatch(step: Step, cmd: Act, journey?: JourneyStep[]) {
    const observation = await this.#view.step(step, journey);
    this.#connected();
    if (!cmd.burst) await this.#monitor.settle();
    await this.#monitor.dialogMatched();
    await this.#ready();
    return observation;
  }
  async #run(cmd: Act, result: StepResult, journey?: JourneyStep[]) {
    const pending: (() => StepObservation)[] = [];
    for (const step of cmd.steps) {
      try {
        const commit = await this.#step(step, cmd, result, journey);
        if (commit) {
          if (cmd.burst) pending.push(commit);
          else learned(result, commit());
        }
      } catch (e) {
        if (this.undrained || e instanceof HealthError) throw e;
        const sent =
          this.#view.dispatched ||
          (this.#view.sent &&
            (result.steps_completed > 0 ||
              this.#monitor.sentRequest ||
              step.op === "hover" ||
              step.op === "click" ||
              !!this.#monitor.dialogError));
        halt(result, step, sent, e);
      }
      if (result.error) break;
    }
    if (cmd.burst) await this.#monitor.settle();
    await this.#check();
    this.#dialogFailure(result);
    if (cmd.burst) finishBurst(this.#map, pending, result, journey);
  }
  async #shot(query: v.InferInput<typeof snapshot> = {}, compact = false) {
    try {
      return await this.#view.snapshot(v.parse(snapshot, query), compact);
    } catch (e) {
      await this.#check();
      return `Snapshot unavailable. ${summary(e)}`;
    }
  }
  async #evidence(cmd: Act, result: StepResult) {
    this.#monitor.advance(`evidence after ${result.steps_completed} completed steps`);
    location(this.#cfg, this.#map, this.#page, result);
    if (result.halted === "unsent") result.snapshot = await this.#shot();
    else if (cmd.snapshot !== false || cmd.steps[0]?.op === "scroll")
      result.snapshot = await this.#shot(
        { scope: cmd.scope, find: cmd.find, snapshot_id: cmd.snapshot_id },
        summarize(cmd, result),
      );
    if (result.current_url && (cmd.screenshot || result.error)) {
      await this.#check();
      return capture(this.#target(this.#page, runOf(cmd)), result, {
        verify: async () => {
          await this.#check();
          return this.#view.verified();
        },
        hides: (boxes) => this.#view.hides(boxes),
      });
    }
  }
}

function interrupted(binding: Binding, error: unknown, result: StepResult, cmd: Act) {
  if (binding.accessibility) delete result.check_failed;
  if (!binding.claimed) {
    if (error instanceof HealthError && error.beforeStep) result.error = error.beforeStep;
    else if (!(error instanceof UiError || error instanceof ApprovalError)) binding.interrupted = true;
  } else if (
    binding.measured &&
    error instanceof ClientDisconnected &&
    cmd.steps.some((s) => interaction(s.op))
  ) {
    binding.interrupted = true;
  }
}
function finishBurst(
  db: MapDb,
  pending: (() => StepObservation)[],
  result: StepResult,
  journey?: JourneyStep[],
) {
  const saved = !result.error && commitBurst(db, pending);
  if (saved) {
    for (const item of saved) learned(result, item);
  } else journey?.splice(0);
}
