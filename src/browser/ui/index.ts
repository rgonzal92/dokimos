import { hash } from "node:crypto";
import type { Locator, Page } from "playwright-core";
import { captureStep, type JourneyStep } from "../../core/journey.ts";
import { interaction } from "../../core/operations.ts";
import { isPassive } from "../../core/report/index.ts";
import type { Box } from "../_mask.ts";
import type { Act, MapDb as Database, Snapshot, Step } from "../types.ts";
import { verifyArea } from "./_area.ts";
import { framePath } from "./_frame-path.ts";
import { pinAddress, Refs } from "./_snapshot.ts";
import { type Config, type Options, type StepObservation, UiError } from "./_types.ts";

export { StaleError, type StepObservation, UiError } from "./_types.ts";

import { validateAct } from "./_validate.ts";

export { validateAct };

import { check, precheck } from "./_check.ts";
import { Controls } from "./_control.ts";
import { Guard } from "./_guard.ts";
import { address, destination, navigate } from "./_navigate.ts";
import { Checkpoint } from "./_proof.ts";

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
  constructor(page: Page, cfg: Config, map: Database, nextId: () => number, options: Options) {
    this.#cfg = cfg;
    this.#options = options;
    this.#refs = new Refs(page, nextId, () => this.#guard.edits.reset(), cfg.browser.mask_selectors);
    this.#controls = new Controls(this.#refs, map, cfg, () => this.#steps);
    this.#guard = new Guard(this.#refs, this.#controls, options, cfg);
  }
  async snapshot(cmd: Snapshot, compact = false) {
    return this.#refs.snapshot(
      cmd,
      () => this.#controls.intents(),
      (tree) => this.#guard.reset(tree),
      compact,
    );
  }
  expandPartial(text: string) {
    return this.#refs.expandPartial(text);
  }
  boot() {
    return this.#refs.mint();
  }
  get newest() {
    return this.#refs.newest;
  }
  accepts(id: string) {
    return this.#refs.accepts(id);
  }
  forget() {
    this.#refs.forget();
  }
  spend(steps: Step[]) {
    this.#refs.spend(steps);
  }
  get sent() {
    return this.#guard.sent;
  }
  get dispatched() {
    return this.#guard.dispatched;
  }
  async begin(cmd: Act) {
    this.#at = 0;
    this.#steps = cmd.steps;
    await this.#guard.edits.begin(cmd.run_id);
    this.#proof = cmd.screenshot ? cmd.steps.length : 0;
    await this.#checkpoint.clear();
    validateAct(cmd);
    await this.#refs.begin(cmd);
    await this.#guard.checkFrames(cmd.steps);
    await this.#ready(cmd.steps[0]);
    await precheck(this.#controls, cmd.steps);
    await this.#guard.plan(cmd.steps);
  }
  address(step?: Step) {
    return step?.op === "goto" ? address(this.#refs.page, step, this.#cfg) : undefined;
  }
  async open(target: string) {
    await this.#navigate({ op: "goto", target });
    this.#options.gesture?.("end");
  }
  async #navigate(step: Step, journey?: JourneyStep[]) {
    const direct = await navigate(
      this.#refs.page,
      step,
      this.#cfg,
      this.#options,
      () => this.#guard.send(),
      this.#guard.recheck,
    );
    const entry = journey && direct && captureStep(step, this.#controls.location()[0], null, this.#steps);
    if (entry) journey?.push(entry);
    return {};
  }
  async #ready(step?: Step) {
    if (step?.op === "goto") destination(this.#refs.page, step, this.#cfg);
    if (!step?.target || !interaction(step.op)) return;
    const { element } = await this.#controls.resolve(step, !!step.scope);
    if ((await element.count().catch(() => 0)) === 1) return;
    const timeout = this.#cfg.browser.wait_timeout_seconds * 1000;
    await element
      .first()
      .waitFor({ state: "attached", timeout })
      .catch(() => {});
    const count = await element.count();
    if (count !== 1)
      throw new UiError(count ? "Several controls match. Use a fresh Ref." : "Control not found.");
  }
  async withBinding(
    recheck: NonNullable<Guard["recheck"]>,
    action: () => Promise<void>,
    allowPointer?: Guard["allowPointer"],
    field?: Controls["field"],
  ) {
    this.#guard.recheck = recheck;
    this.#guard.allowPointer = allowPointer;
    this.#controls.field = field;
    try {
      await action();
    } finally {
      this.#guard.recheck = undefined;
      this.#guard.allowPointer = undefined;
      this.#controls.field = undefined;
    }
  }
  async step(step: Step, journey?: JourneyStep[]): Promise<StepObservation> {
    this.#guard.sent = false;
    this.#guard.dispatched = false;
    if (!isPassive([step.op])) await this.#checkpoint.clear();
    let picture = true;
    try {
      const result = await this.#perform(step, journey);
      picture = !!result.error || this.#at === this.#proof;
      return this.#controls.pending(result);
    } finally {
      if (this.#guard.sent) this.#options.gesture?.("end");
      if (picture) await this.#checkpoint.before();
    }
  }
  async #perform(step: Step, journey?: JourneyStep[]): Promise<StepObservation> {
    const pin = await this.#guard.admit(step, this.#steps.slice(this.#at));
    this.#at++;
    if (["scroll", "check"].includes(step.op)) await this.#guard.recheck?.(step);
    if (step.op === "scroll") return this.#scoped(step);
    if (["goto", "back", "reload"].includes(step.op)) return this.#navigate(step, journey);
    if (step.op === "check") {
      return check(
        this.#controls,
        step,
        this.#guard.edits,
        (el, node) =>
          this.#checkpoint.track(el, node, step, this.#at === this.#proof ? this.#refs : undefined),
        journey,
      );
    }
    if (step.op === "press" && !step.target) {
      await this.#guard.press(step);
      return {};
    }
    return this.#act(step, pin, journey);
  }
  async #scoped(step: Step) {
    const root = this.#refs.root(step.scope);
    const node = "elementHandle" in root ? await root.elementHandle() : undefined;
    try {
      if (node) await pinAddress(node, this.#cfg.app);
      this.#guard.send();
      if (!node) throw new UiError("Use a scoped scroll.");
      await this.#refs.scroll(node);
      return {};
    } finally {
      await node?.dispose();
    }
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
      await this.#guard.recheck?.(step);
      if (this.#at === this.#proof)
        await this.#checkpoint.track(item.element, await item.element.elementHandle(), step, this.#refs);
      await verifyArea(item.element, item.anchor?.area);
      if (journey) await this.#controls.recordWait(journey, step, item.element, item.anchor);
    } else await this.#guard.dispatch(step, item, pin, journey);
    return this.#controls.stage(item, this.#at, journey);
  }
  inspect(step: Step) {
    return this.#refs.validate([step]).then(() => this.#controls.inspect(step));
  }
  async memoryFrame(frame: Locator) {
    const docs = this.#refs.documents;
    const generation = docs.navigation;
    const node = await frame.elementHandle({ timeout: 500 });
    try {
      const verify = await pinAddress(node, this.#cfg.app);
      const path = await framePath(node, true);
      if (!path) return;
      const frames = verify();
      const urls = frames.map((f) => f.url());
      if (urls.some((url) => !/^https?:\/\/[^/?#]+\/[a-zA-Z0-9_/-]*$/.test(url))) return;
      const current = () =>
        generation === docs.navigation && frames.every((f, i) => !f.isDetached() && f.url() === urls[i]);
      if (current()) return { key: hash("sha256", JSON.stringify([path, urls])), current };
    } finally {
      await node.dispose();
    }
  }
  frame(ref: string) {
    return this.#refs.frame(ref);
  }
  root(ref: string) {
    const token = this.#refs.resolve(ref);
    if (!token) throw new UiError("Use a listed Snapshot Ref.");
    return token.element;
  }
  async validate(ref: string) {
    await this.#refs.validate([{ op: "wait", target: ref }]);
  }
  verified() {
    return this.#checkpoint.verified();
  }
  hides(boxes: Box[]) {
    return this.#checkpoint.under(boxes);
  }
  end() {
    void this.#checkpoint.clear();
    this.#controls.reset();
    this.#guard.end();
    this.#steps = [];
  }
  clear(reason?: string) {
    this.#refs.clear(reason);
    void this.#checkpoint.clear();
    void this.#guard.edits.reset();
  }
  async close() {
    this.#refs.clear();
    await this.#guard.close();
    await this.#checkpoint.clear();
    await this.#refs.documents.close();
  }
}
export { explicitRole } from "./_check.ts";
