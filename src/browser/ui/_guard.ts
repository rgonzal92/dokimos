import type { JourneyStep } from "../../core/journey.ts";
import { interaction } from "../../core/operations.ts";
import { placed } from "../_frames.ts";
import type { Step } from "../types.ts";
import { area } from "./_area.ts";
import type { Control, Controls } from "./_control.ts";
import { verifyLearning } from "./_learn.ts";
import { key, NotShown, Records } from "./_records.ts";
import { pinAddress, type Refs, ref } from "./_snapshot.ts";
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
const alone = (step: Step) => step.op === "press" && !step.target;
function remaining(end: number) {
  const ms = Math.ceil(end - performance.now());
  if (ms <= 0) throw new UiError("Control not ready. Take a fresh Snapshot.");
  return ms;
}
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
type Progress = { entered: boolean; held?: Plan; before?: Plan };
function focused(step: Step, now: Plan, at: Progress) {
  if (["hover", "check", "wait"].includes(step.op) || (alone(step) && !tabs(step))) return at.held;
  if (step.op === "press" && at.held && now.name && now.name !== at.held.name)
    throw new UiError("A key would move to a different control. Take a fresh Snapshot first.");
  return step.op === "fill" || (step.op === "press" && !tabs(step)) ? now : undefined;
}
function advance(step: Step, found: string, at: Progress, records: Records, locked: boolean) {
  let plan: Plan = { name: found, raw: records.refs.get(found) ?? "", step };
  if (changes(step)) {
    if (alone(step)) {
      const single = at.held?.step.op === "fill" && at.held.step.value?.length === 1;
      if ((at.entered && !locked && !at.held) || (single && step.value?.length === 1))
        throw new UiError("The page may move the focus. Give this key a target.");
      plan = at.held ?? plan;
    }
    const option =
      at.before?.name.startsWith("combobox:") &&
      plan.name.startsWith("option:") &&
      !records.refs.has(plan.name);
    if (at.entered && !option) {
      try {
        records.require(plan.name, !!step.target && plan.raw === at.held?.raw);
      } catch (error) {
        if (!(error instanceof NotShown && deferred(step))) throw error;
      }
    }
    at.before = plan;
  }
  at.held = focused(step, plan, at);
  at.entered ||= enters(step);
  return plan;
}

import { setTimeout as wait } from "node:timers/promises";
import type { ElementHandle, JSHandle, Locator } from "playwright-core";
import { checkInput, choose, Edits, retained } from "./_edit.ts";
import { focused as focus } from "./_editProbes.ts";
import { pressed, reachable } from "./_probes.ts";
import { moved } from "./_records.ts";
import { read } from "./_script.ts";
import type { Options } from "./_types.ts";
export class Guard {
  readonly edits = new Edits();
  readonly #options: Options;
  readonly #limit: number;
  #held?: ElementHandle;
  #index = 0;
  readonly #refs: Refs;
  readonly #controls: Controls;
  #entered = false;
  #records = new Records();
  #plans: Plan[] = [];
  recheck?: (step: Step) => Promise<unknown>;
  sent = false;
  send(state: "waiting" | "start" = "start") {
    this.sent = true;
    this.#options.gesture?.(state);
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
          clearTimeout(pressTimer);
          this.#options.gesture?.("start");
        })
        .catch(() => {});
      await verify();
      pressTimer = setTimeout(() => stop.abort(), Math.min(250, remaining(end)));
      await node.click({ signal: stop.signal });
    } finally {
      clearTimeout(pressTimer);
      pressTimer = undefined;
      await press.evaluate((p) => p.stop()).catch(() => {});
      await press.dispose().catch(() => {});
    }
  }
  #withdraw() {
    this.sent = false;
    this.#options.gesture?.("withdrawn");
  }
  async #ready(node: ElementHandle, click: boolean, end: number) {
    await node.waitForElementState(click ? "enabled" : "visible", { timeout: remaining(end) });
    await node.waitForElementState("stable", { timeout: remaining(end) });
    await node.scrollIntoViewIfNeeded({ timeout: remaining(end) });
    for (let i = 0; !(await uncovered(node)); i++) {
      if (performance.now() >= end) throw new UiError("Another element covers this control.");
      const side = (["center", "end", "start"] as const)[i % 3] ?? "center";
      await node.evaluate((el, side) => {
        if (el instanceof Element) el.scrollIntoView({ block: side, inline: side, behavior: "instant" });
      }, side);
      await wait(50);
    }
  }
  constructor(refs: Refs, controls: Controls, options: Options, limit: number) {
    this.#options = options;
    this.#limit = limit;
    this.#refs = refs;
    this.#controls = controls;
  }
  reset(tree: import("./_tree.ts").Tree) {
    this.#entered = false;
    this.#records = new Records();
    this.#records.note(tree);
  }
  async #name(step: Step) {
    const target = step.target ?? "";
    const role = named(target);
    if (role) return key(role.role, role.name);
    if (ref.test(target)) return this.#records.byRef.get(target.split(":")[1] ?? "") ?? "";
    if (step.op === "eval") return "";
    try {
      const label = await this.#controls.label(step, 150);
      return label ? key(label.role, label.name) : "";
    } catch {
      return "";
    }
  }
  async plan(steps: Step[]) {
    this.end();
    if (!this.#entered && !steps.some(enters)) return;
    this.#records.note(await this.#refs.read());
    const at: Progress = { entered: this.#entered };
    let visited = false;
    for (const step of steps) {
      visited ||= ["goto", "back", "reload"].includes(step.op);
      if (visited && !at.entered) break;
      const label = visited || !changes(step) || alone(step) ? "" : await this.#name(step);
      this.#plans.push(advance(step, label, at, this.#records, this.#entered));
    }
    await this.#pin();
  }
  async #pin() {
    let entered = this.#entered;
    for (const plan of this.#plans) {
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
    for (const { node } of this.#plans) if (node && node !== this.#held) void node.dispose().catch(() => {});
    this.#plans = [];
    this.#index = 0;
  }
  #hold(node?: ElementHandle) {
    if (this.#held && node !== this.#held) void this.#held.dispose().catch(() => {});
    this.#held = node;
  }
  async #ensureHeld() {
    if (!this.#held || !(await read(this.#held, focus).catch(() => false)))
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
    if (alone(step)) await this.#ensureHeld();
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
    if (alone(step) && this.#held) await this.#ensureHeld();
    this.#entered ||= enters(step);
    return guarded ? plan : undefined;
  }
  #after(step: Step, node: ElementHandle) {
    if ((step.op === "fill" || step.op === "press") && !tabs(step)) this.#hold(node);
    else if (step.op !== "hover") this.#hold();
  }
  async #gate(step: Step, item: Control, node: ElementHandle<Element>, guarded?: Plan) {
    const address = await pinAddress(node);
    const scope = item.anchor?.area ?? (await area(node));
    const checkLabel = await this.#controls.pinLabel(step, item);
    return async () => {
      await this.#options.check();
      await this.recheck?.(step);
      const checked = await this.#refs.validate([step]);
      if (guarded) {
        this.#records.note(checked?.tree ?? (await this.#refs.read()));
        this.#records.require(guarded.name);
        await this.#checkIdentity(step, node, guarded);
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
  }
  async #pointer(node: ElementHandle, click: boolean, verify: () => Promise<unknown>) {
    const end = performance.now() + this.#limit;
    await this.#ready(node, click, end);
    await verify();
    const timeout = Math.min(250, remaining(end));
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
      const verify = await this.#gate(step, item, node, guarded);
      if (journey) await this.#controls.record(journey, step, node, item.anchor);
      await this.#options.check();
      const value = step.value ?? "";
      if (step.op === "fill" && !guarded) {
        await node.waitForElementState("visible", { timeout: this.#limit });
        await node.waitForElementState("editable", { timeout: this.#limit });
      }
      if (step.op === "click" || step.op === "hover") await this.#pointer(node, step.op === "click", verify);
      else if (step.op === "select")
        await choose(node, value, this.#limit, verify, (active) => (active ? this.send() : this.#withdraw()));
      else {
        const confirm = await verify();
        this.send();
        if (step.op === "fill") {
          await this.edits.fill(node, value, !!guarded, this.#limit);
          confirm?.(value);
        } else if (step.op === "press") await node.press(value);
      }
      this.#after(step, node);
    } finally {
      if (node !== this.#held) await node.dispose().catch(() => {});
    }
  }
  async #checkIdentity(step: Step, node: ElementHandle, plan: Plan) {
    const raw = this.#records.refs.get(plan.name);
    if (!raw || !(await same(this.#refs.page.getByRef(raw), node))) throw new UiError(moved);
    if (
      step.op === "press" &&
      !(await read(node, focus)) &&
      !(tabs(step) && (await node.evaluate((el) => el instanceof HTMLSelectElement)))
    )
      throw new UiError("The last field lost focus. Take a fresh Snapshot before pressing a key.");
  }
  async press(step: Step) {
    if (tabs(step)) this.#hold();
    this.send();
    await this.#refs.page.keyboard.press(step.value ?? "");
  }
  async close() {
    this.end();
    this.#hold();
    await this.edits.reset();
  }
}
