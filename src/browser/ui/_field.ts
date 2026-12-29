import { setTimeout as wait } from "node:timers/promises";
import type { Frame, JSHandle, Locator, Page } from "playwright-core";
import * as v from "valibot";
import { fieldState } from "../../core/models.ts";
import { pin, sampleRaf } from "./_editProbes.ts";
import { bounded } from "./_script.ts";
import { type Config, type Options, UiError } from "./_types.ts";

type Rule = NonNullable<Config["field_state"]>;
type State = Omit<v.InferOutput<typeof fieldState>, "group_start">;
type Live = { field: Element; valid: () => boolean; sample: () => State | null; close: () => void };
type Pinned = { rule: Rule; frame: Frame; handle: JSHandle<Live | null> };
async function unique(page: Page, rule: Rule) {
  const url = new URL(page.url());
  if (url.pathname !== rule.route || url.search || url.hash) return;
  let match: Frame | undefined;
  for (const frame of page.frames()) {
    const parsed = URL.parse(frame.url());
    if (parsed?.protocol.startsWith("http") && parsed.origin !== rule.frame_origin) continue;
    if ((await frame.evaluate("self.origin")) !== rule.frame_origin) continue;
    const count = await frame.getByTestId(rule.group).count();
    if (!count) continue;
    if (match || count !== 1) return;
    match = frame;
  }
  return match;
}
async function capture(page: Page, rule: Rule) {
  const frame = await unique(page, rule);
  if (!frame) return;
  const probe = (await frame.evaluateHandle(`(${pin})`)) as JSHandle<(rule: Rule) => Live | null>;
  try {
    const handle = await probe.evaluateHandle((fn, rule) => fn(rule), rule);
    return { frame, rule, handle };
  } finally {
    await probe.dispose();
  }
}
async function dispose(item?: Pinned) {
  if (!item) return;
  await item.handle.evaluate((p) => p?.close()).catch(() => {});
  await item.handle.dispose().catch(() => {});
}
async function valid(item: Pinned) {
  const { frame, rule, handle } = item;
  return (await unique(frame.page(), rule)) === frame && (await handle.evaluate((p) => !!p?.valid()));
}
async function observe(item: Pinned, element: Locator) {
  if (!(await valid(item))) return;
  const { handle, frame } = item;
  const first = await element.evaluate((el, p) => (p?.field === el ? p.sample() : null), handle, {
    timeout: 500,
  });
  if (!first) return;
  let result = first;
  if (first.group_end !== "unknown") {
    await wait(2000);
    const sample = (await frame.evaluateHandle(`(${sampleRaf})`)) as JSHandle<
      (pin: Live | null) => Promise<State | null>
    >;
    try {
      const last = await handle.evaluate((p, fn) => fn(p), sample);
      if (!last || !(await valid(item))) return;
      result = last;
    } finally {
      await sample.dispose();
    }
  }
  return v.parse(fieldState, { ...result, group_start: first.group_end });
}
const unavailable = "Field state unavailable. Check the private rule and fresh Ref.";
async function matches(pin: Pinned, element: Locator) {
  return (await valid(pin)) && element.evaluate((el, p) => p?.field === el, pin.handle, { timeout: 500 });
}
export class Field {
  #current?: Pinned;
  readonly #options: Options;
  constructor(options: Options) {
    this.#options = options;
  }
  async snapshot(page: Page, read: () => Promise<string>, fresh: boolean) {
    const rule = this.#options.config().field_state;
    let next = this.#current;
    if (fresh && rule) {
      const task = capture(page, rule);
      try {
        next = await bounded(1000, task);
      } catch {
        next = undefined;
        void task.then(dispose).catch(() => {});
      }
    } else if (fresh) next = undefined;
    try {
      const text = await read();
      if (next !== this.#current) await this.close();
      this.#current = next;
      if (next && !(await bounded(1000, valid(next)).catch(() => false))) await this.close();
      return text;
    } catch (error) {
      if (next !== this.#current) await dispose(next);
      throw error;
    }
  }
  #same(pin: Pinned) {
    return (
      pin === this.#current && JSON.stringify(pin.rule) === JSON.stringify(this.#options.config().field_state)
    );
  }
  async precheck(element: Locator) {
    const pin = this.#current;
    if (!pin || !this.#same(pin) || !(await bounded(1000, matches(pin, element)).catch(() => false)))
      throw new UiError(unavailable);
  }
  async check(element: Locator) {
    const pin = this.#current;
    await this.#options.check();
    if (pin && this.#same(pin)) {
      const field_state = await bounded(3000, observe(pin, element)).catch(() => null);
      await this.#options.check();
      if (field_state && this.#same(pin)) return { field_state };
    }
    await this.close();
    throw new UiError(unavailable);
  }
  async close() {
    const prior = this.#current;
    this.#current = undefined;
    await dispose(prior);
  }
}
