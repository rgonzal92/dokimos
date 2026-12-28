import type { Frame } from "playwright-core";
import { bounded } from "./_timeout.ts";

export type Point = { x: number; y: number };
function describe(owner: Element) {
  const { left, top, width, height } = owner.getBoundingClientRect();
  const style = getComputedStyle(owner);
  const { offsetWidth, offsetHeight } = owner as HTMLElement;
  let flat = true;
  for (let at: Element | null = owner; at; ) {
    const { transform, rotate } = getComputedStyle(at);
    const { a, b, c, d, is2D } = new DOMMatrixReadOnly(transform);
    if (a < 0 || d < 0 || b || c || !is2D || rotate !== "none") flat = false;
    const root = at.getRootNode();
    at = at.assignedSlot ?? at.parentElement ?? (root instanceof ShadowRoot ? root.host : null);
  }
  const sx = offsetWidth ? width / offsetWidth : 1,
    sy = offsetHeight ? height / offsetHeight : 1;
  return {
    x: left + (owner.clientLeft + Number.parseFloat(style.paddingLeft)) * sx,
    y: top + (owner.clientTop + Number.parseFloat(style.paddingTop)) * sy,
    sx,
    sy,
    flat,
  };
}
export async function placed(frame: Frame) {
  const owner = await bounded(frame.frameElement(), 1000);
  const { x, y, sx, sy, flat } = await bounded(owner.evaluate(describe), 1000);
  const map = (point: Point) => ({ x: x + point.x * sx, y: y + point.y * sy });
  return { owner, flat, map };
}
