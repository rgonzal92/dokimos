import type { ElementHandle, Frame, Locator, Page } from "playwright-core";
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
type Rect = { x: number; y: number; width: number; height: number };
function isWithin(target: number[], hit: unknown) {
  return Array.isArray(hit) && hit.length >= target.length && target.every((step, i) => hit[i] === step);
}
type Cdp = Awaited<ReturnType<ReturnType<Page["context"]>["newCDPSession"]>>;
type HitInfo = { path: number[]; transparentOverlay: boolean };
const hitDecl = `function(){const s=getComputedStyle(this);return {path:(${pathOf})(this),transparentOverlay:s.pointerEvents==='none'&&s.backgroundColor==='rgba(0, 0, 0, 0)'&&s.backgroundImage==='none'&&s.backdropFilter==='none'&&!this.textContent?.trim()}}`;
async function describeNodes(cdp: Cdp, ids: number[]) {
  const unique = [...new Set(ids)];
  const pairs = await Promise.all(
    unique.map(async (backendNodeId) => {
      const { object } = await cdp.send("DOM.resolveNode", { backendNodeId });
      const { result } = await cdp.send("Runtime.callFunctionOn", {
        objectId: object.objectId,
        functionDeclaration: hitDecl,
        returnByValue: true,
      });
      return [backendNodeId, result.value as HitInfo] as const;
    }),
  );
  return new Map(pairs);
}
async function locatePoints(cdp: Cdp, points: readonly (readonly [number, number])[], ignoreNone: boolean) {
  const hits = await Promise.all(
    points.map(([x, y]) =>
      cdp.send("DOM.getNodeForLocation", {
        x: Math.trunc(x),
        y: Math.trunc(y),
        ignorePointerEventsNone: ignoreNone,
      }),
    ),
  );
  const ids = hits.map((h) => h.backendNodeId);
  return { ids, info: await describeNodes(cdp, ids) };
}
async function hitsTarget(page: Page, target: Page | Frame, box: Rect, path: number[]) {
  const x = box.x + box.width / 2,
    y = box.y + box.height / 2,
    dx = Math.max(0, box.width / 2 - 2),
    dy = Math.max(0, box.height / 2 - 2);
  const points = [
    [x, y],
    [x - dx, y],
    [x + dx, y],
    [x, y - dy],
    [x, y + dy],
  ] as const;
  const cdp = await page.context().newCDPSession(target);
  try {
    const top = await locatePoints(cdp, points, true);
    const retry: (readonly [number, number])[] = [];
    for (let i = 0; i < points.length; i++) {
      const info = top.info.get(top.ids[i] ?? -1);
      if (!info) return false;
      if (isWithin(path, info.path)) continue;
      if (!info.transparentOverlay) return false;
      const point = points[i];
      if (point) retry.push(point);
    }
    if (!retry.length) return true;
    const under = await locatePoints(cdp, retry, false);
    return under.ids.every((id) => isWithin(path, under.info.get(id)?.path));
  } finally {
    await cdp.detach();
  }
}
async function frameOwnersClear(frame: Frame, box: Rect) {
  let outerPath: number[] | null = null;
  let current: Frame | null = frame;
  for (let hops = 0; hops < 8 && current?.parentFrame(); hops++) {
    const owner = await current.frameElement();
    try {
      const visible = await owner.evaluate((el) => {
        if (!(el instanceof Element)) return false;
        const style = getComputedStyle(el);
        return (
          el.checkVisibility({ opacityProperty: true, visibilityProperty: true }) &&
          style.opacity === "1" &&
          style.clipPath === "none" &&
          style.clip === "auto" &&
          style.maskImage === "none"
        );
      });
      const rect = await owner.boundingBox();
      if (!visible || !rect) return null;
      if (
        box.x < rect.x - 0.5 ||
        box.y < rect.y - 0.5 ||
        box.x + box.width > rect.x + rect.width + 0.5 ||
        box.y + box.height > rect.y + rect.height + 0.5
      )
        return null;
      if (!outerPath) outerPath = await read<number[]>(owner, pathOf);
    } finally {
      await owner.dispose();
    }
    current = current.parentFrame();
  }
  return current && !current.parentFrame() ? outerPath : null;
}
async function uncovered(page: Page, node: ElementHandle) {
  const frame = await node.ownerFrame();
  const box = await node.boundingBox();
  const path = await read<number[]>(node, pathOf);
  if (!frame || !box || !path.length || path.length > 128) return false;
  const view = await page.evaluate(() => ({ width: innerWidth, height: innerHeight }));
  if (
    box.x < -0.5 ||
    box.y < -0.5 ||
    box.x + box.width > view.width + 0.5 ||
    box.y + box.height > view.height + 0.5
  )
    return false;
  const outerPath = await frameOwnersClear(frame, box);
  if (!outerPath) return false;
  const sameOrigin = await frame.evaluate(() => Boolean(window.frameElement));
  if (sameOrigin) return hitsTarget(page, page, box, path);
  const local = await node.evaluate((el) => {
    const r = (el as Element).getBoundingClientRect();
    return { x: r.x, y: r.y, width: r.width, height: r.height };
  });
  return (await hitsTarget(page, frame, local, path)) && hitsTarget(page, page, box, outerPath);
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
