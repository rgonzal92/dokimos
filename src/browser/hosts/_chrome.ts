import { setTimeout as delay } from "node:timers/promises";
import type { BrowserContext, CDPSession, Page } from "playwright-core";
import { allowed, signInUrl } from "../../core/config.ts";
import { bounded } from "../_timeout.ts";
import type { Login } from "./_login.ts";
import { BLOCKED, type Config, executable, exists, HostError, type Profile } from "./_profile.ts";

export type Notice = (text: string) => void;
export function deadline<T>(job: Promise<T>, ms: number, message: string) {
  return bounded(job, ms, () => new HostError(message));
}
export async function launch(
  cfg: Config,
  workspace: string,
  profile?: Profile,
  headless = cfg.browser.headless,
  shared = false,
  budget?: Login,
) {
  const { chromium } = await import("playwright-core");
  if (profile && (!profile.matches(cfg) || (shared && exists(`${profile.path}/SingletonLock`))))
    throw new HostError(BLOCKED);
  const executablePath = executable(cfg, workspace);
  const timeout = Math.min(30000, budget?.remaining() ?? 30000);
  try {
    return await chromium.launchPersistentContext(profile?.path ?? "", {
      timeout,
      executablePath,
      channel: executablePath ? undefined : cfg.browser.channel,
      headless,
      viewport: cfg.browser.viewport,
      chromiumSandbox: true,
      args: shared ? ["--enable-automation"] : [],
      handleSIGINT: !shared && !budget,
      handleSIGHUP: !shared && !budget,
      handleSIGTERM: !shared && !budget,
    });
  } catch (e) {
    if (e instanceof Error && /SingletonLock|Opening in existing browser session/.test(e.message))
      throw new HostError("BUSY. LAUNCH. Browser reported a launch conflict. Check /dokimos:setup.");
    throw new HostError("Browser unavailable or timed out.");
  }
}
export async function changed(context: BrowserContext, budget: Login) {
  const pages = context.pages();
  const { promise, resolve } = Promise.withResolvers<void>();
  const wake = () => resolve();
  context.on("page", wake).on("close", wake);
  for (const page of pages) page.on("close", wake).on("framenavigated", wake);
  try {
    await budget.wait(promise);
  } finally {
    context.off("page", wake).off("close", wake);
    for (const page of pages) page.off("close", wake).off("framenavigated", wake);
  }
}
export async function initial(context: BrowserContext, recover?: Notice, budget?: Login) {
  budget?.remaining();
  if (!context.pages().length) {
    const page = context.newPage();
    return budget ? budget.wait(page) : page;
  }
  let prompted = false;
  while (true) {
    const pages = context.pages();
    const page = pages[0];
    if (!page) throw new HostError("Login cancelled.");
    if (pages.length === 1 && page.url() === "about:blank") return page;
    if (!recover || !budget) throw new HostError("Unexpected restored tabs. Run auth login to recover.");
    if (!prompted) recover("Close restored tabs and confirm by leaving only one about:blank tab.");
    prompted = true;
    await changed(context, budget);
  }
}
async function quiet(context: BrowserContext, pages: Page[]) {
  const sessions: CDPSession[] = [];
  let last = performance.now();
  const touch = () => {
    last = performance.now();
  };
  const deadline = last + 8000;
  try {
    for (const tab of pages)
      for (const frame of tab.frames()) {
        if (!/^https?:/.test(frame.url()) || performance.now() > deadline) continue;
        try {
          const cdp = await context.newCDPSession(frame);
          sessions.push(cdp);
          cdp.on("DOMStorage.domStorageItemAdded", touch);
          cdp.on("DOMStorage.domStorageItemUpdated", touch);
          cdp.on("DOMStorage.domStorageItemRemoved", touch);
          cdp.on("DOMStorage.domStorageItemsCleared", touch);
          await cdp.send("DOMStorage.enable");
        } catch {}
      }
    touch();
    while (sessions.length && performance.now() - last < 100 && performance.now() < deadline)
      await delay(100);
  } finally {
    for (const session of sessions) await session.detach().catch(() => {});
  }
}
export async function flush(context: BrowserContext) {
  const pages = context.pages();
  if (!pages.length) return;
  await deadline(quiet(context, pages), 8000, "Storage still active.").catch(() => {});
  // Closing the last tab for an origin requests a storage commit while Chrome is still alive.
  try {
    await deadline(context.newPage(), 3000, "Close timed out.");
    await deadline(Promise.all(pages.map((page) => page.close())), 3000, "Close timed out.");
  } catch {}
  await delay(300);
}
function eligible(cfg: Config, url: string) {
  return allowed(cfg.app, url, true) && !signInUrl(cfg.app, url);
}
export async function personal(page: Page, cfg: Config, budget: Login) {
  const timeout = Math.min(30000, budget.remaining());
  const reply = await budget.wait(page.goto(cfg.app.base_url, { waitUntil: "domcontentloaded", timeout }));
  if (!reply?.ok()) throw new HostError("Could not open the application.");
  while (!page.isClosed()) await changed(page.context(), budget);
  if (!eligible(cfg, page.url())) throw new HostError("Finish sign-in before closing the browser.");
}
export async function session(
  cfg: Config,
  workspace: string,
  profile: Profile,
  budget?: Login,
  login?: Notice,
) {
  const context = await launch(cfg, workspace, profile, !login, false, budget);
  try {
    const tab = await initial(context, login, budget);
    if (login && budget) {
      login(
        "Sign in personally and close the browser when ready. Save any drafts before the login time runs out.",
      );
      await personal(tab, cfg, budget);
      return "UNCHECKED";
    }
    const { verifyPage, HealthError } = await import("../passive/index.ts");
    budget?.remaining();
    const check = verifyPage(tab, cfg);
    const result = await (budget ? budget.wait(check) : check).catch((error) => {
      if (error instanceof HealthError) throw new HostError(`INCONCLUSIVE. ${error.message}`);
      throw error;
    });
    if (tab.isClosed() || context.pages().length !== 1)
      throw new HostError("INCONCLUSIVE. Cannot verify sign-in. Check open tabs.");
    return result;
  } finally {
    await flush(context);
    const closing = context.close();
    await (budget ? deadline(closing, 5000, BLOCKED) : closing);
  }
}
