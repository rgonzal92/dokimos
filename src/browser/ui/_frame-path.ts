import type { ElementHandle, Locator } from "playwright-core";
export async function ownerChain(locator: Locator) {
  const handle = await locator.elementHandle();
  try {
    return await framePath(handle);
  } finally {
    await handle.dispose();
  }
}

export async function framePath(handle: ElementHandle) {
  let frame = await handle.ownerFrame();
  const selectors: string[] = [];
  while (frame?.parentFrame()) {
    if (selectors.length >= 8) return null;
    const parent = frame.parentFrame();
    const node = await frame.frameElement();
    try {
      const css = await node.evaluate((el) => {
        if (!(el instanceof Element)) return "";
        if (el.id) return `#${CSS.escape(el.id)}`;
        for (const key of ["data-testid", "name", "title"]) {
          const value = el.getAttribute(key);
          if (value) return `iframe[${key}=${CSS.escape(value)}]`;
        }
        return "iframe";
      });
      if (!parent || (await parent.locator(css).count()) !== 1) return null;
      selectors.unshift(css);
    } finally {
      await node.dispose();
    }
    frame = parent;
  }
  return frame ? selectors.join(" >> ") : null;
}
