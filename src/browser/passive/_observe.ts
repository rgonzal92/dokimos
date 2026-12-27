import type { CDPSession, Page } from "playwright-core";
import { bounded } from "./_health.ts";

export async function world(cdp: CDPSession, frame?: string) {
  const frameId = frame ?? (await cdp.send("Page.getFrameTree")).frameTree.frame.id;
  const { executionContextId } = await cdp.send("Page.createIsolatedWorld", { frameId });
  return { frameId, context: executionContextId };
}
export async function evaluate(cdp: CDPSession, contextId: number, expression: string, byValue = false) {
  const { result, exceptionDetails } = await cdp.send("Runtime.evaluate", {
    contextId,
    expression,
    awaitPromise: true,
    returnByValue: byValue,
    timeout: byValue ? 1800 : 1000,
  });
  if (exceptionDetails) throw new Error("The isolated observation did not finish.");
  return result;
}

type Prepare<T> = (cdp: CDPSession) => Promise<(complete: boolean) => Promise<T | undefined>>;
type Lost<T> = (reason: "unavailable" | "timeout") => T;
export async function observe<T>(
  page: Page,
  action: () => Promise<void>,
  prepare: Prepare<T>,
  lost: Lost<T>,
) {
  const session = page.context().newCDPSession(page);
  const read = await bounded(session.then(prepare), 2000).catch(() => undefined);
  let completed = false;
  try {
    await action();
    completed = true;
    if (!read) return lost("unavailable");
    return (
      (await bounded(read(true), 3000).catch((e) =>
        lost(e instanceof Error && e.message === "timeout" ? "timeout" : "unavailable"),
      )) ?? lost("unavailable")
    );
  } finally {
    if (read && !completed) await bounded(read(false), 2000).catch(() => {});
    await bounded(
      session.then((cdp) => cdp.detach()),
      2000,
    ).catch(() => {});
  }
}
