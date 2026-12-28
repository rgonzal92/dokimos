import type { Socket } from "node:net";
import * as v from "valibot";
import { act, outcome, snapshot } from "../../core/models.ts";
import { deadline } from "./_chrome.ts";
import { LOGIN_LIMIT } from "./_login.ts";
import { HostError, LOST } from "./_profile.ts";
import { identity } from "./_registry.ts";
export const hello = v.strictObject({
  project: v.string(),
  identity: v.nullable(identity),
  challenge: v.string(),
  protocol: v.literal(2),
});
export type Hello = v.InferOutput<typeof hello>;
export const request = v.union([
  v.strictObject({ action: v.picklist(["release", "status", "reset"]) }),
  v.strictObject({
    action: v.literal("login"),
    remaining: v.pipe(v.number(), v.safeInteger(), v.minValue(1), v.maxValue(LOGIN_LIMIT)),
  }),
  v.strictObject({ action: v.literal("snapshot"), command: snapshot }),
  v.strictObject({ action: v.literal("act"), command: act }),
]);
export type Request = v.InferOutput<typeof request>;
export const reply = v.strictObject({
  ...outcome.entries,
  detach: v.optional(v.boolean(), false),
  notice: v.optional(v.boolean(), false),
});
const LIMIT = 2 * 1024 * 1024;
export const startup = 8000;
export class Wire {
  readonly socket: Socket;
  #buffer = Buffer.alloc(0);
  #wake?: () => void;
  #closed = false;
  active = false;
  constructor(socket: Socket) {
    this.socket = socket;
    socket.on("error", () => this.close());
    socket.once("close", () => this.close());
    socket.on("data", (chunk: Buffer) => {
      if (this.active || this.#buffer.length + chunk.length > LIMIT + 1) return this.close();
      this.#buffer = Buffer.concat([this.#buffer, chunk]);
      this.#wake?.();
    });
  }
  get abandoned() {
    return this.#closed || this.socket.destroyed;
  }
  begin() {
    if (this.#buffer.length || this.abandoned) throw new HostError(LOST);
    this.active = true;
  }
  close() {
    if (this.#closed) return;
    this.#closed = true;
    this.socket.destroy();
    this.#wake?.();
  }
  async send(message: unknown) {
    const data = JSON.stringify(message);
    if (this.abandoned || Buffer.byteLength(data) > LIMIT) throw new HostError(LOST);
    await deadline(
      new Promise<void>((resolve, reject) =>
        this.socket.write(`${data}\n`, (error) => (error ? reject(error) : resolve())),
      ),
      startup,
      LOST,
    );
  }
  async #read() {
    while (true) {
      const next = this.#buffer.indexOf(10);
      if (next >= 0) {
        const frame = this.#buffer.subarray(0, next);
        this.#buffer = this.#buffer.subarray(next + 1);
        return JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(frame));
      }
      if (this.abandoned) throw new HostError(LOST);
      await new Promise<void>((resolve) => {
        this.#wake = resolve;
      });
      this.#wake = undefined;
    }
  }
  async read<T extends v.GenericSchema>(schema: T, timeout = 0): Promise<v.InferOutput<T>> {
    const data = this.#read();
    return v.parse(schema, await (timeout ? deadline(data, timeout, LOST) : data));
  }
}
