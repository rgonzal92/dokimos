import type { CDPSession, Page } from "playwright-core";
import { bounded, clock } from "../_timeout.ts";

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

type Cleanup = () => Promise<unknown>;
type Prepare<T> = (
  cdp: CDPSession,
  onCancel: (cleanup: Cleanup) => void,
) => Promise<(complete: boolean) => Promise<T | undefined>>;
type Lost<T> = (reason: "unavailable" | "timeout") => T;
export async function observe<T>(
  page: Page,
  action: (ready: boolean) => Promise<void>,
  prepare: Prepare<T>,
  lost: Lost<T>,
  time = clock,
) {
  const limit = <R>(task: Promise<R>, ms: number) => bounded(task, ms, undefined, time);
  const session = Promise.resolve().then(() => page.context().newCDPSession(page));
  let preparing = true;
  let cleanup: Cleanup | undefined;
  const setup = session.then((cdp) => {
    if (!preparing) return;
    return prepare(cdp, (cancel) => {
      if (!preparing) throw new Error();
      cleanup = cancel;
    });
  });
  const read = await limit(setup, 2000).catch(() => undefined);
  preparing = false;
  let completed = false;
  try {
    await action(!!read);
    completed = true;
    if (!read) return lost("unavailable");
    try {
      const result = await limit(read(true), 3000);
      cleanup = undefined;
      return result ?? lost("unavailable");
    } catch (e) {
      return lost(e instanceof Error && e.message === "timeout" ? "timeout" : "unavailable");
    }
  } finally {
    const stop = cleanup ?? (read && !completed ? () => read(false) : undefined);
    if (stop) await limit(stop(), 2000).catch(() => {});
    await limit(
      session.then((cdp) => cdp.detach()),
      2000,
    ).catch(() => {});
  }
}
