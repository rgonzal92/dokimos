import type { Page } from "playwright-core";
import { captureStep, type JourneyStep } from "../../core/journey.ts";
import type { Act, MapDb as Database, Snapshot, Step } from "../types.ts";
import { Refs } from "./_snapshot.ts";
import { type Config, type Options, type StepObservation, UiError } from "./_types.ts";

export { type StepObservation, UiError } from "./_types.ts";

import { validateAct } from "./_validate.ts";

export { validateAct };

import { check, precheck } from "./_check.ts";
import { Controls } from "./_control.ts";
import { Field } from "./_field.ts";
import { Guard } from "./_guard.ts";
import { navigate } from "./_navigate.ts";
import { Checkpoint } from "./_paint.ts";
import { evaluate } from "./_script.ts";
export class View {
  readonly #cfg: Config;
  readonly #options: Options;
  readonly #refs: Refs;
  readonly #checkpoint = new Checkpoint();
  #proof = 0;
  readonly #controls: Controls;
  readonly #guard: Guard;
  #at = 0;
  #steps: Step[] = [];
  readonly #field: Field;
  constructor(page: Page, cfg: Config, map: Database, nextId: () => number, options: Options) {
    this.#field = new Field(options);
    this.#cfg = cfg;
    this.#options = options;
    this.#refs = new Refs(page, nextId, () => this.#guard.edits.reset());
    this.#controls = new Controls(this.#refs, map, cfg, options, () => this.#steps);
    this.#guard = new Guard(this.#refs, this.#controls, options, cfg.browser.wait_timeout_seconds * 1000);
  }
  async snapshot(cmd: Snapshot) {
    return this.#field.snapshot(
      this.#refs.page,
      () => this.#refs.snapshot(cmd, this.#controls.intents(), (tree) => this.#guard.reset(tree)),
      !cmd.cursor,
    );
  }
  async begin(cmd: Act) {
    this.#at = 0;
    this.#steps = cmd.steps;
    await this.#guard.edits.begin(cmd.run_id);
    this.#proof = cmd.screenshot ? cmd.steps.length : 0;
    await this.#checkpoint.clear();
    validateAct(cmd);
    await this.#refs.begin(cmd);
    await precheck(this.#controls, cmd.steps);
    await this.#guard.plan(cmd.steps);
  }
  async step(step: Step, journey?: JourneyStep[]): Promise<StepObservation> {
    const pin = await this.#guard.admit(step, this.#steps.slice(this.#at));
    this.#at++;
    if (step.op === "field_state") {
      return this.#field.check(this.root(step.target ?? ""));
    }
    if (step.op === "scroll") {
      await this.#refs.scroll(step.scope ?? "");
      return {};
    }
    if (step.op === "eval") {
      return evaluate(this.#refs.root(step.scope, true), step.value ?? step.target ?? "");
    }
    if (["goto", "back", "reload"].includes(step.op)) {
      const direct = await navigate(this.#refs.page, step, this.#cfg, this.#options);
      const entry = journey && direct && captureStep(step, this.#controls.location()[0], null, this.#steps);
      if (entry) journey?.push(entry);
      return {};
    }
    if (step.op === "check") {
      return check(
        this.#controls,
        step,
        this.#guard.edits,
        journey,
        this.#at === this.#proof ? (el) => this.#checkpoint.reveal(this.#refs, el, step) : undefined,
      );
    }
    if (step.op === "press" && !step.target) {
      await this.#guard.press(step);
      return {};
    }
    return this.#act(step, pin, journey);
  }
  async #act(step: Step, pin: Awaited<ReturnType<Guard["admit"]>>, journey?: JourneyStep[]) {
    const item = await this.#controls.control(step);
    if (!item) throw new UiError("Unknown target.");
    if (step.op === "wait") {
      try {
        await item.element.waitFor({
          state: "visible",
          timeout: this.#cfg.browser.wait_timeout_seconds * 1000,
        });
      } catch {
        throw new UiError(
          "Wait unavailable. Check readiness, scope and duplicate controls. Take a fresh Snapshot.",
        );
      }
      if (this.#at === this.#proof) await this.#checkpoint.reveal(this.#refs, item.element, step);
      if (journey) await this.#controls.recordWait(journey, step, item.element, item.anchor);
    } else await this.#guard.dispatch(step, item, pin, journey);
    return this.#controls.commit(item, this.#at, journey);
  }
  nonWriting(step: Step) {
    return this.#controls.nonWriting(step);
  }
  inspect(step: Step) {
    return this.#refs.validate([step]).then(() => this.#controls.inspect(step));
  }
  frame(ref: string) {
    return this.#refs.frame(ref);
  }
  root(ref: string) {
    const token = this.#refs.resolve(ref);
    if (!token) throw new UiError("Use a listed Snapshot Ref.");
    return token.element;
  }
  validate(ref: string) {
    return this.#refs.validate([{ op: "wait", target: ref }]);
  }
  verified() {
    return this.#checkpoint.verified();
  }
  end() {
    this.#guard.end();
    this.#steps = [];
  }
  clear(reason?: string) {
    this.#refs.clear(reason);
    void this.#guard.edits.reset();
    void this.#field.close();
  }
  async close() {
    this.#refs.clear();
    await this.#field.close();
    await this.#guard.close();
    await this.#checkpoint.clear();
    await this.#refs.documents.close();
  }
}
export { explicitRole } from "./_check.ts";
