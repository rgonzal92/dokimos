import { join } from "node:path";
import type { Page } from "playwright-core";
import * as v from "valibot";
import { loadConfig } from "../core/config.ts";
import type { JourneyStep } from "../core/journey.ts";
import { snapshot } from "../core/models.ts";
import { mappedRoute } from "../store/navigation.ts";
import { capture, location, pageAddress } from "./_capture.ts";
import { ApprovalError } from "./approval.ts";
import { type Binding, DispatchGuard } from "./binding.ts";
import { HealthError, Monitor } from "./passive/index.ts";
import type { Act, MapDb, Outcome, Snapshot, Step, StepResult } from "./types.ts";
import { StaleError, type StepObservation, UiError, View } from "./ui/index.ts";
import { initial, refusal, validateAct } from "./validation.ts";

type Config = ReturnType<typeof loadConfig>;
function known(error: unknown): error is Error {
  return error instanceof ApprovalError || error instanceof UiError || error instanceof HealthError;
}
function summary(error: unknown) {
  if (known(error)) return error.message;
  return "Browser interrupted. Inspect the current state. Never replay an action.";
}
function halt(result: StepResult, step: Step, sent: boolean, error: unknown) {
  result.error = summary(error);
  if (["wait", "check"].includes(step.op)) result.halted = "read";
  else if (!sent) {
    result.halted = "unsent";
    result.error = `${known(error) ? error.message : "Control unavailable."} Step ${result.steps_completed + 1} was not sent.`;
  }
}
function record(result: StepResult, obs: StepObservation) {
  if (obs.field_state) result.field_state = obs.field_state;
  if (obs.healed) result.healed_locators.push(obs.healed);
  if (obs.cache) result.cache.push(obs.cache);
  if (obs.evaluation !== undefined) result.eval_results.push(obs.evaluation);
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
  readonly #view: View;
  readonly #temporary: boolean;
  readonly #guard: DispatchGuard;
  readonly #active: () => boolean;
  #expiry = "";
  constructor(
    page: Page,
    cfg: Config,
    map: MapDb,
    nextId: () => number,
    workspace: string,
    {
      temporary = false,
      active = () => true,
    }: { temporary?: boolean; active?: (() => boolean) | undefined } = {},
  ) {
    this.#page = page;
    this.#cfg = cfg;
    this.#map = map;
    this.#workspace = workspace;
    this.#temporary = temporary;
    this.#active = active;
    page.setDefaultTimeout(cfg.browser.wait_timeout_seconds * 1000);
    page.setDefaultNavigationTimeout(30000);
    this.#monitor = new Monitor(page, cfg, workspace);
    this.#view = new View(page, cfg, map, nextId, {
      settle: () => this.#monitor.settle(),
      check: () => this.#check(),
      gesture: (active) => this.#monitor.gesture(active),
      config: () => loadConfig(join(workspace, ".dokimos/config.toml"), { safe: true }),
      expire: (reason) => {
        this.#expiry = reason;
      },
    });
    this.#guard = new DispatchGuard(page, this.#view, this.#monitor, () =>
      mappedRoute(map, pageAddress(cfg, page)),
    );
  }
  get expired() {
    return !!this.#expiry || this.#monitor.expired;
  }
  get stopped() {
    return this.#monitor.stopped;
  }
  get unverified() {
    return this.#monitor.unverified;
  }
  boot() {
    return this.#view.boot();
  }
  get newest() {
    return this.#view.newest;
  }
  accepts(snapshotId: string) {
    return this.#view.accepts(snapshotId);
  }
  withManagedTab<T>(operation: () => Promise<T>) {
    return this.#monitor.withManagedTab(operation);
  }
  async #check() {
    if (!this.#active()) throw new HealthError("Client disconnected. Never replay an action.");
    if (this.#expiry) throw new HealthError(this.#expiry);
    await this.#monitor.check();
  }
  drain(reason?: string) {
    if (reason) this.#view.clear(reason);
    if (reason) this.#view.forget();
    return this.#monitor.checkpoint();
  }
  async close() {
    try {
      await this.#view.close();
    } finally {
      await this.#monitor.close();
    }
  }
  async execute(command: Act | Snapshot): Promise<Outcome> {
    if ("steps" in command) return this.#act(command);
    try {
      await this.#check();
      const text = await this.#view.snapshot(command);
      await this.#check();
      return { text, result: null, error: "" };
    } catch (e) {
      return { text: "", error: summary(e), result: null };
    }
  }
  executeRecorded(cmd: Act, binding: Binding) {
    return this.#act(cmd, binding);
  }
  async #act(input: Act, binding?: Binding): Promise<Outcome> {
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
    let result = initial();
    const journey: JourneyStep[] | undefined = binding?.recorded && [];
    if (!binding) this.#monitor.begin(cmd.run_id);
    try {
      await this.#check();
      await this.#view.begin(cmd);
      if (!binding) this.#view.spend(cmd.steps);
      const scan = binding
        ? await this.#guard.run(
            cmd,
            binding,
            () => this.#run(cmd, result, journey),
            () => result.halted === "unsent",
          )
        : await this.#run(cmd, result);
      if (cmd.steps[0]?.op !== "field_state") await this.#evidence(cmd, result);
      await this.#check();
      if (binding?.accessibility && scan) {
        binding.scanned(result.error ? { ...scan, gap: "changed state", rules: [] } : scan);
        if (scan.gap) result.error ||= "Gap: accessibility evidence incomplete.";
      }
    } catch (e) {
      result = await this.#interrupted(e, result, cmd, !!binding && !binding.claimed);
    } finally {
      this.#finish(result, binding, journey, cmd.steps.length);
    }
    if (this.#temporary && result.auth_expired)
      result.error = "Temporary session expired. Reset and verify sign-in. Never replay.";
    result.ok = !result.error;
    return { result, text: "", error: "" };
  }
  get #unsafe() {
    return this.expired || this.unverified || this.stopped;
  }
  async #interrupted(e: unknown, prior: StepResult, cmd: Act, refused: boolean) {
    let result = prior;
    if (e instanceof HealthError || this.#unsafe) {
      this.#view.clear();
      if (this.#unsafe) this.#view.forget();
      result = { ...initial(), auth_expired: this.expired, steps_completed: prior.steps_completed };
    }
    result.error = refused && !known(e) ? "Control unavailable. Check the target and scope." : summary(e);
    if (e instanceof StaleError && cmd.snapshot && !prior.steps_completed)
      result.snapshot = await this.#shot().catch(() => undefined);
    return result;
  }
  #finish(
    result: StepResult,
    binding: Binding | undefined,
    journey: JourneyStep[] | undefined,
    count: number,
  ) {
    this.#view.end();
    if (binding && !binding.claimed && !this.#unsafe) return;
    const data = this.#monitor.take();
    result.errors_observed = data.errors;
    result.evidence = data.counts;
    if (!this.#unsafe) {
      const { details, dropped, raw } = data;
      binding?.diagnostics?.({ details, dropped, raw });
      if (journey?.length === count && (!result.error || result.check_failed)) binding?.recorded?.(journey);
    }
  }
  async #step(step: Step, cmd: Act, result: StepResult, journey?: JourneyStep[]) {
    await this.#check();
    this.#monitor.advance(`step ${result.steps_completed + 1}, action may have run`, step.op);
    const observation = await this.#view.step(step, journey);
    if (!cmd.burst) await this.#monitor.settle();
    await this.#check();
    record(result, observation);
  }
  async #run(cmd: Act, result: StepResult, journey?: JourneyStep[]) {
    for (const step of cmd.steps) {
      try {
        await this.#step(step, cmd, result, journey);
      } catch (e) {
        if (e instanceof HealthError) throw e;
        halt(result, step, this.#view.sent, e);
      }
      if (result.error) break;
    }
    if (cmd.burst) await this.#monitor.settle();
    await this.#check();
  }
  async #shot(query: v.InferInput<typeof snapshot> = {}) {
    try {
      return await this.#view.snapshot(v.parse(snapshot, query));
    } catch (e) {
      await this.#check();
      return `Snapshot unavailable. ${summary(e)}`;
    }
  }
  async #evidence(cmd: Act, result: StepResult) {
    this.#monitor.advance(`evidence after ${result.steps_completed} completed steps`);
    location(this.#cfg, this.#map, this.#page, result);
    if (result.halted === "unsent") result.snapshot = await this.#shot();
    else if (cmd.snapshot || cmd.steps[0]?.op === "scroll")
      result.snapshot = await this.#shot({ scope: cmd.scope, find: cmd.find, snapshot_id: cmd.snapshot_id });
    if (result.current_url && (cmd.screenshot || result.error)) {
      await this.#check();
      await capture(
        this.#page,
        this.#workspace,
        cmd.run_id.replace(/^b\.[a-f0-9]{12}\./, ""),
        result,
        async () => {
          await this.#check();
          return this.#view.verified();
        },
      );
    }
  }
}
