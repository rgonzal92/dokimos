import type { Page, Response } from "playwright-core";
import { allowed, signInUrl } from "../../core/config.ts";
import { unfilled } from "../../core/endpoints.ts";
import type { Step } from "../types.ts";
import { type Config, type Options, UiError } from "./_types.ts";

function check(response: Response | null, cfg: Config, options: Options) {
  let reason = response?.status() === 401 && !options.expectedHttp?.(response) ? "HTTP 401" : "";
  for (let request = response?.request() ?? null; request; request = request.redirectedFrom()) {
    if (!allowed(cfg.app, request.url()) || signInUrl(cfg.app, request.url())) reason = "login redirect";
  }
  if (reason) {
    options.expire?.(reason);
    throw new UiError("Sign-in expired. Verify sign-in before continuing.");
  }
}
const blocked = "Navigation blocked. Use a configured application URL.";
async function previous(page: Page) {
  const session = await page.context().newCDPSession(page);
  try {
    const { entries, currentIndex } = await session.send("Page.getNavigationHistory");
    return entries[currentIndex - 1]?.url ?? "";
  } finally {
    await session.detach();
  }
}
export function address(page: Page, step: Step, cfg: Config) {
  const base = allowed(cfg.app, page.url()) ? page.url() : cfg.app.base_url;
  return URL.parse(step.target ?? "", base)?.href ?? "";
}
export function destination(page: Page, step: Step, cfg: Config) {
  if (unfilled(step.target ?? ""))
    throw new UiError("Fill in the record in this address first. A pattern cannot be opened.");
  const dest = address(page, step, cfg);
  if (!allowed(cfg.app, dest)) throw new UiError(blocked);
  return dest;
}
export async function navigate(
  page: Page,
  step: Step,
  cfg: Config,
  options: Options,
  send: () => void,
  verify?: (step: Step, destination: string) => Promise<unknown>,
) {
  const dest =
    step.op === "goto"
      ? destination(page, step, cfg)
      : step.op === "back"
        ? await previous(page)
        : page.url();
  if (!allowed(cfg.app, dest)) throw new UiError(blocked);
  if (verify) await verify(step, dest);
  await options.check();
  send();
  const waitUntil = "domcontentloaded";
  if (step.op === "goto") check(await page.goto(dest, { waitUntil }), cfg, options);
  else if (step.op === "back") check(await page.goBack({ waitUntil }), cfg, options);
  else check(await page.reload({ waitUntil }), cfg, options);
  const url = new URL(dest);
  return (
    url.origin === new URL(cfg.app.base_url).origin &&
    page.url().split(/[?#]/, 1)[0] === url.origin + url.pathname
  );
}
