import { HostError } from "./_profile.ts";

export const LOGIN_LIMIT = 540000;
const timeout = () => new HostError("Login timed out.");
const signals = ["SIGINT", "SIGTERM", "SIGHUP"] as const;

const time = { now: () => performance.now(), setTimeout, clearTimeout };
export class Login {
  readonly #clock: typeof time;
  readonly #end: number;
  readonly #controller = new AbortController();
  readonly signal = this.#controller.signal;
  readonly #timer: NodeJS.Timeout;
  cancel = () => this.#controller.abort(new HostError("Login cancelled."));
  constructor(ms: number, external?: AbortSignal, clock = time) {
    this.#clock = clock;
    this.#end = clock.now() + Math.min(LOGIN_LIMIT, ms);
    this.#timer = clock.setTimeout(
      () => this.#controller.abort(timeout()),
      Math.max(1, this.#end - this.#clock.now()),
    );
    for (const name of signals) process.on(name, this.cancel);
    external?.addEventListener("abort", this.cancel, { once: true, signal: this.signal });
    if (external?.aborted) this.cancel();
  }
  remaining() {
    this.signal.throwIfAborted();
    const ms = Math.floor(this.#end - this.#clock.now());
    if (ms <= 0) throw timeout();
    return ms;
  }
  async wait<T>(work: Promise<T>) {
    const interrupted = Promise.withResolvers<never>();
    const stop = () => interrupted.reject(this.signal.reason);
    this.signal.addEventListener("abort", stop);
    if (this.signal.aborted) stop();
    try {
      return await Promise.race([work, interrupted.promise]);
    } finally {
      this.signal.removeEventListener("abort", stop);
    }
  }
  close() {
    this.#clock.clearTimeout(this.#timer);
    for (const name of signals) process.off(name, this.cancel);
    this.cancel();
  }
}
