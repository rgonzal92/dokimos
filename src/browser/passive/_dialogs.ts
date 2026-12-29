import type { Dialog, Page } from "playwright-core";
import { clean, fence, mask } from "../../core/sanitize.ts";
import { bounded, clock, dispatchWindow } from "../_timeout.ts";
import { HealthError } from "./_health.ts";

type Operation = { done: PromiseWithResolvers<void>; stop: PromiseWithResolvers<never> };
const blocked =
  "The browser did not confirm the dialog answer and is still blocked. Inspect the page, then close the browser or request shared release. Never replay.";

type Expected = {
  accept: boolean;
  text: string;
  state: "set" | "open" | "answered";
  shown: PromiseWithResolvers<void>;
};
const fold = (text: string) => text.replace(/\s+/g, " ").trim().toLowerCase();
function redact(text: string) {
  return mask(text)
    .replace(/\S+@\S+/g, "[masked]")
    .replace(/\(?\d[\d\s().+/-]{4,}\d|[0-9a-f]{16,}/gi, (found) =>
      found.replace(/\D/g, "").length < 6 || /^\d{4}-\d\d-\d\d$/.test(found) ? found : "[masked]",
    )
    .replace(/\s+/g, " ")
    .slice(0, 200);
}
export class Dialogs {
  #expected?: Expected;
  readonly #page: Page;
  readonly #clock: typeof clock;
  #operation?: Operation;
  #checking?: Promise<void>;
  #blocked = false;
  #rows: string[] = [];
  readonly #pending = new Set<(confirmed: boolean) => void>();
  #drained?: PromiseWithResolvers<void>;
  readonly #limit: number;
  #issue?: "unconfirmed" | "mismatch" | "idle";
  readonly #count: (kind: string, text?: string) => void;
  readonly #idle: () => boolean;
  constructor(
    page: Page,
    limit: number,
    count: (kind: string, text?: string) => void,
    idle: () => boolean,
    time = clock,
  ) {
    this.#page = page;
    this.#clock = time;
    this.#limit = limit;
    this.#count = count;
    this.#idle = idle;
  }
  get undrained() {
    return this.#blocked ? blocked : "";
  }
  requireReady() {
    if (this.#blocked) throw new HealthError(blocked);
  }
  get settling() {
    return this.pending ? this.pending.then(() => this.#checking) : this.#checking;
  }
  async during<T>(work: () => Promise<T>) {
    if (this.#checking) await this.#checking;
    this.requireReady();
    const operation = { done: Promise.withResolvers<void>(), stop: Promise.withResolvers<never>() };
    this.#operation = operation;
    let value: T;
    try {
      value = await Promise.race([work(), operation.stop.promise]);
    } finally {
      this.#operation = undefined;
      operation.done.resolve();
      if (!this.#blocked && this.pending) await this.pending;
      if (this.#checking) await this.#checking;
    }
    this.requireReady();
    return value;
  }
  #failed(page: Page) {
    if (this.#blocked || this.#checking) return;
    this.#checking = this.#drain(page, this.#operation).finally(() => {
      this.#checking = undefined;
    });
  }
  async #drain(page: Page, operation?: Operation) {
    const end = this.#clock.now() + dispatchWindow;
    const active = Promise.all([operation?.done.promise, page.isClosed() || page.evaluate(() => true)]);
    try {
      await bounded(active, dispatchWindow, undefined, this.#clock);
    } catch {
      const remaining = Math.ceil(end - this.#clock.now());
      if (remaining > 0) await this.#clock.sleep(remaining);
      this.#blocked = true;
      operation?.stop.reject(new HealthError(blocked));
    }
  }
  expect(rule?: string | null) {
    const [action, ...text] = rule?.split("=") ?? [];
    this.#expected = action
      ? {
          accept: action === "accept",
          text: fold(text.join("=")),
          state: "set",
          shown: Promise.withResolvers(),
        }
      : undefined;
  }
  arm(active: boolean) {
    const [from, to] = active ? (["set", "open"] as const) : (["open", "set"] as const);
    if (this.#expected?.state === from) this.#expected.state = to;
  }
  handle = (dialog: Dialog) => {
    void this.#answer(dialog, this.#expected?.state === "open" ? this.#expected : undefined);
  };
  stray = (dialog: Dialog) => {
    void this.#answer(dialog);
  };
  get issue() {
    return this.#issue;
  }
  get pending() {
    return this.#drained?.promise;
  }
  #expire() {
    for (const finish of this.#pending) finish(false);
  }
  #track(record: (confirmed: boolean) => void) {
    if (!this.#drained) {
      const drained = Promise.withResolvers<void>();
      this.#drained = drained;
      void bounded(drained.promise, this.#limit, undefined, this.#clock).catch(() => {
        if (this.#drained === drained) this.#expire();
      });
    }
    const finish = (confirmed: boolean) => {
      if (!this.#pending.delete(finish)) return;
      record(confirmed);
      if (!this.#pending.size) {
        this.#drained?.resolve();
        this.#drained = undefined;
      }
    };
    this.#pending.add(finish);
    return finish;
  }
  async #answer(dialog: Dialog, expected?: Expected) {
    const type = dialog.type();
    const message = dialog.message();
    const reply = type === "prompt" ? dialog.defaultValue() : undefined;
    const met = !this.#issue && !!expected && fold(message).includes(expected.text);
    if (expected) expected.state = "answered";
    expected?.shown.resolve();
    const accept = met && expected.accept;
    const idle = this.#idle();
    const prefix = `${idle ? "between calls " : ""}${type}`;
    const index = this.#rows.length;
    if (index < 20) this.#rows.push(fence(`${prefix} answer unconfirmed`));
    const finish = this.#track((confirmed) => {
      const kind = confirmed && met ? "dialog_expected" : "dialog";
      this.#count(idle ? `unassigned_${kind}` : kind, kind === "dialog" ? `dialog ${type}` : "");
      if (!confirmed) {
        this.#issue = idle || this.#issue === "idle" ? "idle" : "unconfirmed";
        this.#failed(dialog.page() ?? this.#page);
        return;
      }
      if (expected && !met) this.#issue ??= "mismatch";
      if (index < 20) {
        const text =
          reply && fold(clean(message)).includes(fold(clean(reply))) ? "[masked]" : redact(message);
        this.#rows[index] = fence(`${prefix} ${accept ? "accepted" : "dismissed"}: ${text}`);
      }
    });
    try {
      if (accept) await dialog.accept(reply);
      else await dialog.dismiss();
    } catch {
      return finish(false);
    }
    finish(true);
  }
  async appeared() {
    if (this.#expected?.state !== "open") return false;
    return bounded(this.#expected.shown.promise, this.#limit, undefined, this.#clock).then(
      () => true,
      () => false,
    );
  }
  async finish() {
    if (this.pending) await this.pending;
    const state = this.#expected?.state;
    this.#expected = undefined;
    if (state === "open") this.#count("dialog_missing");
    return !this.#issue;
  }
  take() {
    this.#expire();
    this.#expected = undefined;
    const rows = this.#rows;
    this.#rows = [];
    if (this.#issue !== "idle") this.#issue = undefined;
    return rows;
  }
}
