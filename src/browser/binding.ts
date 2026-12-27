import type { Locator, Page } from "playwright-core";
import { pageRoute } from "../core/endpoints.ts";
import { isPrivate } from "../core/sanitize.ts";
import { ApprovalError, type Approvals, type Preparation } from "./approval.ts";
import type { AccessibilityCheck, ApiCheck, ApiResult, Monitor, ScanResult } from "./passive/index.ts";
import type { Act } from "./types.ts";
import type { View } from "./ui/index.ts";

type Marker = [string, string];
type Change = {
  target: Preparation;
  authority: Approvals;
  grants: Record<string, string>;
};
type Observed =
  | { api: ApiCheck; status: (result: ApiResult) => void; accessibility?: never }
  | { accessibility: AccessibilityCheck; scanned: (result: ScanResult) => void; api?: never }
  | { api?: never; accessibility?: never };
export type Binding = Observed & {
  id: string;
  pages: string[];
  change?: Change;
  // The run journal must commit this claim before any action. A stopped attempt is consumed.
  claim: (operations: string[]) => boolean;
  diagnostics?: (observed: Pick<ReturnType<Monitor["take"]>, "details" | "dropped" | "raw">) => void;
};
function ensure(
  valid: unknown,
  message = "The selected record or staging Agency changed. Stop and verify.",
): asserts valid {
  if (!valid) throw new ApprovalError(message);
}
async function verify(root: Locator, markers: Marker[], row = false) {
  ensure(markers.length <= 20 && new Set(markers.map((m) => m[0])).size === markers.length);
  for (const [selector, label] of markers)
    ensure(
      /^[#.]?[a-zA-Z_][\w-]{0,79}$/.test(selector) && /^[\w .:/-]{1,80}$/.test(label) && !isPrivate(label),
    );
  const valid = await root.evaluate(
    (root, { markers, row }) => {
      const field = "input,textarea,select,option,[contenteditable],[role=textbox],[role=spinbutton]";
      const seen = new Set<Element>();
      return markers.every(([selector, value], i) => {
        const matches = (node: Element) =>
          node instanceof HTMLElement &&
          node.checkVisibility({ opacityProperty: true, visibilityProperty: true }) &&
          !node.closest(field) &&
          !node.querySelector(field) &&
          node.offsetWidth > 0 &&
          node.offsetHeight > 0 &&
          // biome-ignore lint/performance/useDomNodeTextContent: hidden descendants cannot confirm an approval
          node.innerText.trim().replace(/\s+/g, " ") === value;
        const hits = root.querySelectorAll(selector),
          first = hits[0];
        if (hits.length !== 1 || !first || seen.has(first) || !matches(first)) return false;
        seen.add(first);
        return (
          !row ||
          i !== 0 ||
          Array.from(root.ownerDocument.querySelectorAll(selector)).filter(matches).length === 1
        );
      });
    },
    { markers, row },
    { timeout: 1000 },
  );
  ensure(valid);
}
async function inFrame(frame: Locator, row: Locator) {
  const handle = await row.elementHandle({ timeout: 500 });
  try {
    ensure(await frame.evaluate((body, el) => body.contains(el), handle, { timeout: 500 }));
  } finally {
    await handle.dispose();
  }
}
async function needed(frame: Locator, p: Preparation) {
  const { state, prepare: c } = p.live;
  if (c.restore || c.shared) return;
  const found = await frame.evaluate(
    (el, { selector, label }) =>
      Array.from(el.querySelectorAll(selector)).some(
        // biome-ignore lint/performance/useDomNodeTextContent: hidden descendants cannot confirm an approval
        (node) => node instanceof HTMLElement && node.innerText.trim().replace(/\s+/g, " ") === label,
      ),
    { selector: state[0], label: c.after },
    { timeout: 500 },
  );
  ensure(!found, "A suitable record already exists. Verify it before preparing another.");
}
function sameGrants(change: Change) {
  const grants = change.authority.authorize(change.target);
  ensure(
    Object.keys(grants).length === Object.keys(change.grants).length &&
      Object.entries(grants).every(([effect, value]) => change.grants[effect] === value),
    "Approval changed. Stop before acting.",
  );
}

export class DispatchGuard {
  readonly #page: Page;
  readonly #view: View;
  readonly #monitor: Monitor;
  readonly #route: () => string | null;
  constructor(page: Page, view: View, monitor: Monitor, route: () => string | null) {
    this.#page = page;
    this.#view = view;
    this.#monitor = monitor;
    this.#route = route;
  }
  async #record(cmd: Act, change: Change, after: boolean) {
    const { target: p, authority } = change;
    const { live, row } = p;
    const { prepare: c } = live;
    const step = cmd.steps[0];
    ensure(p.batch === cmd.run_id && !cmd.burst && cmd.steps.length === 1 && step?.op === "click");
    ensure(
      step.scope === row &&
        step.target === `role:button:${c.button}` &&
        !step.save_as &&
        cmd.snapshot_id === p.snapshot_id,
    );
    ensure(this.#route() === live.route && authority.appliesTo(this.#page.url()));
    const body = this.#page.locator("body");
    await verify(body, [live.account, live.agency, live.role]);
    const frame = p.frame ? await this.#view.frame(p.frame) : body;
    ensure(!!live.frame_origin === !!p.frame && (!p.frame || /^s\d+:f\d+$/.test(p.frame)));
    if (live.frame_origin)
      ensure((await frame.evaluate((el) => el.ownerDocument.location.origin)) === live.frame_origin);
    await verify(frame, [live.ready, ...(live.flags ?? []), ...(live.settings ?? [])]);
    if (!after) await this.#view.validate(row);
    const root = this.#view.root(row);
    await inFrame(frame, root);
    await verify(root, authority.markers(p, after), true);
    if (!after) {
      const info = await this.#view.inspect({ ...step, op: "wait", scope: null, target: row });
      ensure(["row", "listitem"].includes(info.role));
      await needed(frame, p);
      const control = await this.#view.inspect(step);
      ensure(control.role === "button" && control.name === c.button);
      const button = root.getByRole("button", { name: c.button, exact: true });
      ensure((await button.count()) === 1 && (await button.isVisible()) && (await button.isEnabled()));
      ensure(/\b(?:On|Off)\s+v\d+\b/i.test(await button.innerText({ timeout: 500 })) === !!c.shared);
      sameGrants(change);
    }
  }
  async #admit(cmd: Act, binding: Binding) {
    const route = this.#route();
    ensure(
      route && binding.pages.some((p) => pageRoute(p) === pageRoute(route)),
      "Verify this check on a Page from its case.",
    );
    const step = cmd.steps[0];
    ensure(step);
    if (binding.accessibility || binding.api) {
      ensure(
        !binding.change &&
          !cmd.burst &&
          cmd.steps.length === 1 &&
          step.op === (binding.api ? "click" : "check"),
      );
      ensure(
        cmd.snapshot_id &&
          step.target?.startsWith(`${cmd.snapshot_id}:`) &&
          /^s\d+:(?:f\d+)?e\d+$/.test(step.target) &&
          !step.scope &&
          !step.save_as,
      );
      ensure((await this.#view.inspect(step)).main, "Use a current main-frame Ref.");
    }
    if (binding.change) await this.#record(cmd, binding.change, false);
    await this.#monitor.check();
    if (binding.change) sameGrants(binding.change);
    ensure(binding.claim(cmd.steps.map((s) => s.op)), "This batch has already started. Never replay.");
    return route;
  }
  async run(cmd: Act, binding: Binding, action: () => Promise<void>) {
    const route = await this.#admit(cmd, binding);
    if (binding.api) {
      const result = await this.#monitor.observeApi(binding.api, route, action);
      binding.status(result);
      ensure(!result.gap, "Gap: passive API status unverified. Never replay.");
    } else if (binding.accessibility) {
      const result = await this.#monitor.scan(binding.accessibility, action);
      const step = cmd.steps[0];
      if (!result.gap && step?.target) {
        await this.#view.validate(step.target);
        ensure(this.#route() === route && (await this.#view.inspect(step)).main);
      }
      return result;
    } else await action();
    if (binding.change) await this.#record(cmd, binding.change, true);
  }
}
