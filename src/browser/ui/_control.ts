import { hash } from "node:crypto";
import type { ElementHandle, FrameLocator, Locator, Page } from "playwright-core";
import { requireApproval } from "../../core/files.ts";
import { captureStep, type JourneyStep, safeLabel } from "../../core/journey.ts";
import type { Locator as Saved } from "../../core/models.ts";
import { observedPrefix } from "../../core/operations.ts";
import { fence, mask, sourceLocator } from "../../core/sanitize.ts";
import * as nav from "../../store/navigation.ts";
import { pageAddress } from "../_capture.ts";
import type { MapDb as Database, Step } from "../types.ts";
import { area, dialogOpen, verifyArea } from "./_area.ts";
import { framePath, ownerChain } from "./_frame-path.ts";
import { attributes, learn, rows } from "./_learn.ts";
import { type Refs, ref } from "./_snapshot.ts";
import type { Tree } from "./_tree.ts";
import { type Config, type Options, type StepObservation, UiError } from "./_types.ts";
import { absent, identity, named } from "./_validate.ts";

type Root = Page | FrameLocator | Locator;
type Role = Parameters<Locator["getByRole"]>[0];
export const fields = "input,textarea,select,option,[contenteditable],[role=textbox],[role=spinbutton]";
const key = (route: string | null, target: string) => JSON.stringify([route, target]);
const numbered = /^[0-9]+\s+/;
const owner =
  "xpath=ancestor-or-self::*[self::button or self::a or self::input or self::select or self::textarea or @role][1]";
type Detail = { role: string; name: string };
export type Located = {
  element: Locator;
  cached: Saved | null;
  chain: string | null;
  info?: Detail;
  exact?: boolean;
};
export type Control = {
  exact?: boolean;
  element: Locator;
  anchor: Saved | null;
  cached: Saved | null;
  frame?: [number, string];
  save?: ReturnType<typeof nav.rememberControl>;
  key?: string;
};

function inFrame(page: Page, chain: string) {
  let root: Page | FrameLocator = page;
  if (chain) for (const selector of chain.split(" >> ")) root = root.frameLocator(selector);
  return root;
}
async function labelled(root: Root, label: Locator, value: string) {
  const field = root.getByLabel(value, { exact: true });
  if ((await label.count()) !== 1 || (await field.count()) !== 1) return label;
  const node = await field.elementHandle({ timeout: 150 });
  try {
    const linked = await label.evaluate((el, node) => el.closest("label")?.control === node, node, {
      timeout: 150,
    });
    return linked ? field : label;
  } finally {
    await node.dispose();
  }
}
async function explicit(root: Root, target: string, step: Step) {
  const value = target.slice(target.indexOf(":") + 1);
  if (target.startsWith("css:")) return root.locator(value);
  if (target.startsWith("testid:")) return root.getByTestId(value);
  const role = named(target);
  const el = role
    ? root.getByRole(role.role, { name: role.name, exact: true })
    : root.getByText(value, { exact: true });
  if (step.op === "fill" && !role) return labelled(root, el, value);
  if (step.op !== "check") return el;
  const qualified = `:is(${fields})`;
  const allowed = role
    ? ",:is(input:not([type=submit],[type=button],[type=reset]),textarea,select,[aria-label])"
    : "";
  const safe = `:is(:not(${qualified}):not(:has(${qualified}))${allowed}):not(${qualified} *)`;
  if (absent(step)) {
    const excluded = role
      ? root.getByRole(role.role).and(root.locator(`:not(${safe})`))
      : root.locator(
          "textarea,select,[contenteditable],[role=textbox],[role=spinbutton],input:is([type=submit],[type=button],[type=reset])",
        );
    if (await excluded.count())
      throw new UiError("Use a test ID or simple CSS to check absence around private fields.");
  }
  return el.and(root.locator(safe));
}

async function candidates(root: Root, cached: Saved, step: Step) {
  const { aria_role: role, aria_name: name, test_id: test, stable_selector: selector } = cached;
  const all: Locator[] = [];
  let label: Locator | undefined;
  if (test) all.push(root.getByTestId(test));
  if (role && name) {
    if (step.op === "click" && role === "button" && numbered.test(name)) {
      const tail = name.replace(numbered, "").replace(/[.*+?^$()|[\]{}\\]/g, "\\$&");
      label = root.getByRole("button", { name: new RegExp(`${numbered.source + tail}$`) });
    } else label = await explicit(root, `role:${role}:${name}`, step);
    all.push(label);
  } else if (role) all.push(root.getByRole(role as Role));
  else if (name) all.push(root.getByLabel(name, { exact: true }));
  if (selector) {
    if (selector.startsWith("text:")) all.push(await explicit(root, selector, step));
    else if (selector.startsWith("label:")) all.push(root.getByLabel(selector.slice(6), { exact: true }));
    else all.push(root.locator(selector));
  }
  if (!all.length) throw new UiError("Missing saved identity.");
  return { all, label, exact: all.reduce((a, b) => a.and(b)) };
}
async function cacheHit(page: Page, db: Database, root: Root, cached: Saved, step: Step, planning: boolean) {
  const { all, label, exact } = await candidates(root, cached, step);
  const matches = await exact.count();
  const any = all.reduce((a, b) => a.or(b));
  if (matches > 1 && !step.value?.startsWith("count="))
    throw new UiError("Ambiguous control. Take a new snapshot.");
  if (cached.area) {
    if (matches > 100) throw new UiError("Too many matches to verify the area.");
    for (let i = 0; i < matches; i++) await verifyArea(exact.nth(i), cached.area);
  }
  if (step.op === "check") {
    if (!matches && absent(step) && (await any.count())) throw new UiError("Cannot verify saved identity.");
    return { element: exact, exact: true };
  }

  if (matches || step.op === "wait" || !label || all.length === 1 || nav.isSource(db, cached))
    return { element: exact, exact: true };
  await any.first().waitFor({ state: "attached" });
  if (!cached.area && (await dialogOpen(page)))
    throw new UiError("Cannot repair without a saved area while a dialog is open.");
  return repair(db, cached, planning, all, label);
}
async function repair(db: Database, cached: Saved, planning: boolean, all: Locator[], label: Locator) {
  const stable: Locator[] = [];
  for (const item of all) if (item !== label && (await item.count())) stable.push(item);
  const element = stable.reduce((a, b) => a.and(b), label);
  const size = await element.count();
  if (cached.area && !size)
    for (const candidate of stable) {
      if ((await candidate.count()) !== 1) throw new UiError("Ambiguous control. Take a new snapshot.");
      await verifyArea(candidate, cached.area);
    }
  if (stable.length && !size) {
    if (!planning) nav.markRegressed(db, cached);
    throw new UiError("Cannot verify saved role and accessible name.");
  }
  if (!stable.length || !nav.canRepair(db, cached)) throw new UiError("Cannot verify saved identity.");
  if (size !== 1) throw new UiError("Ambiguous control. Take a new snapshot.");
  return { element, exact: all.length === stable.length + 1 };
}
async function describe(page: Page, element: Locator, timeout = 500) {
  try {
    const tree = (await element.ariaSnapshotJSON({ mode: "ai", timeout })) as Tree;
    const item = tree[0];
    if (tree.length === 1 && item && typeof item !== "string")
      return { role: item.role, name: item.name ?? "", raw: item.ref ?? "" };
  } finally {
    await page.ariaSnapshotJSON({ mode: "ai" });
  }
}
function safeDetail(data: Detail) {
  return { role: data.role, name: identity(data.name) ? data.name : "" };
}
async function verifies(page: Page, node: ElementHandle, saved: Saved, value?: string) {
  const root = inFrame(page, saved.frame_chain);
  const { test_id, aria_role, aria_name, stable_selector } = saved;
  const candidate = test_id
    ? root.getByTestId(test_id)
    : aria_role && aria_name
      ? root.getByRole(aria_role as Role, { name: aria_name, exact: true })
      : root.locator(stable_selector ?? "");
  return candidate.evaluate(
    (el, { held, value }) => {
      if (el !== held || !el.isConnected) return false;
      if (value === "expanded" && el.matches("summary,[popovertarget]")) return false;
      if (value === "expanded" || value === "pressed")
        return ["true", "false"].includes(el.getAttribute(`aria-${value}`) ?? "");
      if (value === "checked" || value === "unchecked")
        return el.matches("input[type=checkbox],input[type=radio],[aria-checked]");
      return true;
    },
    { held: node, value },
    { timeout: 500 },
  );
}

export class Controls {
  readonly #page: Page;
  readonly #refs: Refs;
  readonly #db: Database;
  readonly #cfg: Config;
  readonly #options: Options;
  readonly #pending = new Map<string, Saved>();
  readonly #steps: () => Step[];
  constructor(refs: Refs, db: Database, cfg: Config, options: Options, steps: () => Step[]) {
    this.#steps = steps;
    this.#refs = refs;
    this.#db = db;
    this.#cfg = cfg;
    this.#options = options;
    this.#page = refs.page;
  }
  location() {
    return nav.visit(this.#db, pageAddress(this.#cfg, this.#page));
  }
  intents() {
    return nav.intentNames(this.#db, this.location()[1]);
  }
  async #chain(id: number, step: Step, cached: Saved | null) {
    if (cached && (cached.frame_chain || !nav.isSource(this.#db, cached))) return cached.frame_chain;
    const chain = nav.pageFrame(this.#db, id);
    if (!chain) return "";
    let root: Page | FrameLocator = this.#page;
    const target = step.target ?? "";
    const main = !cached && (await (await explicit(root, target, step)).count());
    for (const css of chain.split(" >> ")) {
      const child: FrameLocator = root.frameLocator(css);
      let conflict: Locator | undefined;
      if (cached) conflict = (await candidates(root, cached, step)).exact;
      else if (main || root !== this.#page) conflict = await explicit(main ? child : root, target, step);
      if (conflict && (await conflict.count()))
        throw new UiError("Ambiguous control in page and frame. Use a Snapshot Ref or scope.");
      root = child;
    }
    if (step.op === "check" && !main && "owner" in root && !(await root.owner().isVisible()))
      throw new UiError("UI check frame unavailable. Verify readiness.");
    return main ? "" : chain;
  }
  async resolve(step: Step, planning = false, location?: ReturnType<Controls["location"]>): Promise<Located> {
    const target = step.target ?? "";
    const item = this.#refs.resolve(target, absent(step));
    if (item) {
      const { element, token } = item;
      const chain = token.raw.startsWith("f") && step.op !== "check" ? await ownerChain(element) : "";
      return { element, info: token, cached: null, chain };
    }
    const [route, id] = location ?? this.location();
    const cached =
      !target.includes(":") && !step.scope && route
        ? (this.#pending.get(key(route, target)) ?? nav.getLocator(this.#db, id, target))
        : null;
    if (!target.includes(":") && !cached)
      throw new UiError("Unknown intent. Take a snapshot or use a selector.");
    const chain = step.scope ? "" : await this.#chain(id, step, cached ?? null);
    const root = step.scope ? await this.#refs.search(step.scope) : inFrame(this.#page, chain);
    if (cached)
      return { ...(await cacheHit(this.#page, this.#db, root, cached, step, planning)), cached, chain };
    const element = await explicit(root, target, step);
    const owner = step.scope && step.op !== "check" && !planning ? await ownerChain(element) : chain;
    return { element, cached: null, chain: owner, info: step.save_as ? named(target) : undefined };
  }
  async nonWriting(step: Step) {
    const { element } = await this.resolve(step, true);
    return element.evaluate(
      (el) => {
        if (el.closest("form,a,[contenteditable],[form],[formaction],[onclick]")) return false;
        if (el instanceof HTMLButtonElement) return !el.form && el.type !== "reset";
        if (el instanceof HTMLInputElement) return !el.form && el.type === "search";
        return el instanceof HTMLSelectElement && !el.form;
      },
      undefined,
      { timeout: 500 },
    );
  }
  async inspect(step: Step) {
    const { element, info } = await this.resolve(step, true);
    if ((await element.count()) !== 1 || !(await element.isVisible()))
      throw new UiError("Expected one visible control.");
    const { testid, selector } = await element.evaluate(attributes, rows);
    const detail = info ?? (await describe(this.#page, element));
    return {
      main: (await ownerChain(element)) === "",
      ...safeDetail(detail ?? { role: "", name: "" }),
      testid: identity(testid) ? testid : "",
      selector: identity(selector) ? selector : "",
    };
  }
  async label(step: Step, limit: number) {
    const { element } = await this.resolve(step, true);
    return describe(this.#page, element.locator(owner), limit);
  }
  async pinLabel(step: Step, { element, cached }: Control) {
    const target = step.target ?? "";
    if (named(target) || ref.test(target) || (cached?.aria_role && cached.aria_name)) return;
    const parent = element.locator(owner);
    const label = (await parent.count()) === 1 ? parent : element;
    const before = await describe(this.#page, label);
    if (!before) return;
    return async () => {
      const current = await describe(this.#page, label);
      if (current?.role !== before.role || current.name !== before.name)
        throw new UiError("Control changed. Take a fresh Snapshot.");
    };
  }
  async control(step: Step): Promise<Control> {
    const location = this.location();
    const item = await this.#prepare(step, location);
    await this.#area(step, item, location[0]);
    if (item.anchor || item.frame)
      item.save = nav.rememberControl(
        this.#db,
        location,
        item,
        item.key ? this.#pending.get(item.key) : undefined,
      );
    return item;
  }
  async #area(step: Step, item: Control, route: string | null) {
    if (!item.anchor) return;
    const found = await area(item.element);
    if (!found && item.cached && !item.cached.area && item.exact) {
      item.anchor = null;
      item.frame = undefined;
      return;
    }
    if (!found || (item.cached?.area && item.cached.area !== found)) {
      if (item.cached || step.save_as)
        throw new UiError("Cannot verify this area. Use a fresh Snapshot Ref.");
      item.anchor = null;
    } else {
      item.anchor.area = found;
      item.key = key(route, item.anchor.intent);
      if (!nav.canSave(this.#db, item.anchor, item.cached, this.#pending.get(item.key))) {
        if (step.save_as || item.cached)
          throw new UiError("Saved control conflicts with this area or identity. Use another name.");
        item.anchor = null;
      }
    }
  }
  async #prepare(step: Step, location: ReturnType<Controls["location"]>): Promise<Control> {
    const { element, chain, cached, info, exact } = await this.resolve(step, false, location);
    const [route, id, url] = location;
    if (url !== pageAddress(this.#cfg, this.#page)) throw new UiError("Page changed. Take a fresh Snapshot.");
    const frame: [number, string] | undefined = chain && route && identity(chain) ? [id, chain] : undefined;
    const missing = () => {
      if (cached || step.save_as)
        throw new UiError("Cannot save or reuse this control. Use a fresh Snapshot Ref.");
      return { element, cached, anchor: null, frame };
    };
    const learning = info && ["click", "fill", "select"].includes(step.op);
    if (chain == null || !route || !(cached || step.save_as || learning)) return missing();
    const actual = await element.evaluate(attributes, rows);
    if (actual.row) return missing();
    const chosen = cached?.intent ?? step.save_as;
    const configured = this.#options
      .config()
      .counted_controls.some((r) => r.route === route && r.intent === chosen);
    const role = cached?.aria_role ?? info?.role ?? "";
    const name = cached?.aria_name ?? info?.name ?? "";
    const counted = configured || actual.counted || (role === "button" && numbered.test(name));
    if (!counted && cached && exact)
      return { ...(await this.#reuse(element, cached, chain, frame)), exact: true };
    const anchor = learn(id, chain, actual, role, name, chosen);
    if (!anchor || (counted && !chosen)) return missing();
    if (counted) {
      if (!anchor.area) anchor.area = (await area(element)) ?? undefined;
      const structural = !actual.row && (!!anchor.test_id || (!!anchor.area && !!anchor.stable_selector));
      if (step.op !== "click" || !route || !(configured || structural))
        throw new UiError("Counted reuse requires a configured button and stable ID.");
      return { ...(await this.#approve(element, anchor, route, structural)), cached, frame };
    }
    return { element, cached, anchor, frame };
  }
  async #reuse(element: Locator, cached: Saved, chain: string, frame?: [number, string]): Promise<Control> {
    const anchor = { ...cached, frame_chain: chain };
    if ((cached.aria_role && cached.aria_name) || !(chain || nav.isSource(this.#db, cached)))
      return { element, cached, anchor, frame };
    const detail = await describe(this.#page, element);
    if (!detail?.role || !detail.name || !identity(detail.name))
      throw new UiError("Cannot verify role and accessible name. Use a fresh Snapshot Ref.");
    anchor.aria_role = detail.role;
    anchor.aria_name = detail.name;
    const label = inFrame(this.#page, chain).getByRole(detail.role as Role, {
      name: detail.name,
      exact: true,
    });
    return { element: element.and(label), cached, anchor, frame };
  }
  async #approve(element: Locator, anchor: Saved, route: string, structural = false) {
    if (!anchor.test_id && !anchor.stable_selector) throw new UiError("Counted reuse requires a stable ID.");
    const { protocol, host } = new URL(this.#page.url());
    const info = await describe(this.#page, element);
    if (info?.role !== "button" || !numbered.test(info.name) || !identity(info.name))
      throw new UiError("Cannot verify counted button.");
    const name = info.name.replace(numbered, "");
    if (anchor.aria_name && anchor.aria_name.replace(numbered, "") !== name)
      throw new UiError("Cannot verify button name.");
    const approved = { ...anchor, aria_role: "button", aria_name: info.name };
    const { exact } = await candidates(inFrame(this.#page, anchor.frame_chain), approved, {
      op: "wait",
      target: null,
    });
    if ((await exact.count()) !== 1) throw new UiError("Ambiguous counted button.");
    if (!structural) {
      try {
        requireApproval(
          [[protocol.slice(0, -1), host], route, { ...approved, page_id: 0, aria_name: name }],
          fence(`${route} / ${anchor.intent} (${info.name})`),
        );
      } catch (error) {
        if (error instanceof Error && /^(Use an owner-only|Personal approval required)/.test(error.message))
          throw new UiError(error.message);
        throw error;
      }
    }
    return { anchor: approved, element: exact };
  }
  async #observed(step: Step, node: ElementHandle<Element>, page: number) {
    const { row, counted, testid, selector } = await node.evaluate(attributes, rows);
    if (row || counted) return;
    const chain = await framePath(node);
    if (chain == null) return;
    const target = step.target ?? "";
    const label = named(target) ?? this.#refs.resolve(target)?.token;
    const css = selector || (/^css:\.[a-zA-Z_][\w-]*$/.test(target) ? target.slice(4) : "");
    const proposed = sourceLocator(testid, label?.role ?? "", label?.name ?? "", css, chain);
    if (!proposed || ![testid, label?.name, css, chain].every((s) => !s || safeLabel(s))) return;
    const found = await area(node);
    if (!found) return;
    const name = (item: Saved) =>
      observedPrefix + hash("sha256", JSON.stringify(item)).match(/.{4}/g)?.join("-");
    const old = name(proposed);
    const previous = nav.getLocator(this.#db, page, old);
    const located = { ...proposed, area: found };
    return {
      ...located,
      page_id: page,
      intent: previous && (!previous.area || previous.area === found) ? old : name(located),
    };
  }
  async recordWait(journey: JourneyStep[], step: Step, element: Locator, saved: Saved | null) {
    const node = await element.elementHandle({ timeout: 500 }).catch(() => null);
    if (!node) return;
    try {
      if (await node.isVisible().catch(() => false)) await this.record(journey, step, node, saved);
    } finally {
      await node.dispose().catch(() => {});
    }
  }
  async record(
    journey: JourneyStep[],
    step: Step,
    node: ElementHandle<Element>,
    saved: Saved | null,
    location?: ReturnType<Controls["location"]>,
  ) {
    try {
      const visit = location ?? this.location();
      const [route, page] = visit;
      if (!route || new URL(this.#page.url()).origin !== new URL(this.#cfg.app.base_url).origin) return;
      if (
        saved &&
        step.op === "check" &&
        !this.#pending.has(key(route, saved.intent)) &&
        (nav.isSource(this.#db, saved) || !nav.canRepair(this.#db, saved))
      )
        return;
      const anchor = saved ?? (await this.#observed(step, node, page));
      if (!anchor || anchor.page_id !== page) return;
      const entry = captureStep(step, route, anchor, this.#steps());
      if (!entry || !(await verifies(this.#page, node, anchor, entry.value))) return;
      if (!saved) {
        this.#evidence = () => {
          if (!nav.rememberEvidence(this.#db, visit, anchor)) journey.length = 0;
        };
      }
      journey.push(entry);
    } catch {
      return;
    }
  }
  #evidence: (() => void) | undefined;
  reset() {
    this.#evidence = undefined;
    this.#pending.clear();
  }
  stage(control: Control, index: number, journey?: JourneyStep[]) {
    if (!control.save) return {};
    if (control.anchor && control.key) this.#pending.set(control.key, control.anchor);
    return { commit: () => this.#commit(control, index, journey) };
  }
  pending(result: StepObservation): StepObservation {
    const save = this.#evidence;
    this.#evidence = undefined;
    if (!save) return result;
    return {
      ...result,
      commit: () => {
        save();
        return result.commit?.() ?? {};
      },
    };
  }
  #commit(control: Control, index: number, journey?: JourneyStep[]): StepObservation {
    if (control.key) this.#pending.delete(control.key);
    const [outcome, name] = control.save?.() ?? [];
    if (journey && control.anchor && (!outcome || outcome === "unknown")) journey.length = 0;
    if (!outcome || !name) return {};
    return { cache: [index, outcome, mask(name)], ...(outcome === "healed" ? { healed: mask(name) } : {}) };
  }
}
