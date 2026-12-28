import type { Locator as Saved } from "../../core/models.ts";
import { sourceLocator } from "../../core/sanitize.ts";
import { identity } from "./_validate.ts";

export const rows = "tr,li,[role=row],[role=listitem]";
export function attributes(el: Element, selector: string) {
  return {
    row: !!el.closest(selector),
    testid: el.getAttribute("data-testid") ?? "",
    selector: /^[a-zA-Z_][\w-]*$/.test(el.id) ? `#${el.id}` : "",
    counted:
      !!el.closest("button,[role=button]") &&
      /^\d+\s+/.test((el.closest("button,[role=button]") as HTMLElement).textContent?.trim()),
  };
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
