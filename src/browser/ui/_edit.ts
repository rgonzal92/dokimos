import { setTimeout as wait } from "node:timers/promises";
import type { ElementHandle, Frame, JSHandle, Locator } from "playwright-core";
import { isPrivate, mask } from "../../core/sanitize.ts";
import { askProbes, fillProbe, listens, move, select } from "./_editProbes.ts";
import { interactive, pathOf } from "./_probes.ts";
import { moved } from "./_records.ts";
import { bounded, read, script } from "./_script.ts";
import { UiError } from "./_types.ts";

const reject = "The field did not accept the edit. Check the value before continuing.";
async function validator(node: ElementHandle) {
  const path = await read<number[]>(node, pathOf);
  let frame = await node.ownerFrame();
  if (!Array.isArray(path) || path.length > 128 || !path.every(Number.isInteger)) throw new UiError(moved);
  for (const i of path) if (i === -2) frame = frame?.parentFrame() ?? null;
  if (!frame) throw new UiError(moved);
  const cdp = await frame.page().context().newCDPSession(frame);
  try {
    const expression = `(${listens})(${JSON.stringify(path)})`;
    const { result } = await cdp.send("Runtime.evaluate", {
      expression,
      returnByValue: true,
      includeCommandLineAPI: true,
    });
    return result.value !== false;
  } finally {
    await cdp.detach();
  }
}
export async function checkInput(node: ElementHandle, value: string) {
  if (await bounded(2000, validator(node)))
    throw new UiError("This field checks input. Take a fresh Snapshot before filling it.");
  if ((await read(node, move, [value, true])) === "rejected") throw new UiError(reject);
}
export async function retained(node: ElementHandle, probe: string, value?: unknown) {
  const fn = await script(node, probe);
  try {
    return await node.evaluateHandle((el, args) => args.fn(el, args.value), { fn, value });
  } finally {
    await fn.dispose();
  }
}
export async function choose(
  node: ElementHandle,
  value: string,
  limit: number,
  verify: () => Promise<((value: string) => void) | undefined>,
  attempt: (active: boolean) => void,
) {
  const apply = await retained(node, select.replace("INTERACTIVE", interactive), value);
  try {
    const deadline = performance.now() + limit;
    while (performance.now() < deadline) {
      const run = (look: boolean) =>
        apply.evaluate((fn, look) => (typeof fn === "function" ? fn(look) : null), look);
      let result = await run(true);
      if (result === "ready") {
        const confirm = await verify();
        if (performance.now() >= deadline) break;
        attempt(true);
        result = await run(false);
        if (Array.isArray(result) && typeof result[0] === "string") return confirm?.(result[0]);
        attempt(false);
      }
      if (result === "ambiguous")
        throw new UiError("This choice matches multiple options. Use a unique label or value.");
      if (result === "custom")
        throw new UiError("Not a native select. Click it and select an option by Ref.");
      if (result !== "missing" && result !== "waiting") break;
      await wait(50);
    }
    throw new UiError("Cannot verify the selection. Check the field and available choices.");
  } finally {
    await apply.dispose();
  }
}
type Probe = { frame: Frame; probe: JSHandle };
export class Edits {
  #run = "";
  readonly #probes: Probe[] = [];
  async begin(run: string) {
    const owner = run.replace(/^b\.[0-9a-f]{12}\./, "recorded:");
    if (owner === "local" || owner !== this.#run) await this.reset();
    this.#run = owner;
  }
  async reset() {
    await Promise.all(this.#probes.splice(0).map((item) => item.probe.dispose().catch(() => {})));
  }
  async fill(node: ElementHandle, value: string, pinned: boolean, limit: number) {
    if (!pinned) await node.fill(value, { timeout: limit });
    else {
      const result = await bounded(limit, read(node, move, [value, false]));
      if (result !== true) throw new UiError(result === "rejected" ? reject : moved);
    }
    if (isPrivate(value) || value !== mask(value) || value.length > 1000) return this.reset();
    const frame = await node.ownerFrame();
    if (!frame) return;
    const probe = await retained(node, fillProbe, [
      value,
      "password|credential|secret|cookie|token|api.?key|session.?id|bearer|[0-9]{6,}|[0-9a-f]{16,}",
    ]).catch(() => null);
    if (!probe) return;
    this.#probes.unshift({ frame, probe });
    if (this.#probes.length > 20) await this.#probes.pop()?.probe.dispose();
  }
  async check(element: Locator, key: string) {
    const node = await element.elementHandle({ timeout: 500 });
    try {
      const frame = await node.ownerFrame();
      const probes = this.#probes.filter((p) => p.frame === frame).map((p) => p.probe);
      const result = await read(node, askProbes, [probes, key]);
      if (typeof result === "boolean") return result;
      throw new UiError("UI check unavailable. Fill this control in the current run first.");
    } finally {
      await node.dispose();
    }
  }
}
