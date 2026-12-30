import type { JourneyStep } from "../../core/journey.ts";
import { interaction } from "../../core/operations.ts";
import { placed } from "../_frames.ts";
import { clock, dispatchWindow } from "../_timeout.ts";
import type { PointerGate, Step } from "../types.ts";
import { area } from "./_area.ts";
import type { Control, Controls } from "./_control.ts";
import { verifyLearning } from "./_learn.ts";
import { key, NotShown, Records } from "./_records.ts";
import { type PinnedAddress, pinAddress, type Refs, ref } from "./_snapshot.ts";
import { fields } from "./_tree.ts";
import { UiError } from "./_types.ts";
import { named } from "./_validate.ts";

function scripted(step: Step) {
  const element = step.scope && /e\d+$/.test(step.scope);
  return (
    step.op === "eval" && !!element && !/^(?:async\s*)?\(\s*\)/.test((step.value ?? step.target ?? "").trim())
  );
}
function enters(step: Step) {
  return (
    (step.op === "press" && step.value !== "Escape") ||
    step.op === "fill" ||
    step.op === "select" ||
    scripted(step)
  );
}
function changes(step: Step) {
  return interaction(step.op) || scripted(step);
}
const tabs = (step: Step) => step.op === "press" && step.value?.split("+").at(-1) === "Tab";
const keyFields = new Set([...fields, "slider"]);
const alone = (step: Step) => step.op === "press" && !step.target;
async function same(element: Locator, node: ElementHandle) {
  return (
    (await element.count()) === 1 &&
    element.evaluate((el, held) => el === held && el.isConnected, node, { timeout: 150 }).catch(() => false)
  );
}
async function uncovered(node: ElementHandle) {
  let point = await node.evaluate(reachable, null);
  for (let frame = await node.ownerFrame(); point && frame?.parentFrame(); frame = frame.parentFrame()) {
    if (point.x === undefined || point.y === undefined) return true;
    const { owner, map } = await placed(frame);
    try {
      point = await owner.evaluate(reachable, map({ x: point.x, y: point.y }));
    } finally {
      await owner.dispose();
    }
  }
  return !!point;
}
type Plan = { name: string; raw: string; step: Step; node?: ElementHandle };
const deferred = (step: Step) => ["click", "hover"].includes(step.op) && !!named(step.target ?? "");
type Verify = (action?: Step, name?: string) => Promise<ReturnType<Refs["edit"]>>;
type Held = Recipient & { verify: Verify };
type Progress = { entered: boolean; held?: Plan; before?: Plan };
function focused(step: Step, now: Plan, at: Progress, resolved: boolean) {
  if (["check", "wait"].includes(step.op)) return at.held;
  if (step.op === "fill") return now;
  if (step.op !== "press") return;
  const previous = tabs(step) && at.before?.step.op === "select" ? at.before : at.held;
  const comparable = resolved || (previous?.name && now.name);
  if (at.entered && (!previous || (comparable && previous.name !== now.name)))
    throw new UiError("A key would move to a different control. Take a fresh Snapshot first.");
  if (!tabs(step) && (at.held || enters(step))) return now;
}
function advance(step: Step, found: string, at: Progress, records?: Records) {
  let plan: Plan = { name: found, raw: records?.refs.get(found) ?? "", step };
  if (changes(step)) {
    if (alone(step)) {
      const single = at.held?.step.op === "fill" && at.held.step.value?.length === 1;
      const field = at.held?.name.split(":", 1)[0];
      if (!at.held || (field && !keyFields.has(field)) || (single && step.value?.length === 1))
        throw new UiError(
          "Give this key a target in a fresh Snapshot or use the field just entered in this batch.",
        );
      plan = at.held;
    }
    const option =
      at.before?.name.startsWith("combobox:") &&
      plan.name.startsWith("option:") &&
      !records?.refs.has(plan.name);
    if (records && at.entered && !option) {
      try {
        records.require(plan.name, !!step.target && plan.raw === at.held?.raw);
      } catch (error) {
        if (!(error instanceof NotShown && deferred(step))) throw error;
      }
    }
  }
  at.held = focused(step, plan, at, !!records);
  if (!["check", "wait"].includes(step.op)) at.before = plan;
  at.entered ||= enters(step);
  return plan;
}

import type { ElementHandle, JSHandle, Locator } from "playwright-core";
import {
  checkInput,
  choose,
  Edits,
  fillSegments,
  observe,
  type Recipient,
  retained,
  typeSegmented,
  validateInput,
} from "./_edit.ts";
import { pressed, reachable } from "./_probes.ts";
import { moved } from "./_records.ts";
import type { Config, Options } from "./_types.ts";
export class Guard {
  readonly edits = new Edits();
  readonly #options: Options;
  readonly #app: Config["app"];
  readonly #limit: number;
  readonly #clock: typeof clock;
  #remaining(end: number) {
    const ms = Math.ceil(end - this.#clock.now());
    if (ms <= 0) throw new UiError("Control not ready. Take a fresh Snapshot.");
    return ms;
  }
  #held?: Held;
  #recipient?: Recipient;
  #index = 0;
  readonly #refs: Refs;
  readonly #controls: Controls;
  #entered = false;
  #records = new Records();
  #plans: Plan[] = [];
  recheck?: (step: Step, destination?: string) => Promise<unknown>;
  allowPointer?: PointerGate;
  sent = false;
  dispatched = false;
  send(state: "waiting" | "start" = "start") {
    this.sent = true;
    if (state === "start") this.dispatched = true;
    this.#options.gesture?.(state);
  }
  #checkPointer(phase: "hover" | "click") {
    if (this.allowPointer && !this.allowPointer(phase))
      throw new UiError("A matching request already started.");
  }
  async #click(node: ElementHandle, end: number, verify: () => Promise<unknown>) {
    const press = (await retained(node, pressed)) as JSHandle<{
      arrived: Promise<boolean>;
      stop: () => void;
    }>;
    const stop = new AbortController();
    let pressTimer: NodeJS.Timeout | undefined;
    try {
      void press
        .evaluate((p) => p.arrived)
        .then((seen) => {
          if (!seen || !pressTimer || stop.signal.aborted) return;
          this.#clock.clearTimeout(pressTimer);
          this.#options.gesture?.("start");
        })
        .catch(() => {});
      await verify();
      pressTimer = this.#clock.setTimeout(() => stop.abort(), Math.min(dispatchWindow, this.#remaining(end)));
      this.#checkPointer("click");
      await node.click({ steps: 0, signal: stop.signal });
    } finally {
      this.#clock.clearTimeout(pressTimer);
      pressTimer = undefined;
      await press.evaluate((p) => p.stop()).catch(() => {});
      await press.dispose().catch(() => {});
    }
  }
  #withdraw() {
    this.sent = false;
    this.dispatched = false;
    this.#options.gesture?.("withdrawn");
  }
  async #ready(node: ElementHandle, click: boolean, end: number) {
    await node.waitForElementState(click ? "enabled" : "visible", { timeout: this.#remaining(end) });
    await node.waitForElementState("stable", { timeout: this.#remaining(end) });
    await this.#options.check();
    await node.scrollIntoViewIfNeeded({ timeout: this.#remaining(end) });
    for (let i = 0; !(await uncovered(node)); i++) {
      await this.#options.check();
      if (this.#clock.now() >= end) throw new UiError("Another element covers this control.");
      const side = (["center", "end", "start"] as const)[i % 3] ?? "center";
      await node.evaluate((el, side) => {
        if (el instanceof Element) el.scrollIntoView({ block: side, inline: side, behavior: "instant" });
      }, side);
      await this.#clock.sleep(50);
    }
  }
  constructor(refs: Refs, controls: Controls, options: Options, cfg: Config) {
    this.#options = options;
    this.#clock = { ...clock, ...options.clock };
    this.#app = cfg.app;
    this.#limit = cfg.browser.wait_timeout_seconds * 1000;
    this.#refs = refs;
    this.#controls = controls;
  }
  reset(tree: import("./_tree.ts").Tree) {
    this.end();
    this.#entered = false;
    this.#records = new Records();
    this.#records.note(tree);
  }
  async #name(step: Step, afterVisit: boolean) {
    const target = step.target ?? "";
    const role = named(target);
    if (role) return key(role.role, role.name);
    if (afterVisit) return "";
    if (ref.test(target)) return this.#records.byRef.get(target.split(":")[1] ?? "") ?? "";
    if (step.op === "eval") return "";
    try {
      const label = await this.#controls.label(step, 150);
      return label ? key(label.role, label.name) : "";
    } catch {
      return "";
    }
  }
  async checkFrames(steps: Step[]) {
    if (this.#refs.page.frames().length === 1) return;
    for (const step of steps) {
      if (["goto", "back", "reload"].includes(step.op)) break;
      if (step.scope && (interaction(step.op) || step.op === "scroll" || step.op === "eval")) {
        const root = this.#refs.root(step.scope, step.op === "eval");
        if ("elementHandle" in root) await this.#checkFrame(root);
      }
      if (step.target && interaction(step.op)) {
        const item =
          this.#refs.resolve(step.target) ??
          (await this.#controls.resolve(step, true).catch(() => undefined));
        if (item && (await item.element.count()) === 1) await this.#checkFrame(item.element);
      }
    }
  }
  async #checkFrame(element: Locator) {
    const node = await element.elementHandle({ timeout: 500 });
    try {
      await pinAddress(node, this.#app);
    } finally {
      await node.dispose();
    }
  }
  async plan(steps: Step[]) {
    this.end();
    if (!this.#entered && !steps.some((step) => enters(step) || alone(step))) return;
    this.#records.note(await this.#refs.read());
    const at: Progress = { entered: this.#entered };
    let visited = false;
    let records: Records | undefined = this.#records;
    for (const step of steps) {
      visited ||= ["goto", "back", "reload"].includes(step.op);
      if (visited && !at.entered) records = undefined;
      const label =
        (visited && records) || !changes(step) || alone(step) ? "" : await this.#name(step, visited);
      this.#plans.push(advance(step, label, at, records));
    }
    await this.#pin();
  }
  async #pin() {
    let entered = this.#entered;
    for (const plan of new Set(this.#plans)) {
      const { step, raw } = plan;
      const following = entered && step.op === "fill";
      if (!plan.node && raw && (following || !ref.test(step.target ?? ""))) {
        plan.node = await this.#refs.page.getByRef(raw).elementHandle({ timeout: 1000 });
        if (following) await checkInput(plan.node, step.value ?? "");
      }
      entered ||= enters(step);
    }
  }
  end() {
    for (const { node } of new Set(this.#plans)) if (node) void node.dispose().catch(() => {});
    this.#hold();
    this.#recipient?.stop();
    this.#recipient = undefined;
    this.#plans = [];
    this.#index = 0;
  }
  #hold(next?: Held) {
    this.#held?.stop();
    void this.#held?.node.dispose().catch(() => {});
    this.#held = next;
  }
  async #focus(target: Recipient, verify: Verify, edit?: string) {
    const confirm = await verify();
    const active = await target.active(!!edit);
    if (active && edit !== "text") return { confirm, segmented: false };
    this.send("waiting");
    await target.position({ focus: !active, edit });
    const checked = await verify();
    if (!(await target.active(!!edit, false)))
      throw new UiError("Focus changed. Inspect the current state. Take a fresh Snapshot.");
    if (edit !== "text" || (await target.selected())) return { confirm: checked, segmented: false };
    if (await target.segmented()) return { confirm: checked, segmented: true };
    throw new UiError("Control unavailable. Take a fresh Snapshot.");
  }
  async #ensureHeld(step: Step, plan: Plan) {
    if (this.#held) {
      await this.#held.verify(step, plan.name);
      if (await this.#held.active()) return;
    }
    throw new UiError("The last field lost focus. Take a fresh Snapshot before pressing a key.");
  }
  async #confirm(step: Step, plan: Plan) {
    await this.#options.settle();
    if (step.op === "fill" && plan.node)
      await plan.node.waitForElementState("editable", { timeout: this.#limit });
    await this.#refs.validate([plan.step]);
    if (!plan.raw && deferred(step)) await this.#appear(step);
    const records = this.#records;
    records.note(await this.#refs.read());
    records.require(plan.name);
    if (
      plan.raw &&
      records.refs.get(plan.name) !== plan.raw &&
      (!plan.node || (await plan.node.evaluate((el) => el.isConnected)))
    )
      throw new UiError(moved);
    if (alone(step)) await this.#ensureHeld(step, plan);
  }
  async #appear(step: Step) {
    const { element } = await this.#controls.resolve(step, true);
    await element.waitFor({ state: "visible", timeout: this.#limit }).catch(() => {});
  }
  async admit(step: Step, remaining: Step[]) {
    const guarded = this.#entered && changes(step);
    if (!guarded) await this.#refs.validate([step]);
    if (!this.#entered && enters(step) && this.#index > 0) await this.plan(remaining);
    const plan = this.#plans[this.#index++];
    if (guarded) {
      if (!plan) throw new UiError(moved);
      await this.#confirm(step, plan);
    }
    if (!["fill", "press", "check", "wait"].includes(step.op)) this.#hold();
    this.#entered ||= enters(step);
    return guarded ? plan : undefined;
  }
  async #gate(step: Step, item: Control, node: ElementHandle<Element>, guarded?: Plan) {
    const address = await pinAddress(node, this.#app);
    const scope = item.anchor?.area ?? (await area(node));
    const checkLabel = await this.#controls.pinLabel(step, item);
    const verify = async (action = step, name = guarded?.name) => {
      await this.#options.check();
      await this.recheck?.(action);
      const checked = await this.#refs.validate([step]);
      if (name !== undefined) {
        this.#records.note(checked?.tree ?? (await this.#refs.read()));
        this.#records.require(name);
        await this.#checkIdentity(node, name);
      }
      const current =
        item.cached || ref.test(step.target ?? "") ? item : await this.#controls.resolve(step, true);
      if (!(await same(current.element, node))) throw new UiError("Control changed. Take a fresh Snapshot.");
      await checkLabel?.();
      await verifyLearning(node, item.anchor, item.frame?.[1]);
      if ((await area(node)) !== scope) throw new UiError("Control area changed. Take a fresh Snapshot.");
      await this.#options.check();
      address();
      return this.#refs.edit(step, checked);
    };
    return { verify, address };
  }
  async #pointer(node: ElementHandle, click: boolean, verify: () => Promise<unknown>) {
    const end = this.#clock.now() + this.#limit;
    await this.#ready(node, click, end);
    await verify();
    const timeout = Math.min(dispatchWindow, this.#remaining(end));
    this.#checkPointer("hover");
    this.send("waiting");
    await node.hover({ timeout });
    if (!click) return;
    try {
      if (!(await node.isVisible()) || !(await node.isEnabled()) || !(await uncovered(node)))
        await this.#ready(node, true, end);
      await this.#click(node, end, verify);
    } catch (error) {
      if (error instanceof UiError)
        throw new UiError(`${error.message} Moving the pointer may have changed the page. Never replay.`);
      throw error;
    }
  }
  async dispatch(step: Step, item: Control, guarded?: Plan, journey?: JourneyStep[]) {
    const node = await item.element.elementHandle();
    try {
      const { verify, address } = await this.#gate(step, item, node, guarded);
      if (journey) await this.#controls.record(journey, step, node, item.anchor);
      await this.#options.check();
      const value = step.value ?? "";
      if (step.op === "fill" && !guarded) {
        await node.waitForElementState("visible", { timeout: this.#limit });
        const kind = await validateInput(node, value);
        if (kind === "direct" || kind === "text")
          await node.waitForElementState("editable", { timeout: this.#limit });
      }
      if (step.op === "click" || step.op === "hover") await this.#pointer(node, step.op === "click", verify);
      else if (step.op === "select")
        await choose(
          node,
          value,
          this.#limit,
          verify,
          (active) => (active ? this.send() : this.#withdraw()),
          this.#clock,
        );
      else await this.#enter(step, node, verify, address, guarded);
    } finally {
      if (node !== this.#held?.node) await node.dispose().catch(() => {});
    }
  }
  async #enter(
    step: Step,
    node: ElementHandle<Element>,
    verify: Verify,
    address: PinnedAddress,
    guarded?: Plan,
  ) {
    if (guarded && step.op === "press") {
      const select =
        !this.#held && tabs(step) && (await node.evaluate((el) => el instanceof HTMLSelectElement));
      if (!select) {
        const confirm = await verify();
        await this.#ensureHeld(step, guarded);
        return this.press(step, confirm);
      }
    }
    if (step.op === "fill" && !guarded && (await validateInput(node, step.value ?? "")) === "segments")
      return fillSegments(node, step.value ?? "", address, {
        focus: async (t) => (await this.#focus(t, verify, "segment")).confirm,
        type: (ch) => this.#refs.page.keyboard.type(ch),
        send: () => this.send(),
        time: this.#clock,
      });
    const native = step.op === "press" || !guarded;
    const target = await observe(node, address, native, this.#clock);
    this.#recipient = target;
    try {
      if (step.op === "press") {
        const { confirm } = await this.#focus(target, verify);
        await this.#native(step, target);
        confirm?.(target.matches);
      } else await this.#fill(step, target, verify, !!guarded);
      if (this.#recipient !== target) throw new UiError(moved);
      this.#hold(tabs(step) ? undefined : { ...target, verify });
    } finally {
      if (this.#recipient === target && this.#held?.node !== node) target.stop();
      this.#recipient = undefined;
    }
  }
  async #fill(step: Step, target: Recipient, verify: Verify, guarded: boolean) {
    const value = step.value ?? "";
    if (guarded) {
      const confirm = await verify();
      await target.active(true);
      this.send("waiting");
      await target.guarded(value, this.#limit, step.dialog ? () => this.send() : undefined);
      confirm?.(value);
    } else {
      const kind = await validateInput(target.node, value);
      const { confirm, segmented } = await this.#focus(target, verify, kind);
      if (kind === "direct") {
        this.send();
        await target.assign(value);
      } else if (kind === "segment" || segmented)
        await typeSegmented(
          target,
          value,
          (ch) => this.#refs.page.keyboard.type(ch),
          () => this.send(),
        );
      else await this.#native(step, target);
      confirm?.(value);
    }
    if (this.#recipient === target) await this.edits.remember(target.node, value);
  }
  async #checkIdentity(node: ElementHandle, name: string) {
    const raw = this.#records.refs.get(name);
    if (!raw || !(await same(this.#refs.page.getByRef(raw), node))) throw new UiError(moved);
  }
  async #native(step: Step, target: Recipient) {
    const text = step.op === "fill",
      value = step.value ?? "";
    const keyboard = this.#refs.page.keyboard;
    await target.deliver(text, () => {
      this.send();
      return text && value ? keyboard.insertText(value) : keyboard.press(text ? "Delete" : value);
    });
  }
  async press(step: Step, confirm?: ReturnType<Refs["edit"]>) {
    if (!this.#held) throw new UiError(moved);
    await this.#native(step, this.#held);
    confirm?.(this.#held.matches);
    if (tabs(step)) this.#hold();
  }
  async close() {
    this.end();
    await this.edits.reset();
  }
}
