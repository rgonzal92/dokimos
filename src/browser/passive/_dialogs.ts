import type { Dialog } from "playwright-core";
import { fence, mask } from "../../core/sanitize.ts";
import { bounded } from "../_timeout.ts";

type Expected = {
  accept: boolean;
  text: string;
  state: "set" | "open" | "met" | "missed";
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
  #rows: string[] = [];
  readonly #count: (kind: string, text?: string) => void;
  readonly #idle: () => boolean;
  constructor(count: (kind: string, text?: string) => void, idle: () => boolean) {
    this.#count = count;
    this.#idle = idle;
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
    this.#answer(dialog, this.#expected?.state === "open" ? this.#expected : undefined);
  };
  stray = (dialog: Dialog) => {
    this.#answer(dialog);
  };
  #answer(dialog: Dialog, expected?: Expected) {
    const type = dialog.type();
    const met = !!expected && fold(dialog.message()).includes(expected.text);
    if (expected) expected.state = met ? "met" : "missed";
    expected?.shown.resolve();
    const accept = met && expected.accept;
    this.#count(met ? "dialog_expected" : "dialog", met ? "" : `dialog ${type}`);
    const row = `${this.#idle() ? "between calls " : ""}${type} ${accept ? "accepted" : "dismissed"}: ${redact(dialog.message())}`;
    if (this.#rows.length < 20) this.#rows.push(fence(row));
    const reply = type === "prompt" ? dialog.defaultValue() : undefined;
    void (accept ? dialog.accept(reply) : dialog.dismiss()).catch(() => {});
  }
  async appeared(ms: number) {
    if (this.#expected?.state !== "open") return false;
    return bounded(this.#expected.shown.promise, ms).then(
      () => true,
      () => false,
    );
  }
  finish() {
    const state = this.#expected?.state;
    this.#expected = undefined;
    if (state === "open") this.#count("dialog_missing");
    return state !== "missed";
  }
  take() {
    const rows = this.#rows;
    this.#rows = [];
    return rows;
  }
}
