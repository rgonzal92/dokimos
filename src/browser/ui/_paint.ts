import { isDeepStrictEqual } from "node:util";
import type { ElementHandle, Locator, Page } from "playwright-core";
import type { Box } from "../_mask.ts";
import type { Step } from "../types.ts";
import { pathOf, textFits, visible } from "./_probes.ts";
import { bounded, read } from "./_script.ts";
import type { Refs } from "./_snapshot.ts";

const paint = visible.replace("TEXT_FITS", textFits);
async function complete(page: Page, n: number) {
  const cdp = await page.context().newCDPSession(page);
  try {
    await cdp.send("DOM.enable");
    const { resultCount } = await cdp.send("DOM.performSearch", { query: ":is(*)" });
    return resultCount === n;
  } finally {
    await cdp.detach();
  }
}
async function uncovered(page: Page, node: ElementHandle) {
  const box = await node.boundingBox();
  const path = await read<number[]>(node, pathOf);
  if (!box || !path.length || path.length > 128) return false;
  const x = box.x + box.width / 2,
    y = box.y + box.height / 2,
    dx = Math.max(0, box.width / 2 - 2),
    dy = Math.max(0, box.height / 2 - 2);
  const cdp = await page.context().newCDPSession(page);
  try {
    const hits = new Set<number>();
    for (const [a, b] of [
      [x, y],
      [x - dx, y],
      [x + dx, y],
      [x, y - dy],
      [x, y + dy],
    ] as const) {
      const hit = await cdp.send("DOM.getNodeForLocation", {
        x: Math.trunc(a),
        y: Math.trunc(b),
        ignorePointerEventsNone: true,
      });
      hits.add(hit.backendNodeId);
    }
    if (hits.size !== 1) return false;
    const { object } = await cdp.send("DOM.resolveNode", { backendNodeId: [...hits][0] });
    const { result } = await cdp.send("Runtime.callFunctionOn", {
      objectId: object.objectId,
      functionDeclaration: `function(){return (${pathOf})(this)}`,
      returnByValue: true,
    });
    return isDeepStrictEqual(result.value, path);
  } finally {
    await cdp.detach();
  }
}
async function shown(node: ElementHandle, text: boolean) {
  let frame = await node.ownerFrame();
  for (let hops = 0; hops < 8 && frame?.parentFrame(); hops++) frame = frame.parentFrame();
  if (!frame || frame.parentFrame()) return false;
  const result = await read<boolean | "fractional" | { elements: number }>(node, paint, text);
  if (typeof result === "object") return complete(frame.page(), result.elements);
  if (result === "fractional") return uncovered(frame.page(), node);
  return result === true;
}
export class Checkpoint {
  #target?: { element: Locator; node: ElementHandle; text: boolean; shown: boolean };
  async reveal(refs: Refs, element: Locator, step: Step) {
    const node = await element.elementHandle();
    const text = !!step.value?.startsWith("text=");
    this.#target = { element, node, text, shown: false };
    if (!(await bounded(1000, shown(node, false)))) {
      await refs.reveal(node);
      await refs.validate([step]);
    }
    this.#target.shown = await bounded(1000, shown(node, text)).catch(() => false);
  }
  async verified() {
    if (!this.#target) return true;
    const { shown: before, node, element, text } = this.#target;
    return (
      before &&
      (await bounded(1000, shown(node, text)).catch(() => false)) &&
      (await element.evaluate((e, old) => e === old, node, { timeout: 500 }).catch(() => false))
    );
  }
  async under(boxes: Box[]) {
    const box = await this.#target?.node.boundingBox();
    if (!box) return false;
    let covered = 0;
    for (let i = 0; i < 100; i++) {
      const x = box.x + (box.width * ((i % 10) + 0.5)) / 10,
        y = box.y + (box.height * (Math.floor(i / 10) + 0.5)) / 10;
      if (boxes.some((b) => b.left <= x && x <= b.right && b.top <= y && y <= b.bottom)) covered++;
    }
    return covered >= 90;
  }
  async clear() {
    const target = this.#target;
    this.#target = undefined;
    await target?.node.dispose().catch(() => {});
  }
}
