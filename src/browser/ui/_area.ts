import type { ElementHandle, Locator, Page } from "playwright-core";
import { safeLabel } from "../../core/journey.ts";
import { UiError } from "./_types.ts";
import { identity } from "./_validate.ts";

const dialogs = 'dialog,[role~="dialog" i],[role~="alertdialog" i],[popover]';
export async function dialogOpen(page: Page) {
  const frames = page.frames();
  if (frames.length > 64) return true;
  for (const frame of frames) if (await frame.locator(`:is(${dialogs}):visible`).count()) return true;
  return false;
}
function container(el: Node, dialogs: string) {
  if (!(el instanceof Element)) return;
  let region: Element | undefined;
  for (let at: Element | null = el, depth = 0; at; depth++) {
    if (depth > 128) return;
    if (at.matches(dialogs)) {
      const root = at.getRootNode() as Document | ShadowRoot;
      const refs = at.getAttribute("aria-labelledby")?.trim().split(/\s+/);
      const labelled = refs
        ?.slice(0, 9)
        .map((id) => root.getElementById(id)?.textContent)
        .join(" ")
        .trim();
      const title =
        labelled ||
        at.getAttribute("aria-label") ||
        at.getAttribute("title") ||
        at.querySelector("h1,h2,h3,h4,h5,h6,[role=heading]")?.textContent;
      return { id: at.id, title: refs && refs.length > 8 ? undefined : title?.trim(), kind: "dialog" };
    }
    if (
      at.matches(
        "main,nav,aside,header,footer,form,[role=main],[role=navigation],[role=complementary],[role=banner],[role=contentinfo],[role=region],[role=search],[role=form]",
      )
    )
      region ??= at;
    const root = at.getRootNode();
    at = at.assignedSlot ?? at.parentElement ?? (root instanceof ShadowRoot ? root.host : null);
  }
  return { kind: region?.getAttribute("role") || region?.localName || "page", id: region?.id };
}
function key(data: ReturnType<typeof container>) {
  if (!data) return;
  const { kind, id, title } = data;
  if (!identity(kind)) return;
  if (id && identity(id) && safeLabel(id)) return [kind, "id", id];
  if (title && identity(title) && safeLabel(title)) return [kind, "title", title];
  if (kind !== "dialog") return [kind];
}
async function chain(node: ElementHandle<Node>, depth = 0): Promise<string[][] | undefined> {
  if (depth > 8) return;
  const here = key(await node.evaluate(container, dialogs));
  if (!here) return;
  const frame = await node.ownerFrame();
  if (!frame) return;
  if (!frame.parentFrame()) return [here];
  const owner = await frame.frameElement();
  try {
    const outer = await chain(owner, depth + 1);
    if (outer) return [...outer, here];
  } finally {
    await owner.dispose();
  }
}
export async function area(element: Locator | ElementHandle<Element>) {
  const node = "count" in element ? await element.elementHandle() : element;
  try {
    const parts = await chain(node);
    if (parts) return JSON.stringify(parts);
  } finally {
    if (node !== element) await node.dispose();
  }
}
export async function verifyArea(element: Locator | ElementHandle<Element>, expected?: string) {
  if (expected && (await area(element)) !== expected)
    throw new UiError("Saved area changed. Use a fresh Snapshot Ref.");
}
