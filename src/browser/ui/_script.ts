import type { ElementHandle, JSHandle } from "playwright-core";
import { bounded as timed } from "../_timeout.ts";
import { UiError } from "./_types.ts";

// Playwright evaluates string expressions without calling them. Compile the
// probe in its owning frame so its arguments remain data in the page.
type Probe = (el: Node, value: unknown) => unknown;
export async function script(node: ElementHandle, source: string) {
  const frame = await node.ownerFrame();
  if (!frame) throw new UiError("The control is no longer in its frame.");
  return (await frame.evaluateHandle(`(${source})`)) as JSHandle<Probe>;
}
export async function read<T = unknown>(node: ElementHandle, source: string, value?: unknown) {
  const fn = await script(node, source);
  try {
    return (await node.evaluate((el, args) => args.fn(el, args.value), { fn, value })) as T;
  } finally {
    await fn.dispose();
  }
}
export function bounded<T>(time: number, task: Promise<T>) {
  return timed(task, time, () => new UiError("Browser check timed out."));
}

import type { Locator, Page } from "playwright-core";
import { fence } from "../../core/sanitize.ts";

async function result(root: Page | Locator, source: string) {
  const fn = /^(?:async\s*)?(?:function\b|(?:\([^)]*\)|[\w$]+)\s*=>)/.test(source.trim());
  if (!("elementHandle" in root)) return root.evaluate(fn ? `(${source})()` : source);
  const node = await root.elementHandle();
  try {
    return fn ? await read(node, source) : await node.evaluate(source);
  } finally {
    await node.dispose();
  }
}
export async function evaluate(root: Page | Locator, source: string) {
  const value = await bounded(5000, result(root, source));
  return { evaluation: fence(JSON.stringify(value ?? null), { maxChars: 1000, maxLines: 10 }) };
}
