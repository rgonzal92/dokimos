import { isDeepStrictEqual } from "node:util";
import type { ElementHandle, Locator, Page } from "playwright-core";
import { placed } from "../_frames.ts";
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
function labels(el: Node) {
  const lines: Box[] = [];
  if (!(el instanceof Element)) throw new Error();
  const role =
    /(?:^|\s)(button|checkbox|combobox|link|menuitem(checkbox|radio)?|option|radio|searchbox|slider|spinbutton|switch|tab|textbox|treeitem)(?:\s|$)/i;
  if (!el.matches("button,a,summary,label,input,textarea,select,option") && !role.test(el.role ?? ""))
    return lines;
  if (el instanceof HTMLInputElement && ["button", "submit", "reset"].includes(el.type)) {
    const { left, top, right, bottom } = el.getBoundingClientRect();
    lines.push({ left, top, right, bottom });
  }
  const direct = (el as HTMLInputElement).labels ?? [],
    named = el.ariaLabelledByElements ?? [];
  if (direct.length + named.length > 20) throw new Error();
  const nodes: Node[] = [el, ...direct, ...named],
    range = document.createRange();
  const add = (node: Node) => {
    range.selectNodeContents(node);
    for (const { left, top, right, bottom } of range.getClientRects()) {
      if (lines.length >= 100) throw new Error();
      if (right > left && bottom > top) lines.push({ left, top, right, bottom });
    }
  };
  for (const node of nodes) {
    if (node.nodeType === Node.TEXT_NODE && node.textContent?.trim()) add(node);
    const root = (node instanceof Element && node.shadowRoot) || node;
    const parts = node instanceof HTMLSlotElement ? node.assignedNodes({ flatten: true }) : root.childNodes;
    if (nodes.length + parts.length > 1000) throw new Error();
    for (const part of parts) nodes.push(part);
  }
  return lines;
}
async function projectedLabels(node: ElementHandle) {
  const lines = await node.evaluate(labels);
  if (!lines.length) return lines;
  let frame = await node.ownerFrame();
  for (let hops = 0; hops < 8 && frame?.parentFrame(); hops++) {
    const { owner, flat, map } = await placed(frame);
    try {
      if (!flat) throw new Error();
      for (const line of lines) {
        ({ x: line.left, y: line.top } = map({ x: line.left, y: line.top }));
        ({ x: line.right, y: line.bottom } = map({ x: line.right, y: line.bottom }));
      }
    } finally {
      await owner.dispose();
    }
    frame = frame.parentFrame();
  }
  if (!frame || frame.parentFrame()) throw new Error();
  return lines;
}
type Target = { element: Locator; node: ElementHandle; text: boolean; shown: boolean };
export class Checkpoint {
  readonly #targets: Target[] = [];
  #lost = false;
  async track(element: Locator, node: ElementHandle | null, step: Step, refs?: Refs) {
    if (!node) {
      this.#lost = true;
      return;
    }
    const text = !!step.value?.startsWith("text=");
    this.#targets.push({ element, node, text, shown: false });
    if (refs && !(await bounded(1000, shown(node, false)))) {
      await refs.reveal(node);
      await refs.validate([step]);
    }
  }
  async before() {
    await Promise.all(
      this.#targets.map(async (target) => {
        target.shown = await this.#verify(target);
      }),
    );
  }
  async verified() {
    const after = await Promise.all(this.#targets.map(this.#verify));
    return !this.#lost && after.every((seen, i) => seen && this.#targets[i]?.shown);
  }
  async #verify({ node, element, text }: Target) {
    return (
      (await bounded(1000, shown(node, text)).catch(() => false)) &&
      (await element.evaluate((e, old) => e === old, node, { timeout: 500 }).catch(() => false))
    );
  }
  async under(boxes: Box[]) {
    if (!boxes.length) return false;
    return (
      await Promise.all(
        this.#targets.map(({ node }) => bounded(1000, this.#masked(node, boxes)).catch(() => true)),
      )
    ).some(Boolean);
  }
  async #masked(node: ElementHandle, boxes: Box[]) {
    const box = await node.boundingBox();
    if (!box) return true;
    let covered = 0;
    for (let i = 0; i < 100; i++) {
      const x = box.x + (box.width * ((i % 10) + 0.5)) / 10,
        y = box.y + (box.height * (Math.floor(i / 10) + 0.5)) / 10;
      if (boxes.some((b) => b.left <= x && x <= b.right && b.top <= y && y <= b.bottom)) covered++;
    }
    if (covered >= 90) return true;
    const lines = await projectedLabels(node);
    return lines.some((a) =>
      boxes.some((b) => b.left < a.right && b.right > a.left && b.top < a.bottom && b.bottom > a.top),
    );
  }
  async clear() {
    this.#lost = false;
    await Promise.all(this.#targets.splice(0).map(({ node }) => node.dispose().catch(() => {})));
  }
}
