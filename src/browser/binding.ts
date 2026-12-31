import type { Locator, Page } from "playwright-core";
import { type loadConfig, pageLabel, safeMarkerSelector, trustedEnvironment } from "../core/config.ts";
import { matchesCasePage, type RouteMapping } from "../core/endpoints.ts";
import type { JourneyStep } from "../core/journey.ts";
import { interaction } from "../core/operations.ts";
import { type Batch, type Decision, type Live, type Observation, sampleId } from "../core/report/index.ts";
import type { Stability } from "../core/stability.ts";
import type { Capture } from "../store/report-images.ts";
import { ApprovalError, type Approvals, type Preparation, withinEnvironment } from "./approval.ts";
import {
  type AccessibilityCheck,
  type ApiCheck,
  type ApiResult,
  HealthError,
  type Monitor,
  type ScanResult,
} from "./passive/index.ts";
import type { Act, PointerGate, Step } from "./types.ts";
import type { View } from "./ui/index.ts";

type Marker = [string, string];
type Change = {
  target: Preparation;
  authority: Approvals;
  grants: Record<string, string>;
  observedVersion?: string;
  ownership?: Observation["ownership"];
};
export type Observed =
  | { api: ApiCheck; status: (result: ApiResult) => void; accessibility?: never; measured?: never }
  | {
      accessibility: AccessibilityCheck;
      scanned: (result: ScanResult) => void;
      api?: never;
      measured?: never;
    }
  | { api?: never; accessibility?: never; measured?: (result: Stability) => void };
export type Binding = Observed & {
  id: string;
  pages: string[];
  expected_http?: number;
  expected_http_method?: string;
  expected_http_path?: string;
  change?: Change;
  checks?: { transitionRead: boolean; batch: Batch; decision: Decision; verified?: boolean };
  // The run journal must commit this claim before any action. A stopped attempt is consumed.
  claim: (operations: string[]) => boolean;
  captured?: (image: Capture) => void;
  memoryFrame?: Awaited<ReturnType<View["memoryFrame"]>>;
  frameKey?: string;
  field?: Parameters<View["withBinding"]>[3];
  claimed?: boolean;
  interrupted?: boolean;
  sessionMismatch?: boolean;
  recorded?: (journey: JourneyStep[], url: string) => void;
  diagnostics?: (observed: Pick<ReturnType<Monitor["take"]>, "details" | "dropped" | "raw">) => void;
};
function ensure(
  valid: unknown,
  message = "The selected record or verified scope changed. Stop and verify.",
): asserts valid {
  if (!valid) throw new ApprovalError(message);
}
async function verify(
  root: Locator,
  markers: Marker[],
  { row, session }: { row?: boolean; session?: Binding } = {},
) {
  const valid = markers.every(([selector]) => safeMarkerSelector.test(selector));
  ensure(valid);
  const matched = (await matching(root, markers, row)).every(Boolean);
  if (!matched && session?.claimed && session.accessibility) {
    session.sessionMismatch = true;
    throw new HealthError("Account, scope or role changed. Stop the run and verify the session.");
  }
  ensure(matched);
}
export async function matching(root: Locator, markers: Marker[], row = false) {
  ensure(markers.length <= 20 && new Set(markers.map((m) => m[0])).size === markers.length);
  for (const [, label] of markers) ensure(pageLabel(label));
  return root.evaluate(
    (root, { markers, row }) => {
      const field = "input,textarea,select,option,[contenteditable],[role=textbox],[role=spinbutton]";
      const seen = new Set<Element>();
      return markers.map(([selector, value], i) => {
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
}
async function verifyOrigin(frame: Locator, expected?: string) {
  if (expected)
    ensure(
      (await frame.count()) === 1 &&
        (await frame.evaluate((el) => el.ownerDocument.location.origin, undefined, { timeout: 500 })) ===
          expected,
    );
}
async function inFrame(frame: Locator, row: Locator) {
  const handle = await row.elementHandle({ timeout: 500 });
  try {
    ensure(await frame.evaluate((body, el) => body.contains(el), handle, { timeout: 500 }));
  } finally {
    await handle.dispose();
  }
}
function sameGrants(change: Change) {
  const grants = change.authority.authorize(change.target);
  ensure(
    Object.keys(grants).length === Object.keys(change.grants).length &&
      Object.entries(grants).every(([effect, value]) => change.grants[effect] === value),
    "Approval changed. Stop before acting.",
  );
}

async function ownedResult(frame: Locator, change: Change) {
  const { live, record } = change.target;
  const {
    prepare: { ownership, after },
  } = live;
  ensure(ownership);
  const [selector, operation] = ownership.receipt;
  await verify(frame, [ownership.receipt]);
  if (ownership.kind === "cleanup") {
    const [key, label] = live.identity;
    ensure(
      !(await frame
        .locator(key)
        .evaluateAll((nodes, value) => nodes.some((node) => node.textContent?.trim() === value), label)),
    );
    return { kind: ownership.kind, record_id: record, version: ownership.version[1], operation };
  }
  const result = frame.locator(selector).locator("xpath=..");
  const read = async (key: string) => {
    ensure(safeMarkerSelector.test(key));
    const value = (await result.locator(key).innerText({ timeout: 500 })).trim();
    ensure(pageLabel(value));
    return value;
  };
  const record_id = await read(ownership.identity);
  const version = await read(ownership.version);
  await verify(
    result,
    [
      [ownership.identity, record_id],
      [ownership.version, version],
      [live.state[0], after],
      ownership.receipt,
    ],
    { row: true },
  );
  return { kind: ownership.kind, record_id, version, operation };
}
async function readSharedVersion(
  root: Locator,
  shared: NonNullable<Preparation["live"]["prepare"]["shared"]>,
) {
  const [sel, before] = shared.version;
  ensure(safeMarkerSelector.test(sel));
  const observed = (await root.locator(sel).innerText({ timeout: 500 })).trim().replace(/\s+/g, " ");
  ensure(
    observed &&
      observed !== before &&
      (!shared.after_version || observed === shared.after_version) &&
      pageLabel(observed),
  );
  return observed;
}

export async function exploration(
  page: Page,
  workspace: string,
  cfg: ReturnType<typeof loadConfig>,
  step: Step,
  destination?: string,
) {
  if (step.op === "check" || step.op === "wait") return;
  const mode = trustedEnvironment(workspace, cfg);
  const base = new URL(cfg.app.base_url);
  const current = new URL(page.url());
  if (destination) ensure(withinEnvironment(base, new URL(destination)));
  if (mode === "isolated") {
    ensure(withinEnvironment(base, current) || current.href === "about:blank");
    return;
  }
  const start = cfg.start_check;
  if (
    mode &&
    current.href === "about:blank" &&
    destination === new URL(start?.path ?? base.href, base).href &&
    step.op === "goto" &&
    !step.dialog
  )
    return;
  ensure(
    mode === "read_only" && start?.account && start.role && withinEnvironment(base, current),
    "Gesture held. Verify a trusted isolated environment, read-only session or exact effect approval.",
  );
  ensure(!cfg.policy.scope || start.context_markers?.scope?.[1] === cfg.policy.scope);
  ensure(!cfg.policy.role || start.role[1] === cfg.policy.role);
  await verify(page.locator("body"), [
    start.account,
    start.role,
    ...Object.values(start.context_markers ?? {}),
  ]);
}

export class DispatchGuard {
  readonly #page: Page;
  readonly #view: View;
  readonly #monitor: Monitor;
  readonly #route: (url?: string) => string | null;
  readonly explore: (step: Step, destination?: string) => Promise<void>;
  readonly #frameRoutes: readonly RouteMapping[];
  constructor(
    page: Page,
    view: View,
    monitor: Monitor,
    route: (url?: string) => string | null,
    frameRoutes: readonly RouteMapping[],
    explore: (step: Step, destination?: string) => Promise<void>,
  ) {
    this.#page = page;
    this.#view = view;
    this.#monitor = monitor;
    this.#route = route;
    this.#frameRoutes = frameRoutes;
    this.explore = explore;
  }
  async #record(cmd: Act, change: Change, after: boolean) {
    const { target: p, authority } = change;
    const { live, row } = p;
    const { prepare: c } = live;
    const step = cmd.steps[0];
    ensure(p.batch === cmd.run_id && !cmd.burst && cmd.steps.length === 1 && step?.op === "click");
    ensure(
      step.scope === row &&
        step.target === `role:${c.control_role ?? "button"}:${c.button}` &&
        !step.save_as &&
        cmd.snapshot_id === p.snapshot_id,
    );
    ensure(this.#route() === live.route && authority.appliesTo(this.#page.url()));
    const body = this.#page.locator("body");
    await verify(body, [live.account, live.role, ...Object.values(live.context ?? {})]);
    const frame = p.frame ? await this.#view.frame(p.frame) : body;
    ensure(!!live.frame_origin === !!p.frame && (!p.frame || /^s\d+:f\d+$/.test(p.frame)));
    await verifyOrigin(frame, live.frame_origin);
    await verify(frame, [live.ready, ...(live.flags ?? []), ...(live.settings ?? [])]);
    if (c.ownership) {
      if (after) {
        change.ownership = await ownedResult(frame, change);
        return;
      }
      ensure(safeMarkerSelector.test(c.ownership.receipt[0]));
      ensure((await frame.locator(c.ownership.receipt[0]).count()) === 0);
    }
    if (!after) await this.#view.validate(row);
    const root = this.#view.root(row);
    await inFrame(frame, root);
    if (c.ownership?.kind === "cleanup") await verify(root, [c.ownership.version]);
    if (after && c.shared) change.observedVersion = await readSharedVersion(root, c.shared);
    await verify(root, authority.markers(p, after, change.observedVersion), { row: true });
    if (!after) {
      const control = await this.#view.inspect(step);
      ensure(control.name === c.button && control.role === (c.control_role ?? "button"));
      sameGrants(change);
    }
  }
  #target(step: Step, binding: Binding, destination?: string) {
    const url = destination ?? this.#view.address(step) ?? this.#page.url();
    const base = binding.checks?.batch.environment;
    if (base) ensure(new URL(url).origin === new URL(base).origin);
    return this.#route(url);
  }
  async #preflight(cmd: Act, binding: Binding, step = cmd.steps[0], admission = false) {
    const checks = binding.checks;
    if (!checks) return;
    const { batch: b, decision: d } = checks;
    if (b.snapshot_id) ensure(cmd.snapshot_id === b.snapshot_id, "Use the approved Snapshot.");
    if (b.navigation) {
      ensure(step && new URL(this.#page.url()).pathname === b.navigation.path);
      const info = await this.#view.inspect(step);
      ensure(info.main && !info.submits && `role:${info.role}:${info.name}` === b.navigation.target);
    }
    if (d.live && !binding.change) await this.#bound(cmd, binding, admission ? "admit" : "dispatch");
  }
  async #bound(cmd: Act, binding: Binding, phase: "admit" | "dispatch" | "after") {
    const checks = binding.checks;
    ensure(checks);
    const { batch: b, decision: d } = checks;
    const live = d.live;
    ensure(live && live.route === this.#route());
    const body = this.#page.locator("body");
    await verify(body, [live.account, live.role, ...Object.values(live.context ?? {})], { session: binding });
    const reopen =
      binding.field && cmd.steps.length === 1 && ["goto", "reload"].includes(cmd.steps[0]?.op ?? "");
    if (reopen && phase === "after") {
      binding.frameKey = binding.memoryFrame?.key;
      return;
    }
    ensure(reopen || cmd.steps.every((s) => !s.save_as && (s.scope ?? "") === (b.row || b.frame)));
    const frame = b.frame ? await this.#view.frame(b.frame) : body;
    await verifyOrigin(frame, live.frame_origin);
    await verifyComponent(frame, live, d, phase === "admit");
    if (b.frame && phase !== "admit") {
      const proof = await this.#view.memoryFrame(frame).catch(() => undefined);
      if (phase === "dispatch") {
        if (!("memoryFrame" in binding)) binding.memoryFrame = proof;
        else if (binding.memoryFrame?.key !== proof?.key) binding.memoryFrame = undefined;
      } else
        binding.frameKey =
          proof && binding.memoryFrame?.key === proof.key && binding.memoryFrame.current()
            ? proof.key
            : undefined;
    }
    if (b.row) {
      ensure(live.identity && live.state);
      if (phase !== "after") await this.#view.validate(b.row);
      const row = this.#view.root(b.row);
      await inFrame(frame, row);
      await verify(row, [live.identity, live.state], { row: true });
    }
  }
  async #verify(cmd: Act, binding: Binding, step = cmd.steps[0], admission = false, destination?: string) {
    ensure(step);
    const route = this.#target(step, binding, destination);
    const allowChild = ["check", "wait", "scroll", "goto", "back", "reload"].includes(step.op);
    ensure(
      route &&
        (binding.checks?.transitionRead ||
          binding.pages.some((p) =>
            matchesCasePage(
              p,
              route,
              allowChild,
              this.#frameRoutes,
              binding.checks?.decision.live?.frame_origin || binding.change?.target.live.frame_origin,
            ),
          )),
      "Verify this check on a Page from its case.",
    );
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
    await this.#preflight(cmd, binding, step, admission);
    if (binding.change) {
      const {
        prepare: { dialog },
      } = binding.change.target.live;
      ensure((step.dialog ?? "") === (dialog ?? ""), "Use the approved dialog answer.");
      await this.#record(cmd, binding.change, false);
    } else await this.explore(step, destination ?? this.#view.address(step));
    return route;
  }
  async #admit(cmd: Act, binding: Binding) {
    const route = await this.#verify(cmd, binding, cmd.steps[0], true);
    await this.#monitor.check();
    if (binding.change) sameGrants(binding.change);
    binding.claimed = binding.claim(cmd.steps.map((s) => s.op));
    ensure(binding.claimed, "The run changed or this batch already started. Check report RUN. Never replay.");
    this.#monitor.begin(
      cmd.run_id.slice(15),
      cmd.run_id,
      binding.checks?.batch.graphql_required,
      binding.expected_http
        ? {
            status: binding.expected_http,
            record: binding.checks?.batch.record,
            routes: binding.pages,
            path: binding.expected_http_path,
            method: binding.expected_http_method,
          }
        : undefined,
    );
    this.#view.spend(cmd.steps);
    return route;
  }
  async run(
    cmd: Act,
    binding: Binding,
    execute: () => Promise<void>,
    halted: () => boolean,
    withhold?: (step: Step) => void,
  ) {
    const initial = this.#page.url();
    const admit = () => this.#admit(cmd, binding);
    const route = binding.api ? admit : await admit();
    const samePage = () =>
      ensure(
        initial === this.#page.url() && this.#route() === route,
        "Page changed. Stop and verify. Never replay.",
      );
    const action = (dispatch?: PointerGate) =>
      this.#view.withBinding(
        (step, dest) => this.#verify(cmd, binding, step, false, dest),
        execute,
        dispatch,
        binding.field,
      );
    let scan: ScanResult | undefined;
    if (binding.api) {
      const result = await this.#monitor.observeApi(binding.api, route, { guarded: action });
      binding.status(result);
      ensure(!result.gap || halted(), "Gap: passive API status unverified. Never replay.");
    } else if (binding.accessibility) scan = await this.#monitor.scan(binding.accessibility, action);
    else if (binding.measured)
      binding.measured(
        await this.#monitor.stability(measuredAction(cmd, action, withhold), async () => {
          if (halted()) return;
          await this.#preflight(cmd, binding);
          samePage();
        }),
      );
    else await action();
    if (halted()) return scan;
    if (binding.change) await this.#record(cmd, binding.change, true);
    else if (binding.checks?.decision.live) await this.#bound(cmd, binding, "after");
    if (scan) {
      const step = cmd.steps[0];
      ensure(step?.target);
      await this.#view.validate(step.target);
      ensure((await this.#view.inspect(step)).main, "Use a current main-frame Ref.");
      samePage();
    }
    if (binding.checks) binding.checks.verified = true;
    return scan;
  }
}

function measuredAction(cmd: Act, action: () => Promise<void>, withhold?: (step: Step) => void) {
  const step = cmd.steps[0];
  ensure(step);
  return async (armed: boolean) => {
    if (armed || !interaction(step.op)) return action();
    ensure(withhold, "Stability Check could not start.");
    withhold(step);
  };
}

async function verifyComponent(frame: Locator, live: Live, d: Decision, admission: boolean) {
  const sample = d.intermittent;
  const markers = [live.ready, ...live.settings, ...live.flags, ...(live.comparison ?? [])];
  if (live.release) markers.push(live.release);
  if (sample) {
    const [sel] = sample.generation;
    const generation = sampleId(sample, d.offset);
    ensure(safeMarkerSelector.test(sel));
    if (admission)
      await frame
        .locator(sel)
        .filter({ hasText: new RegExp(`^\\s*${generation}\\s*$`) })
        .waitFor({ state: "visible", timeout: 1500 });
    markers.push([sel, generation]);
  }
  await verify(frame, markers);
}
