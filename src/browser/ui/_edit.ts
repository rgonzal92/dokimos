import type { ElementHandle, Frame, JSHandle } from "playwright-core";
import { mask } from "../../core/sanitize.ts";
import { personalSelectors } from "../_mask.ts";
import { clock, dispatchWindow } from "../_timeout.ts";
import {
  askProbes,
  fillProbe,
  focused,
  inputKind,
  locate,
  select,
  validityProbe,
  watch,
} from "./_editProbes.ts";
import { interactive, pathOf } from "./_probes.ts";
import { moved } from "./_records.ts";
import { bounded, read, script } from "./_script.ts";
import type { PinnedAddress } from "./_snapshot.ts";
import { UiError } from "./_types.ts";

const reject = "The field did not accept the edit. Check the value before continuing.";
type Preparation = { focus: boolean; edit?: string };
type Watch = JSHandle<{
  inspect: boolean;
  listen: (options: { edit: boolean; select: boolean; end: number }) => boolean;
  selected: () => boolean;
  segmented: () => boolean;
  skipSeparator: (ch: string) => boolean;
  finish: () => boolean;
  matches: (value: string) => boolean;
  current: (edit: boolean, selection: boolean) => boolean | null;
  position: (options: Preparation & { end: number }) => Promise<boolean>;
  stop: () => void;
}>;
async function deliver(
  node: ElementHandle,
  seen: Watch,
  mode: { edit: boolean; select: boolean },
  act: () => Promise<void>,
  deadline: () => number,
  address: PinnedAddress,
) {
  const frame = await node.ownerFrame();
  if (!frame || !(await seen.evaluate((w, p) => w.listen(p), { ...mode, end: deadline() })))
    throw new UiError(moved);
  let navigated = false,
    intact = false;
  const changed = (owner: Frame) => {
    if (owner === frame) navigated = true;
  };
  const page = frame.page();
  page.on("framenavigated", changed);
  try {
    if (address()[0] !== frame) throw new UiError(moved);
    await act();
  } finally {
    intact = await seen.evaluate((w) => w.finish()).catch(() => navigated);
    page.off("framenavigated", changed);
  }
  if (!intact)
    throw new UiError("The control changed during input. Inspect the current state. Never replay.");
}
function boundary(frames: readonly Frame[]) {
  if (frames.length < 2) return;
  const origins = frames.map((frame) => URL.parse(frame.url())?.origin);
  const origin = origins[0];
  const depth = origins.findIndex((value) => value !== origin);
  if (depth < 1 || origins.some((value) => !value || value === "null")) return;
  return { origin, depth };
}
export async function observe(
  node: ElementHandle<Element>,
  address: PinnedAddress,
  native: boolean,
  time = clock,
) {
  const end = () => time.now() + dispatchWindow;
  const cross = native ? boundary(address()) : undefined;
  const seen = (await retained(node, watch, cross)) as Watch;
  return {
    node,
    matches: (value: string) =>
      bounded(
        1000,
        seen.evaluate((w, v) => w.matches(v), value),
      ).catch(() => false),
    deliver: (edit: boolean, act: () => Promise<void>, select = edit) =>
      deliver(node, seen, { edit, select }, act, end, address),
    selected: () => seen.evaluate((w) => w.selected()),
    segmented: () => seen.evaluate((w) => w.segmented()),
    skipSeparator: (ch: string) => seen.evaluate((w, c) => w.skipSeparator(c), ch),
    active: (edit = false, selection = false) => active(node, seen, edit, selection, address, !!cross),
    async position(options: Preparation) {
      if (!(await seen.evaluate((w, p) => w.position(p), { ...options, end: end() })))
        throw new UiError(moved);
    },
    stop() {
      void seen
        .evaluate((w) => w.stop())
        .catch(() => {})
        .then(() => seen.dispose())
        .catch(() => {});
    },
  };
}
async function active(
  node: ElementHandle,
  seen: Watch,
  edit: boolean,
  selection: boolean,
  address: PinnedAddress,
  cross: boolean,
) {
  const frames = address();
  if ((await node.ownerFrame()) !== frames[0]) throw new UiError(moved);
  let held = true;
  for (const [index, frame] of frames.entries()) {
    const parent = frames[index + 1];
    if (!parent) break;
    const owner = await frame.frameElement();
    try {
      if (cross && (await owner.contentFrame()) !== frame) throw new UiError(moved);
      const origin = cross ? new URL(parent.url()).origin : undefined;
      const outer = await read(owner, focused, { origin });
      if (outer == null) throw new UiError("Frame unavailable. Take a fresh Snapshot.");
      held &&= outer === true;
    } finally {
      await owner.dispose();
    }
  }
  const check = (inspect: boolean) =>
    seen.evaluate((w, p) => (p.inspect && w.inspect ? "inspect" : w.current(p.edit, p.selection)), {
      inspect,
      edit,
      selection,
    });
  let current = await check(true);
  if (current === "inspect") {
    if (await bounded(2000, hasShadow(node)))
      throw new UiError("Cannot verify focus inside this control. Use the field itself.");
    current = await check(false);
  }
  address();
  if (current == null) throw new UiError("Control unavailable. Take a fresh Snapshot.");
  return held && current === true;
}
async function hasShadow(node: ElementHandle) {
  const path = await read<number[]>(node, pathOf);
  let frame = await node.ownerFrame();
  if (!Array.isArray(path) || path.length > 128 || !path.every(Number.isInteger)) throw new UiError(moved);
  for (const i of path) if (i === -2) frame = frame?.parentFrame() ?? null;
  if (!frame) throw new UiError(moved);
  const cdp = await frame.page().context().newCDPSession(frame);
  try {
    const { result } = await cdp.send("Runtime.evaluate", {
      expression: `(${locate})(${JSON.stringify(path)})`,
    });
    if (!result.objectId) return true;
    const { node: host } = await cdp.send("DOM.describeNode", {
      objectId: result.objectId,
      depth: 0,
      pierce: true,
    });
    return !!host.shadowRoots?.some((root) => root.shadowRootType !== "user-agent");
  } finally {
    await cdp.detach();
  }
}
export type Recipient = Awaited<ReturnType<typeof observe>>;
export async function fill(target: Recipient, value: string, direct: boolean, send: () => void) {
  const requested = direct ? value.trim() : value;
  await target.deliver(
    true,
    async () => {
      send();
      await target.node.fill(requested, { timeout: dispatchWindow });
    },
    !direct,
  );
  const accepted = await target.node.evaluate(
    (el, expected) => {
      if (!el.isConnected) return false;
      if (el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement) return el.value === expected;
      // biome-ignore lint/performance/useDomNodeTextContent: preserve the editable field's rendered line breaks
      return el instanceof HTMLElement && el.isContentEditable && el.innerText === expected;
    },
    requested.replace(/\r\n?/g, "\n"),
  );
  if (!accepted) throw new UiError(reject);
}
export async function typeSegmented(
  target: Recipient,
  value: string,
  type: (ch: string) => Promise<void>,
  send: () => void,
) {
  await target.deliver(
    true,
    async () => {
      send();
      for (const ch of value) {
        if (await target.skipSeparator(ch)) continue;
        await type(ch);
      }
    },
    false,
  );
}
type SegmentCallbacks = {
  focus: (target: Recipient) => Promise<((value: string) => void) | undefined>;
  type: (ch: string) => Promise<void>;
  send: () => void;
  time?: typeof clock;
};
export async function fillSegments(
  node: ElementHandle<Element>,
  value: string,
  address: PinnedAddress,
  { focus, type, send, time = clock }: SegmentCallbacks,
) {
  const handles = await node.$$("[role=spinbutton]");
  const parts = value
    .trim()
    .split(/[^0-9A-Za-z]+/)
    .filter(Boolean);
  const values = parts.length === handles.length ? parts : [value.replace(/[^0-9A-Za-z]/g, "") || value];
  try {
    for (let i = 0; i < values.length; i++) {
      const seg = handles[i];
      if (!seg) throw new UiError(moved);
      const target = await observe(seg, address, true, time);
      try {
        const confirm = await focus(target);
        await typeSegmented(target, values[i] ?? "", type, send);
        confirm?.(value);
      } finally {
        target.stop();
      }
    }
  } finally {
    await Promise.all(handles.map((h) => h.dispose().catch(() => {})));
  }
}
export async function validateInput(node: ElementHandle, value: string) {
  const kind = await read(node, inputKind, value);
  if (kind !== "direct" && kind !== "text" && kind !== "segment" && kind !== "segments")
    throw new UiError(reject);
  return kind;
}
export async function retained(node: ElementHandle, probe: string, value?: unknown) {
  const fn = await script(node, probe);
  try {
    return await node.evaluateHandle((el, args) => args.fn(el, args.value), { fn, value });
  } finally {
    await fn.dispose();
  }
}
async function selectOption(
  node: ElementHandle,
  option: { index: number; label: string; value: string },
  timeout: number,
  send: () => void,
) {
  const handle = await node.evaluateHandle((el) =>
    el instanceof Element ? (el.matches("select") ? el : el.closest("label")?.control) : null,
  );
  try {
    const select = handle.asElement();
    if (!select || timeout <= 0) throw new UiError(moved);
    send();
    await select.selectOption(option, { timeout });
    const accepted = await select.evaluate(
      (el, index) => el instanceof HTMLSelectElement && el.isConnected && el.selectedIndex === index,
      option.index,
    );
    if (!accepted) throw new UiError("The field did not accept the selection. Check it before continuing.");
  } finally {
    await handle.dispose();
  }
}
export async function choose(
  node: ElementHandle,
  value: string,
  limit: number,
  verify: () => Promise<((value: string) => void) | undefined>,
  send: () => void,
  time = clock,
) {
  const apply = await retained(node, select.replace("INTERACTIVE", interactive), value);
  try {
    const deadline = time.now() + limit;
    while (time.now() < deadline) {
      const run = (look: boolean) =>
        apply.evaluate((fn, look) => (typeof fn === "function" ? fn(look) : null), look);
      let result = await run(true);
      if (result === "ready") {
        const confirm = await verify();
        if (time.now() >= deadline) break;
        result = await run(false);
        if (Array.isArray(result)) {
          const [label, index, value] = result;
          if (typeof label !== "string" || typeof index !== "number" || typeof value !== "string") break;
          await selectOption(node, { index, label, value }, deadline - time.now(), send);
          return confirm?.(label);
        }
      }
      if (result === "ambiguous")
        throw new UiError("This choice matches multiple options. Use a unique label or value.");
      if (result === "custom")
        throw new UiError("Not a native select. Click it and select an option by Ref.");
      if (result !== "missing" && result !== "waiting") break;
      await time.sleep(50);
    }
    throw new UiError("Cannot verify the selection. Check the field and available choices.");
  } finally {
    await apply.dispose();
  }
}
type Probe = { frame: Frame; probe: JSHandle };
const validityWindowMs = 1500;
const invalidFieldError = "UI check unavailable. Check a non-sensitive form field.";

async function checkValidity(node: ElementHandle, key: string, excluded: string, time = clock) {
  const sample = () => read<boolean | null>(node, validityProbe, [excluded, key]);
  const first = await sample();
  if (first === null) throw new UiError(invalidFieldError);
  if (first) return true;
  const deadline = time.now() + validityWindowMs;
  while (time.now() < deadline) {
    await time.sleep(50);
    const current = await sample();
    if (current === null) throw new UiError(invalidFieldError);
    if (current) {
      await time.sleep(50);
      const settled = await sample();
      if (settled === null) throw new UiError(invalidFieldError);
      if (settled) return true;
    }
  }
  return false;
}

export class Edits {
  #run = "";
  readonly #excluded: string;
  constructor(maskSelectors: readonly string[]) {
    this.#excluded = [...personalSelectors, "[data-private]", "[data-sensitive]", ...maskSelectors].join(",");
  }
  readonly #probes: Probe[] = [];
  async begin(run: string) {
    const owner = run.replace(/^b\.[0-9a-f]{12}\./, "recorded:");
    if (owner === "local" || owner !== this.#run) await this.reset();
    this.#run = owner;
  }
  async reset() {
    await Promise.all(this.#probes.splice(0).map((item) => item.probe.dispose().catch(() => {})));
  }
  async remember(node: ElementHandle, value: string) {
    if (value !== mask(value) || value.length > 1000) return this.reset();
    const frame = await node.ownerFrame();
    if (!frame) return;
    const probe = await retained(node, fillProbe, [value, this.#excluded]).catch(() => null);
    if (!probe) return;
    this.#probes.unshift({ frame, probe });
    if (this.#probes.length > 20) await this.#probes.pop()?.probe.dispose();
  }
  async check(node: ElementHandle, key: string) {
    if (key === "valid" || key === "invalid") return checkValidity(node, key, this.#excluded);
    const frame = await node.ownerFrame();
    const probes = this.#probes.filter((p) => p.frame === frame).map((p) => p.probe);
    const result = await read(node, askProbes, [probes, key]);
    if (typeof result === "boolean") return result;
    throw new UiError("UI check unavailable. Fill this control in the current run first.");
  }
}
