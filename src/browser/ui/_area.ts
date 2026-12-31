import type { ElementHandle, Locator, Page } from "playwright-core";
import { safeLabel } from "../../core/journey.ts";
import { UiError } from "./_types.ts";
import { identity } from "./_validate.ts";

const dialogs = 'dialog,[role~="dialog" i],[role~="alertdialog" i],[popover]';
export async function dialogOpen(page: Page) {
  const frames = page.frames();
  if (frames.length > 64) return true;
  for (const frame of frames)
    if (await frame.locator(`:is(${dialogs}):visible,:is(${dialogs}) :visible`).count()) return true;
  return false;
}
type Part = { kind: string; id: string; title?: string | undefined };
function container(el: Node, dialogs: string) {
  if (!(el instanceof Element)) return;
  function describe(at: Element): Part {
    const root = at.getRootNode() as Document | ShadowRoot;
    const refs = at.getAttribute("aria-labelledby")?.trim().split(/\s+/);
    const heading = at.querySelector("h1,h2,h3,h4,h5,h6,[role=heading]");
    const nodes = refs?.slice(0, 9).map((id) => root.getElementById(id));
    if (
      (refs && refs.length > 8) ||
      [...(nodes ?? []), heading].some((n) => n?.closest("slot") || n?.querySelector("slot"))
    )
      return { kind: "dialog", id: at.id };
    const title =
      nodes
        ?.map((n) => n?.textContent)
        .join(" ")
        .trim() ||
      at.getAttribute("aria-label") ||
      at.getAttribute("title") ||
      heading?.textContent;
    return { kind: "dialog", id: at.id, title: title?.trim().replace(/\s+/g, " ") };
  }
  const parts: Part[] = [];
  for (let at: Element | null = el, depth = 0; at; depth++) {
    if (depth > 128 || parts.length > 16) return;
    if (at.matches(dialogs)) parts.push(describe(at));
    else if (
      at.matches(
        "main,nav,aside,header,footer,form,[role=main],[role=navigation],[role=complementary],[role=banner],[role=contentinfo],[role=region],[role=search],[role=form]",
      )
    ) {
      parts.push({
        kind: at.getAttribute("role") || at.localName,
        id: at.id,
      });
    }
    if (at.shadowRoot) parts.push({ kind: `host-${at.localName}`, id: at.id });
    else if (at.localName.includes("-") && at !== el)
      parts.push({ kind: `component-${at.localName}`, id: at.id });
    const root = at.getRootNode();
    at = at.assignedSlot ?? at.parentElement ?? (root instanceof ShadowRoot ? root.host : null);
  }
  return parts;
}
function stable(id: string) {
  return (
    /^[a-zA-Z_][\w-]*$/.test(id) &&
    !/_r_[\w-]+_|^(?:modal|dialog|headlessui-dialog-.*|radix-.*)$/i.test(id) &&
    identity(id) &&
    safeLabel(id)
  );
}
function keysFor(parts: Part[]) {
  const keys: string[][] = [];
  let scoped = true;
  for (const { kind, id, title } of parts.reverse()) {
    if (!identity(kind)) return;
    const usable = stable(id);
    if (kind.startsWith("host-") && !usable) scoped = false;
    if (usable && scoped) keys.push([kind, "id", id]);
    else if (title && identity(title) && safeLabel(title)) keys.push([kind, "title", title]);
    else if (kind === "dialog") return;
    else keys.push([kind]);
  }
  return JSON.stringify(keys);
}
async function chain(node: ElementHandle<Node>, depth = 0): Promise<Part[] | undefined> {
  if (depth > 8) return;
  const parts = await node.evaluate(container, dialogs);
  if (!parts) return;
  const frame = await node.ownerFrame();
  if (!frame) return;
  if (!frame.parentFrame()) return parts;
  const owner = await frame.frameElement();
  try {
    const outer = await chain(owner, depth + 1);
    if (outer) return [...parts, { kind: "frame", id: "" }, ...outer];
  } finally {
    await owner.dispose();
  }
}
export async function area(element: Locator | ElementHandle<Element>) {
  const node = "count" in element ? await element.elementHandle() : element;
  try {
    const parts = await chain(node);
    if (parts) return keysFor(parts);
  } finally {
    if (node !== element) await node.dispose();
  }
}
export async function verifyArea(element: Locator | ElementHandle<Element>, expected?: string) {
  if (expected && (await area(element)) !== expected)
    throw new UiError("Saved area changed. Use a fresh Snapshot Ref.");
}
