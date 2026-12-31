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
