import type { ElementHandle } from "playwright-core";
import type { Locator as Saved } from "../../core/models.ts";
import { sourceLocator } from "../../core/sanitize.ts";
import { framePath } from "./_frame-path.ts";
import { UiError } from "./_types.ts";
import { identity } from "./_validate.ts";

export const rows = "tr,li,[role=row],[role=listitem]";
export function attributes(el: Element, selector: string) {
  return {
    row: !!el.closest(selector),
    submits:
      (el instanceof HTMLButtonElement || el instanceof HTMLInputElement) &&
      !!el.form &&
      ["submit", "image", "reset"].includes(el.type),
    testid: el.getAttribute("data-testid") ?? "",
    selector: /^[a-zA-Z_][\w-]*$/.test(el.id) ? `#${el.id}` : "",
  };
}
export async function verifyLearning(node: ElementHandle<Element>, anchor: Saved | null, frame?: string) {
  if (frame && (await framePath(node)) !== frame) throw new UiError("Frame changed. Take a fresh Snapshot.");
  if (!anchor) return;
  const { row, testid, selector } = await node.evaluate(attributes, rows);
  if (
    row ||
    (anchor.test_id && anchor.test_id !== testid) ||
    (anchor.stable_selector?.startsWith("#") && anchor.stable_selector !== selector)
  )
    throw new UiError("Control changed. Take a fresh Snapshot.");
}
export function learn(
  id: number,
  chain: string,
  actual: ReturnType<typeof attributes>,
  role: string,
  name: string,
  chosen?: string | null,
): Saved | undefined {
  const { testid, selector } = actual;
  const intent = chosen ?? sourceLocator(name ? "" : testid, role, name, "")?.intent;
  if (
    !intent ||
    !(selector || testid || (role && name)) ||
    ![intent, name, testid, selector, chain].every(identity)
  )
    return;
  return {
    page_id: id,
    intent,
    frame_chain: chain,
    test_id: testid || null,
    aria_role: role || null,
    aria_name: name || null,
    stable_selector: selector || null,
  };
}
