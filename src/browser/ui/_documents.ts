import type { Frame, JSHandle, Page } from "playwright-core";
import { bounded } from "../_timeout.ts";
export class Documents {
  readonly #handles = new Map<Frame, JSHandle>();
  readonly #pending = new Set<Frame>();
  readonly #page: Page;
  readonly #replaced: (frame: Frame) => void;
  constructor(page: Page, replaced: (frame: Frame) => void) {
    this.#page = page;
    this.#replaced = replaced;
    page.on("framenavigated", this.#navigate);
    page.on("framedetached", this.#drop);
  }
  #navigation = 0;
  get navigation() {
    return this.#navigation;
  }
  #navigate = (frame: Frame) => {
    this.#navigation++;
    this.#pending.add(frame);
  };
  #drop = (frame: Frame) => {
    this.#pending.delete(frame);
    const doc = this.#handles.get(frame);
    this.#handles.delete(frame);
    void doc?.dispose().catch(() => {});
    this.#replaced(frame);
  };
  async watch() {
    const open = async (frame: Frame) => {
      const handle = await bounded(frame.evaluateHandle("document"), 1000).catch(() => undefined);
      if (handle) this.#handles.set(frame, handle);
    };
    await Promise.all(
      this.#page.frames().map((frame) => (this.#handles.has(frame) ? undefined : open(frame))),
    );
  }
  async check() {
    for (const frame of [...this.#pending]) {
      this.#pending.delete(frame);
      const handle = this.#handles.get(frame);
      if (!(await handle?.evaluate((doc) => doc === document).catch(() => false))) this.#drop(frame);
    }
  }
  async close() {
    this.#page.off("framenavigated", this.#navigate);
    this.#page.off("framedetached", this.#drop);
    await Promise.all([...this.#handles.values()].map((h) => h.dispose().catch(() => {})));
    this.#handles.clear();
  }
}
