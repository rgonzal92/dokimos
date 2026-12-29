import type { ElementHandle, Frame, Locator, Page } from "playwright-core";
import { SHORT_REF } from "../../core/models.ts";
import { capLines, evidenceText, fence } from "../../core/sanitize.ts";
import { routeHash } from "../_capture.ts";
import type { Act, Snapshot, Step } from "../types.ts";
import { changes } from "./_compact.ts";
import { Documents } from "./_documents.ts";
import { entered, identities, type Row, render, type Token, type Tree } from "./_tree.ts";
import { StaleError, UiError } from "./_types.ts";
export const ref = /^s\d+:(?:f\d+(?:e\d+)?|e\d+)$/;
export const passive = (step: Step) => ["wait", "check", "field_state"].includes(step.op);
function address(frame: Frame) {
  const url = URL.parse(frame.url());
  return url ? url.origin + url.pathname + routeHash(url.hash) : "";
}
export type PinnedAddress = () => readonly Frame[];
export async function pinAddress(node: ElementHandle): Promise<PinnedAddress> {
  const frames: Frame[] = [];
  for (let frame = await node.ownerFrame(); frame; frame = frame.parentFrame()) {
    if (frames.length > 8) throw new UiError("Too many nested frames. Take a fresh Snapshot.");
    frames.push(frame);
  }
  const root = frames.at(-1);
  if (!root || root !== root.page().mainFrame())
    throw new UiError("Frame unavailable. Take a fresh Snapshot.");
  const paths = frames.map(address);
  return () => {
    if (
      frames.some(
        (frame, i) =>
          frame.isDetached() ||
          address(frame) !== paths[i] ||
          frame.parentFrame() !== (frames[i + 1] ?? null),
      )
    )
      throw new StaleError("Page changed. Take a fresh Snapshot.");
    return frames;
  };
}
function qualifyScope(cmd: Snapshot) {
  const { scope, snapshot_id: id } = cmd;
  if (!scope) return scope;
  if (SHORT_REF.test(scope)) {
    if (!id || !/^s\d+$/.test(id)) throw new UiError("Use snapshot_id with a short Ref.");
    return `${id}:${scope}`;
  }
  if (id && !scope.startsWith(`${id}:`)) throw new UiError("Use one snapshot per call.");
  return scope;
}
export class Refs {
  readonly page: Page;
  readonly documents: Documents;
  readonly #nextId: () => number;
  #ids = new Map<string, string>();
  #pending?: Map<string, string>;
  #generation = "";
  readonly #issued = new Set<string>();
  #paths = new Map<Frame, string>();
  #previous = "";
  #reason = "";
  #rows: ReturnType<typeof render> = [];
  #refs = new Map<string, Token>();
  #frames = new Map<string, string>();
  #cursors = new Map<string, number>();
  #cancelled = new Set<string>();
  #scrolls = 0;
  #dirty = false;
  #full = false;
  #navigation = -1;
  #preview?: { text: string; limit: number };
  constructor(page: Page, next: () => number, forget: () => Promise<void>) {
    this.page = page;
    this.#nextId = next;
    this.documents = new Documents(page, (frame) => {
      if (frame === this.page.mainFrame()) this.#scrolls = 0;
      this.clear();
      void forget();
    });
  }
  mint() {
    const id = this.#nextId();
    if (id > 9999999999999) throw new UiError("Snapshot generations exhausted. Reconnect.");
    this.#issued.add(`s${id}`);
    return `s${id}`;
  }
  get newest() {
    return [...this.#issued].at(-1) ?? "";
  }
  accepts(id: string) {
    return this.#issued.has(id);
  }
  forget() {
    this.#issued.clear();
  }
  clear(reason = "frame navigated") {
    if (this.#generation) {
      this.#previous = this.#generation;
      this.#reason = reason;
    }
    this.#generation = "";
    this.#pending = undefined;
    this.#rows = [];
    this.#navigation = -1;
    this.#refs.clear();
    this.#ids.clear();
    this.#frames.clear();
    this.#preview = undefined;
    this.#cursors.clear();
    this.#cancelled.clear();
  }
  #invalid(token: string, cursor = false, absent = false) {
    const generation = token.split(":")[0];
    const current = !!generation && generation === this.#generation;
    const reason = generation === this.#previous ? this.#reason : "unknown";
    const newest = [...this.#cursors].sort((a, b) => b[1] - a[1])[0]?.[0];
    if (cursor) {
      const why = current ? (this.#cancelled.has(token) ? "cancelled by action" : "never issued") : reason;
      return new UiError(
        `Invalid cursor (${why}). ${newest ? `Newest cursor=${newest}. Use it alone or take` : "Take"} a new snapshot.`,
      );
    }
    const hint = absent
      ? "Use a stable selector in the verified scope."
      : newest
        ? `Read cursor=${newest}.`
        : "Take a new snapshot.";
    const text = `Current snapshot=${this.#generation || "none"}. ${hint}`;
    return current
      ? new UiError(`Unlisted token. ${text}`)
      : new StaleError(`Stale reference (${reason}). ${text}`);
  }
  resolve(target: string, absent = false) {
    const item = this.#refs.get(target);
    if (item) return { token: item, element: this.page.getByRef(item.raw) };
    if (this.#frames.has(target)) throw new UiError("Put the frame in scope and use an explicit selector.");
    if (ref.test(target) || SHORT_REF.test(target)) throw this.#invalid(target, false, absent);
  }
  root(scope?: string | null, owner = false): Page | Locator {
    if (scope == null) return this.page;
    const frame = this.#frames.get(scope);
    if (frame) return this.page.getByRef(frame).contentFrame().locator("body");
    const item = this.resolve(scope);
    if (!item) throw new UiError("Unsupported scope. Use a listed frame or subtree Ref.");
    if (!owner && item.token.role === "iframe")
      throw new UiError("Iframe owner. Use the separate frame scope beside iframe.");
    return item.element;
  }
  #requireScroll() {
    if (this.#scrolls >= 5) throw new UiError("Five-scroll limit reached. Report remaining rows as unknown.");
  }
  async frame(ref: string) {
    await this.validate([{ op: "wait", scope: ref, target: null }]);
    const root = this.root(ref);
    if (!("elementHandle" in root) || !(await root.isVisible()))
      throw new UiError("Use a Ref in a visible frame.");
    if (this.#frames.has(ref)) return root;
    const node = await root.elementHandle();
    try {
      const owner = await node.ownerFrame();
      if (!owner) throw new UiError("Frame changed.");
      return owner.locator("body");
    } finally {
      await node.dispose();
    }
  }
  async scroll(scope: string) {
    this.#requireScroll();
    const root = this.root(scope);
    if (
      !("elementHandle" in root) ||
      !(await root.evaluate((el) => {
        const frame = el === document.body;
        const box = frame ? document.scrollingElement : el;
        if (!box || (!frame && !["scroll", "auto"].includes(getComputedStyle(box).overflowY))) return false;
        const prior = box.scrollTop;
        box.scrollBy({ top: box.clientHeight, behavior: "instant" });
        return box.scrollTop > prior;
      }))
    )
      throw new UiError("No scroll movement. Check the region or end of content.");
    this.#scrolls++;
    this.clear("scrolled");
  }
  async reveal(node: ElementHandle) {
    this.#requireScroll();
    await node.evaluate(
      (el) =>
        el instanceof Element &&
        el.scrollIntoView({ block: "center", inline: "center", behavior: "instant" }),
    );
    this.#scrolls++;
  }
  async search(scope: string, owner = false) {
    const el = this.root(scope, owner);
    if (!("elementHandle" in el) || this.#frames.has(scope)) return el;
    const links = await el.evaluate((e) =>
      [e.getAttribute("aria-controls"), e.getAttribute("aria-owns")].filter(Boolean),
    );
    const id = links[0];
    if (!links.length) return el;
    if (!id || new Set(links).size !== 1 || !/^[\w:.-]{1,128}$/.test(id))
      throw new UiError("Ambiguous opener panel. Take a new snapshot.");
    const target = el.locator("xpath=ancestor-or-self::html").locator(`[id="${id}"]`);
    if ((await target.count()) !== 1 || !(await target.isVisible()))
      throw new UiError("Expected one visible opener panel. Take a new snapshot.");
    return target;
  }
  async read() {
    const whole = (await this.page.ariaSnapshotJSON({ mode: "ai" })) as Tree;
    identities(whole);
    return whole;
  }
  edit(step: Step, checked: Awaited<ReturnType<Refs["validate"]>>) {
    const token = this.#refs.get(step.target ?? "");
    if (!token || !checked || !["fill", "select"].includes(step.op)) return;
    const { tree, seen: before } = checked;
    return (value: string) => {
      const predicted = entered(tree, token.raw, value);
      if (!predicted) return;
      this.#pending = new Map([...predicted].filter(([id]) => this.#ids.get(id) === before.get(id)));
    };
  }
  #confirm(seen: Map<string, string>) {
    if (!this.#pending) return;
    for (const [ref, digest] of this.#pending) if (seen.get(ref) === digest) this.#ids.set(ref, digest);
    this.#pending = undefined;
  }
  async validate(steps: Step[]) {
    const required = new Map<string, boolean>();
    await this.documents.check();
    for (const step of steps) {
      this.root(step.scope, step.op === "eval");
      if (step.scope) required.set(step.scope, true);
      if (step.op === "eval" || step.op === "goto" || !step.target) continue;
      const item = this.resolve(
        step.target,
        step.op === "check" && /^(hidden|count=0+)$/.test(step.value ?? ""),
      );
      if (step.op === "field_state") continue;
      if (item)
        required.set(
          step.target,
          !!required.get(step.target) ||
            !(step.op === "check" && /^(hidden|count=0+)$/.test(step.value ?? "")),
        );
      if (item && step.scope) throw new UiError("Use the reference alone. It already includes its scope.");
    }
    if (!required.size) return;
    this.#sameAddress([...required.keys()]);
    const tree = (await this.page.ariaSnapshotJSON({ mode: "ai" })) as Tree;
    const seen = identities(tree);
    this.#confirm(seen);
    await this.documents.check();
    for (const [token, needed] of required) {
      const raw = this.#frames.get(token) ?? this.#refs.get(token)?.raw;
      if (
        !raw ||
        ((needed || seen.has(raw)) && (!this.#ids.has(raw) || this.#ids.get(raw) !== seen.get(raw)))
      )
        throw new StaleError("Stale reference (changed). Take a fresh Snapshot.");
    }
    return { tree, seen };
  }
  #sameAddress(tokens: string[]) {
    const framed = tokens.some((token) => token.includes(":f"));
    for (const [frame, path] of this.#paths)
      if ((framed || !frame.parentFrame()) && address(frame) !== path)
        throw new StaleError("Stale reference (address changed). Take a fresh Snapshot.");
  }
  async begin(cmd: Act) {
    await this.validate(
      cmd.scope ? [...cmd.steps, { op: "eval", target: null, scope: cmd.scope }] : cmd.steps,
    );
  }
  spend(steps: Step[]) {
    if (steps.every(passive)) return;
    if (this.#dirty) this.#navigation = -1;
    this.#dirty = true;
    this.#issued.clear();
    for (const key of this.#cursors.keys()) this.#cancelled.add(key);
    this.#preview = undefined;
    this.#cursors.clear();
  }
  async snapshot(cmd: Snapshot, intents: () => string[], reset: (tree: Tree) => void, compact: boolean) {
    await this.documents.check();
    if (cmd.max_lines < 1 || cmd.max_lines > 200) throw new UiError("Use 1 to 200 snapshot lines.");
    if (cmd.cursor !== null) {
      if (cmd.find !== null || cmd.scope !== null)
        throw new UiError("Invalid cursor combination. Use cursor alone.");
      const start = this.#cursors.get(cmd.cursor);
      if (start === undefined) throw this.#invalid(cmd.cursor, true);
      return this.#slice(start, cmd.max_lines);
    }
    if (cmd.find !== null && (!cmd.find.trim() || cmd.find.trim().length > 80))
      throw new UiError("Use 1 to 80 nonblank characters for find.");
    return this.#fresh(cmd, intents, reset, compact);
  }
  async #fresh(cmd: Snapshot, intents: () => string[], reset: (tree: Tree) => void, compact: boolean) {
    const scope = qualifyScope(cmd);
    if (scope) await this.validate([{ op: "eval", scope, target: null }]);
    const root = scope ? await this.search(scope, true) : this.page;
    const broadened = !!(!scope && cmd.find && this.#dirty);
    await this.documents.watch();
    const navigation = this.documents.navigation;
    const paths = new Map(this.page.frames().map((frame) => [frame, address(frame)]));
    const tree = (await root.ariaSnapshotJSON({ mode: "ai" })) as Tree;
    const whole = root === this.page ? tree : ((await this.page.ariaSnapshotJSON({ mode: "ai" })) as Tree);
    const previous = compact && this.#navigation === this.documents.navigation ? this.#rows : undefined;
    this.clear("tree replaced");
    this.#ids = identities(whole);
    this.#paths = paths;
    this.#generation = this.mint();
    const query = broadened ? "" : (cmd.find?.trim().toLowerCase() ?? "");
    this.#rows = render(tree, query);
    if (!query) this.#addHints(intents());
    if (broadened) this.#rows.unshift({ text: "Unfiltered after view change. Recheck the target." });
    this.#full = !query && !scope;
    if (this.#full) this.#dirty = false;
    await this.documents.check();
    if (!this.#generation) throw new UiError("Snapshot interrupted. Take a fresh snapshot.");
    reset(whole);
    const delta = this.#compare(previous, navigation, broadened);
    return this.#slice(0, cmd.max_lines, delta);
  }
  #compare(previous: Row[] | undefined, navigation: number, broadened: boolean) {
    if (!this.#full || broadened || this.#paths.size !== 1 || navigation !== this.documents.navigation)
      return;
    this.#navigation = navigation;
    if (previous) return changes(previous, this.#rows);
  }
  #addHints(hints: string[]) {
    if (hints.length)
      this.#rows.splice(1, 0, {
        hint: true,
        text: capLines(
          evidenceText(`Sample of names. Cached (effects unknown): ${hints.join(", ").replace(/\s+/g, " ")}`),
          { maxChars: 500 },
        ),
      });
  }
  #slice(start: number, limit: number, delta?: Row[]) {
    const head = `snapshot=${this.#generation}\n`;
    const room = 5900 - Buffer.byteLength(head + fence(""));
    const lines: string[] = [];
    const sep = limit === 1 ? " … " : "\n";
    let size = 0;
    for (let i = start; i < this.#rows.length && lines.length < limit; i++) {
      const row = this.#rows[i];
      if (!row) break;
      const more = i + 1 < this.#rows.length;
      if (more && limit > 1 && lines.length === limit - 1) break;
      const next = size + Buffer.byteLength(row.text) + Number(lines.length > 0);
      const foot = more ? `${sep}next=${this.#generation}:${i + 1}` : "";
      if (next + Buffer.byteLength(foot) > room) break;
      size = next;
      lines.push(row.text);
    }
    const partial = delta && this.#partial(delta, head, size + Buffer.byteLength(head + fence("")), limit);
    if (partial) return partial;
    let result = lines.join("\n");
    const end = start + lines.length;
    this.#issue(this.#rows.slice(start, end));
    if (end < this.#rows.length) {
      const cursor = `${this.#generation}:${end}`;
      this.#cursors.set(cursor, end);
      result += `${sep}next=${cursor}`;
    } else if (this.#full && start > 0 && size + 90 <= room && lines.length < limit)
      result += "\nScan complete for mounted accessible rows. Check footers, portals and deferred content.";
    return head + fence(result, { maxLines: limit });
  }
  expandPartial(text: string) {
    if (this.#preview?.text !== text) return text;
    const { limit } = this.#preview;
    this.#preview = undefined;
    this.#cursors.clear();
    this.#refs.clear();
    this.#frames.clear();
    return this.#slice(0, limit);
  }
  #partial(delta: Row[], head: string, bytes: number, limit: number) {
    if (delta.length + 2 <= limit) {
      const cursor = `${this.#generation}:0`;
      const partial =
        head +
        fence(["Partial changes", ...delta.map((row) => row.text), `next=${cursor}`].join("\n"), {
          maxLines: limit,
        });
      if (Buffer.byteLength(partial) * 2 <= bytes) {
        this.#preview = { text: partial, limit };
        this.#cursors.set(cursor, 0);
        this.#issue(delta);
        return partial;
      }
    }
  }
  #issue(rows: Row[]) {
    for (const { token } of rows) {
      if (!token) continue;
      const { raw, frame } = token;
      this.#refs.set(`${this.#generation}:${raw}`, token);
      if (frame) this.#frames.set(`${this.#generation}:${frame}`, raw);
    }
  }
}
