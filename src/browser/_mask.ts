import type { Frame, Page } from "playwright-core";
import { PNG } from "pngjs";
import { placed, type Remaining, readFrame } from "./_frames.ts";
import { type clock, timeLeft } from "./_timeout.ts";

const personalSelectors = [
  "[data-private]",
  "[data-sensitive]",
  "input[type=password]",
  "[data-pii]",
  '[autocomplete*="cc-" i]',
];
export function exclusions(extra: readonly string[]) {
  return [...personalSelectors, ...extra].join(",");
}
const inputs = ["input", "textarea", "select", "[contenteditable]"];
export type Box = { left: number; top: number; right: number; bottom: number };
type Deadline = { remaining: Remaining; signal: AbortSignal };
type Shot = {
  time: typeof clock;
  extra: readonly string[];
  everyField?: boolean;
  deadline?: Deadline;
  patience?: number;
};

type Area = Box | null;

function measure(found: Node | Element[]) {
  const areas: Area[] = [],
    seen = new Set<Element>();
  let visible = 0;
  const above = (el: Element) => {
    const root = el.getRootNode();
    return el.assignedSlot ?? el.parentElement ?? (root instanceof ShadowRoot ? root.host : null);
  };
  function hiddenAncestor(el: Element) {
    let at = above(el);
    for (let depth = 0; at && depth < 128; depth++) {
      if (getComputedStyle(at).display === "none") return true;
      at = above(at);
    }
    return false;
  }
  const clips = /^(?:inline-)?(?:block|flex|grid)$|^(?:list-item|table-cell|flow-root)$/;
  const cuts = (overflow: string, margin: string) =>
    overflow !== "visible" && !(overflow === "clip" && margin && margin !== "0px");
  const anchors = (s: CSSStyleDeclaration) =>
    s.position !== "static" ||
    s.transform !== "none" ||
    s.filter !== "none" ||
    /\b(layout|paint|strict|content)\b/.test(s.contain);
  function clip(el: Element, box: Box, own: boolean, position?: string): Box {
    position ??= own ? "static" : getComputedStyle(el).position;
    let { left, top, right, bottom } = box;
    let at: Element | null = own ? el : above(el),
      floating = position === "absolute";
    if (position === "fixed") return box;
    for (; at && at !== document.body && at !== document.documentElement; at = above(at)) {
      const style = getComputedStyle(at);
      if (style.display === "contents" || (floating && !anchors(style))) continue;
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
  const outside = (box: Box) =>
    box.right - box.left < 0.5 ||
    box.bottom - box.top < 0.5 ||
    box.right < 0 ||
    box.bottom < 0 ||
    box.left > innerWidth ||
    box.top > innerHeight;
  const inside = (box: Box, outer?: Box) =>
    outer &&
    box.left >= outer.left &&
    box.top >= outer.top &&
    box.right <= outer.right &&
    box.bottom <= outer.bottom;
  function record(box: Box, outer?: Box) {
    const shown = !outside(box) && !inside(box, outer);
    if (shown && ++visible > 5000) throw new Error("Too many private areas.");
    const { left, top, right, bottom } = box;
    areas.push(shown ? { left, top, right, bottom } : null);
    return outside(box) ? undefined : box;
  }
  function add(el: Element, rect: Box, own: boolean, outer?: Box) {
    return record(outside(rect) ? rect : clip(el, rect, own), outer);
  }
  const colored = (value: string) => !/^rgba\(.*?, 0\)$/.test(value) && !value.endsWith(" / 0)");
  function pictured(el: Element, style: CSSStyleDeclaration) {
    if (el.matches("img,svg,canvas,video,input,textarea,select,iframe,object,embed")) return true;
    if (style.opacity === "0" || style.visibility === "hidden") return false;
    return (
      style.backgroundImage !== "none" ||
      colored(style.backgroundColor) ||
      style.borderImageSource !== "none" ||
      ["top", "right", "bottom", "left"].some(
        (side) =>
          style.getPropertyValue(`border-${side}-width`) !== "0px" &&
          colored(style.getPropertyValue(`border-${side}-color`)),
      )
    );
  }
  function hasText(node: Node) {
    return node.nodeType === Node.TEXT_NODE && node.textContent?.trim();
  }
  function inspect(el: Element, first: Element, outer?: Box) {
    const style = getComputedStyle(el);
    if (style.display === "none") return [];
    const nodes = parts(el);
    if (el !== first && pictured(el, style)) add(el, el.getBoundingClientRect(), false, outer);
    const check = (position: string) => {
      const all = { left: -Infinity, top: -Infinity, right: Infinity, bottom: Infinity };
      const bounds = clip(el, all, true, position);
      if (outside(bounds) || inside(bounds, outer)) return;
      if (!inside(bounds, el.getBoundingClientRect())) throw new Error("Unbounded private lettering.");
      record(bounds);
    };
    if (
      style.textShadow !== "none" &&
      style.visibility === "visible" &&
      (nodes.some(hasText) || el.matches("input,textarea,select"))
    )
      check("static");
    for (const pseudo of ["::before", "::after", "::marker", "::first-letter", "::first-line"]) {
      if (pseudo === "::marker" && !style.display.includes("list-item")) continue;
      const decoration = getComputedStyle(el, pseudo);
      const lettering = !["", "none", "normal", '""'].includes(decoration.content);
      const shadow =
        pseudo !== "::before" &&
        pseudo !== "::after" &&
        decoration.textShadow !== "none" &&
        decoration.textShadow !== style.textShadow;
      if ((lettering || shadow) && decoration.display !== "none" && decoration.visibility === "visible")
        check(decoration.position);
    }
    return nodes;
  }
  const parts = (el: Element): Node[] => {
    const slotted = el instanceof HTMLSlotElement ? el.assignedNodes({ flatten: true }) : [];
    return slotted.length ? slotted : [...el.childNodes, ...(el.shadowRoot?.childNodes ?? [])];
  };
  const range = document.createRange();
  for (const first of [found].flat()) {
    if (!(first instanceof Element) || seen.has(first)) continue;
    const rect = first.getBoundingClientRect();
    const outer = add(first, rect, false);
    if (!Array.isArray(found)) return areas;
    if (!rect.width && !rect.height && hiddenAncestor(first)) continue;
    const waiting = [first];
    for (let el = waiting.pop(); el; el = waiting.pop()) {
      seen.add(el);
      for (const child of inspect(el, first, outer)) {
        if (child instanceof Element && !seen.has(child)) waiting.push(child);
        if (!hasText(child)) continue;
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
async function project(frame: Frame, inner?: Area[], remaining?: Remaining) {
  let areas = inner,
    hidden = !inner;
  for (let at = frame, parent = at.parentFrame(); parent; at = parent, parent = at.parentFrame()) {
    try {
      const { owner, flat, map } = await placed(at, remaining);
      const [edge] = await readFrame(() => owner.evaluate(measure), remaining);
      if (!edge) return { areas: areas?.map(() => null) ?? [null], hidden };
      const move = (area: Area) => {
        if (!area) return null;
        const start = map({ x: area.left, y: area.top }),
          end = map({ x: area.right, y: area.bottom });
        return shrink({ left: start.x, top: start.y, right: end.x, bottom: end.y }, edge);
      };
      if (areas && flat) areas = areas.map(move);
      else {
        areas = [edge];
        hidden = true;
      }
    } catch (error) {
      remaining?.();
      if (!parent.parentFrame()) throw error;
      areas = undefined;
    }
  }
  return { areas: areas ?? [], hidden };
}
async function survey(page: Page, selector: string, whole: boolean, remaining?: Remaining) {
  remaining?.();
  const main = page.mainFrame();
  const search = (frame: Frame, ms: number) =>
    readFrame(() => frame.locator(selector).evaluateAll(measure), remaining, ms);
  const inspect = async (frame: Frame) => {
    if (frame === main) return { areas: await search(main, 2000), hidden: false };
    const inner = whole ? undefined : await search(frame, 300).catch(() => undefined);
    remaining?.();
    if ((inner && !inner.some(Boolean)) || frame.isDetached()) return { areas: [], hidden: false };
    return project(frame, inner, remaining);
  };
  const found = await Promise.all(page.frames().map(inspect));
  remaining?.();
  return { areas: found.flatMap(({ areas }) => areas), hidden: found.some((frame) => frame.hidden) };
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
const sampleDelay = 40;
const canSample = (deadline?: Deadline) => !deadline || deadline.remaining() > sampleDelay;
type Look = { time: typeof clock; selector: string; whole: boolean; patience: number; deadline?: Deadline };
async function attempt(page: Page, { selector, whole, patience, deadline, time }: Look) {
  let changed = false;
  const main = page.mainFrame();
  const navigated = (frame: Frame) => {
    changed ||= !whole || frame === main;
  };
  const listed = (frame: Frame) => {
    changed ||= !whole || frame.parentFrame() === main;
  };
  const look = () => survey(page, selector, whole, deadline?.remaining);
  const detach = () =>
    page.off("framenavigated", navigated).off("frameattached", listed).off("framedetached", listed);
  deadline?.signal.addEventListener("abort", detach, { once: true });
  page.on("framenavigated", navigated).on("frameattached", listed).on("framedetached", listed);
  try {
    const left = timeLeft(patience, time);
    let prior = await look(),
      latest = prior;
    do {
      if (!canSample(deadline)) return;
      await time.sleep(sampleDelay);
      [prior, latest] = [latest, await look()];
    } while (!same(prior.areas, latest.areas) && left() > 0);
    const bytes = await page.screenshot({ type: "png", timeout: deadline?.remaining(1200) });
    const samples = [prior, latest, await look(), await look()];
    deadline?.remaining();
    const boxes = changed ? undefined : sweep(samples.map(({ areas }) => areas));
    if (!boxes) return;
    const width = await readFrame(() => main.evaluate(() => innerWidth), deadline?.remaining);
    return { bytes: paint(bytes, boxes, width), boxes, hidden: samples.some((sample) => sample.hidden) };
  } finally {
    deadline?.signal.removeEventListener("abort", detach);
    if (!deadline?.signal.aborted) detach();
  }
}
export async function shoot(page: Page, { extra, everyField, deadline, patience = 1000, time }: Shot) {
  const selector = [...personalSelectors, ...extra, ...(everyField ? inputs : [])].join(",");
  for (const whole of [false, true, true]) {
    if (!canSample(deadline)) break;
    const shot = await attempt(page, { selector, whole, patience, deadline, time }).catch(() => undefined);
    if (shot) return shot;
  }
  throw new Error("The page changed during every picture.");
}
