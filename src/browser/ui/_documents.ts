import type { Frame, JSHandle, Page } from "playwright-core";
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
  #navigate = (frame: Frame) => {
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
    for (const frame of this.#page.frames()) {
      if (!this.#handles.has(frame)) this.#handles.set(frame, await frame.evaluateHandle("document"));
    }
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
