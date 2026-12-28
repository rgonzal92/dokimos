import { setTimeout as sleep } from "node:timers/promises";
import type { Frame, Page } from "playwright-core";
import { PNG } from "pngjs";
import { placed } from "./_frames.ts";
import { bounded } from "./_timeout.ts";

const personal = ["input[type=password]", "[data-pii]", '[autocomplete*="cc-"]'];
const inputs = ["input", "textarea", "select", "[contenteditable]"];
export type Box = { left: number; top: number; right: number; bottom: number };
type Shot = { extra: readonly string[]; everyField?: boolean; timeout?: number; patience?: number };

type Area = Box | null;

function measure(found: Node | Element[]) {
  type Rect = { left: number; top: number; right: number; bottom: number };
  const areas: (Rect | null)[] = [],
    seen = new Set<Element>();
  let visible = 0;
  const above = (el: Element) => {
    const root = el.getRootNode();
    return el.assignedSlot ?? el.parentElement ?? (root instanceof ShadowRoot ? root.host : null);
  };
  const clips = /^(?:inline-)?(?:block|flex|grid)$|^(?:list-item|table-cell|flow-root)$/;
  const cuts = (overflow: string, margin: string) =>
    overflow !== "visible" && !(overflow === "clip" && margin && margin !== "0px");
  const anchors = (s: CSSStyleDeclaration) =>
    s.position !== "static" || s.transform !== "none" || s.filter !== "none" || s.contain !== "none";
  function clip(el: Element, box: Rect, own: boolean): Rect {
    let { left, top, right, bottom } = box;
    let at: Element | null = own ? el : above(el),
      floating = !own && getComputedStyle(el).position === "absolute";
    if (!own && getComputedStyle(el).position === "fixed") return box;
    for (; at && at !== document.body && at !== document.documentElement; at = above(at)) {
      const style = getComputedStyle(at);
      if (floating && !anchors(style)) continue;
      if (clips.test(style.display)) {
        const edge = at.getBoundingClientRect(),
          margin = style.getPropertyValue("overflow-clip-margin");
        if (cuts(style.overflowX, margin))
          [left, right] = [Math.max(left, edge.left), Math.min(right, edge.right)];
        if (cuts(style.overflowY, margin))
          [top, bottom] = [Math.max(top, edge.top), Math.min(bottom, edge.bottom)];
      }
      if (style.position === "fixed") break;
      floating = style.position === "absolute";
    }
    return { left, top, right, bottom };
  }
  const outside = (box: Rect) =>
    box.right - box.left < 0.5 ||
    box.bottom - box.top < 0.5 ||
    box.right < 0 ||
    box.bottom < 0 ||
    box.left > innerWidth ||
    box.top > innerHeight;
  const inside = (box: Rect, outer?: Rect) =>
    outer &&
    box.left >= outer.left &&
    box.top >= outer.top &&
    box.right <= outer.right &&
    box.bottom <= outer.bottom;
  const add = (el: Element, rect: Rect, own: boolean, outer?: Rect) => {
    const box = outside(rect) ? rect : clip(el, rect, own);
    const shown = !outside(box) && !inside(box, outer);
    if (shown && ++visible > 5000) throw new Error("Too many private areas.");
    const { left, top, right, bottom } = box;
    areas.push(shown ? { left, top, right, bottom } : null);
    return outside(box) ? undefined : box;
  };
  const pictured = (el: Element) =>
    el.matches("img,svg,canvas,video,input,textarea,select,iframe,object,embed") ||
    getComputedStyle(el).backgroundImage.includes("url(");
  const parts = (el: Element): Node[] => {
    const slotted = el instanceof HTMLSlotElement ? el.assignedNodes({ flatten: true }) : [];
    return slotted.length ? slotted : [...el.childNodes, ...(el.shadowRoot?.childNodes ?? [])];
  };
  const range = document.createRange();
  for (const first of [found].flat()) {
    if (!(first instanceof Element) || seen.has(first)) continue;
    const outer = add(first, first.getBoundingClientRect(), false);
    const waiting = [first];
    for (let el = waiting.pop(); el; el = waiting.pop()) {
      seen.add(el);
      if (el !== first && pictured(el)) add(el, el.getBoundingClientRect(), false, outer);
      for (const child of parts(el)) {
        if (child instanceof Element && !seen.has(child)) waiting.push(child);
        if (child.nodeType !== Node.TEXT_NODE || !child.textContent?.trim()) continue;
        range.selectNodeContents(child);
        for (const line of range.getClientRects()) add(el, line, true, outer);
      }
    }
  }
  return areas;
}
function shrink(box: Box, edge: Box): Area {
  const left = Math.max(box.left, edge.left),
    top = Math.max(box.top, edge.top);
  const right = Math.min(box.right, edge.right),
    bottom = Math.min(box.bottom, edge.bottom);
  return right > left && bottom > top ? { left, top, right, bottom } : null;
}
async function project(frame: Frame, inner?: Area[]) {
  let areas = inner;
  for (let at = frame, parent = at.parentFrame(); parent; at = parent, parent = at.parentFrame()) {
    try {
      const { owner, flat, map } = await placed(at);
      const [edge] = await bounded(owner.evaluate(measure), 1000);
      if (!edge) return areas?.map(() => null) ?? [null];
      const move = (area: Area) => {
        if (!area) return null;
        const start = map({ x: area.left, y: area.top }),
          end = map({ x: area.right, y: area.bottom });
        return shrink({ left: start.x, top: start.y, right: end.x, bottom: end.y }, edge);
      };
      areas = areas && flat ? areas.map(move) : [edge];
    } catch (error) {
      if (!parent.parentFrame()) throw error;
      areas = undefined;
    }
  }
  return areas ?? [];
}
async function survey(page: Page, selector: string, whole: boolean) {
  const main = page.mainFrame();
  const search = (frame: Frame, ms: number) => bounded(frame.locator(selector).evaluateAll(measure), ms);
  let hidden = false;
  const child = async (frame: Frame) => {
    const inner = whole ? undefined : await search(frame, 300).catch(() => undefined);
    if ((inner && !inner.some(Boolean)) || frame.isDetached()) return [];
    hidden ||= !inner;
    return project(frame, inner);
  };
  const found = await Promise.all(
    page.frames().map((frame) => (frame === main ? search(main, 2000) : child(frame))),
  );
  return { areas: found.flat(), hidden };
}
const same = (a: Area[], b: Area[]) => JSON.stringify(a) === JSON.stringify(b);
function sweep(all: Area[][]) {
  const count = all[0]?.length ?? 0;
  if (all.some((areas) => areas.length !== count)) return;
  const boxes: Box[] = [];
  for (let i = 0; i < count; i++) {
    const path = all.flatMap((areas) => areas[i] ?? []);
    const [first] = path;
    if (!first) continue;
    let far = 0;
    const box = { ...first };
    for (const [n, next] of path.entries()) {
      const last = path[n - 1] ?? next;
      for (const side of ["left", "top", "right", "bottom"] as const) {
        far = Math.max(far, Math.abs(next[side] - last[side]));
        box[side] = Math[side === "left" || side === "top" ? "min" : "max"](box[side], next[side]);
      }
    }
    if (far > 60) return;
    const { left, top, right, bottom } = box,
      edge = far * 2;
    boxes.push({ left: left - edge, top: top - edge, right: right + edge, bottom: bottom + edge });
  }
  return boxes;
}
function paint(bytes: Buffer, boxes: Box[], width: number) {
  if (!boxes.length) return bytes;
  const image = PNG.sync.read(bytes),
    scale = image.width / width;
  for (const box of boxes) {
    const left = Math.max(0, Math.floor(box.left * scale) - 1),
      right = Math.min(image.width, Math.ceil(box.right * scale) + 1);
    const bottom = Math.min(image.height, Math.ceil(box.bottom * scale) + 1);
    for (let y = Math.max(0, Math.floor(box.top * scale) - 1); y < bottom && right > left; y++)
      for (let i = (y * image.width + left) * 4; i < (y * image.width + right) * 4; i += 4)
        image.data.set([255, 0, 255, 255], i);
  }
  return PNG.sync.write(image);
}
type Look = { selector: string; whole: boolean; patience: number; timeout?: number | undefined };
async function attempt(page: Page, { selector, whole, patience, timeout }: Look) {
  let changed = false;
  const main = page.mainFrame();
  const navigated = (frame: Frame) => {
    changed ||= !whole || frame === main;
  };
  const listed = (frame: Frame) => {
    changed ||= !whole || frame.parentFrame() === main;
  };
  const look = () => survey(page, selector, whole);
  page.on("framenavigated", navigated).on("frameattached", listed).on("framedetached", listed);
  try {
    const end = performance.now() + patience;
    let prior = await look(),
      latest = prior;
    do {
      await sleep(40);
      [prior, latest] = [latest, await look()];
    } while (!same(prior.areas, latest.areas) && performance.now() < end);
    const bytes = await page.screenshot({ type: "png", timeout });
    const after = [await look(), await look()];
    const boxes = changed ? undefined : sweep([prior, latest, ...after].map(({ areas }) => areas));
    if (!boxes) return;
    const width = main.evaluate(() => innerWidth);
    return { bytes: paint(bytes, boxes, await bounded(width, 1000)), boxes, hidden: latest.hidden };
  } finally {
    page.off("framenavigated", navigated).off("frameattached", listed).off("framedetached", listed);
  }
}
export async function shoot(page: Page, { extra, everyField, timeout, patience = 1000 }: Shot) {
  const selector = [...personal, ...extra, ...(everyField ? inputs : [])].join(",");
  for (const whole of [false, true, true]) {
    const shot = await attempt(page, { selector, whole, patience, timeout }).catch(() => undefined);
    if (shot) return shot;
  }
  throw new Error("The page changed during every picture.");
}
