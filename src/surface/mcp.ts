import { once } from "node:events";
import { join } from "node:path";
import type { Readable, Writable } from "node:stream";
import { pathToFileURL } from "node:url";

import { setup } from "../store/runtime.ts";
import { content, installedBuild, type Options, object, type Payload, reply, stale } from "./_protocol.ts";
import type { Dispatch } from "./_tools.ts";

type Params = Record<string, unknown>;
function standby(params: Params, build: string) {
  const args = params.arguments;
  if (
    params.name === "browser_snapshot" &&
    object(args) &&
    args.info_only === true &&
    Object.keys(args).length === 1
  )
    return content(`${build}\nruntime=not_installed`);
  if (params.name !== "map_query" && (!build || build !== installedBuild())) return stale();
  return content("Run /dokimos:setup to prepare the plugin.", true);
}

export class Server {
  #build = installedBuild();
  #workspace: string;
  #options: Options;
  #data?: string;
  #current?: Dispatch;
  #closed = false;
  constructor(workspace: string, options: Options = {}, data?: string) {
    this.#workspace = workspace;
    this.#options = options;
    this.#data = data;
  }
  async #ready(): Promise<Dispatch | undefined> {
    if (this.#current) return this.#current;
    if (this.#closed) return;
    if (this.#data === undefined) {
      const { Dispatch } = await import("./_tools.ts");
      this.#current = new Dispatch(this.#workspace, this.#options, this.#build);
      return this.#current;
    }
    let receipt: string;
    try {
      receipt = setup([this.#data, this.#workspace, "--check"]);
    } catch {
      return;
    }
    if (!receipt.startsWith("READY ")) return;
    const runtime = join(this.#data, receipt.slice(6));
    if (!this.#build || installedBuild(runtime) !== this.#build) return;
    const source = join(runtime, "src/surface/_tools.ts");
    const installed: typeof import("./_tools.ts") = await import(pathToFileURL(source).href);
    this.#current = new installed.Dispatch(
      this.#workspace,
      {
        ...this.#options,
        plugin: join(import.meta.dirname, "../.."),
      },
      this.#build,
    );
    return this.#current;
  }
  async #call(params: Params): Promise<Payload> {
    const current = await this.#ready();
    if (this.#closed) return { result: content("Connection closed.", true) };
    if (!current) return { result: standby(params, this.#build) };
    return current.call(params);
  }
  reply(line: string | null) {
    return reply(line, (params) => this.#call(params));
  }
  async close() {
    this.#closed = true;
    await this.#current?.close();
  }
}

async function* lines(input: Readable) {
  let size = 0;
  let chunks: Buffer[] = [];
  for await (const data of input) {
    const block: Buffer = data;
    let offset = 0;
    while (offset < block.length) {
      const end = block.indexOf(10, offset);
      const piece = block.subarray(offset, end < 0 ? block.length : end);
      size += piece.length;
      if (size <= 1048576) chunks.push(piece);
      if (end < 0) break;
      yield size <= 1048576 ? Buffer.concat(chunks).toString() : null;
      offset = end + 1;
      chunks = [];
      size = 0;
    }
  }
  if (size) yield size <= 1048576 ? Buffer.concat(chunks).toString() : null;
}

export async function serve(
  server: Server,
  input: Readable = process.stdin,
  output: Writable = process.stdout,
) {
  let shutdown: Promise<void> | undefined;
  const close = () => (shutdown ??= server.close());
  function interrupt() {
    input.destroy();
    void close();
  }
  let waiting = 0;
  let next = Promise.resolve();
  const send = async (line: string | null, busy = false) => {
    if (shutdown) return;
    const response = await (busy ? reply(line, null) : server.reply(line));
    if (!shutdown && response && !output.write(`${JSON.stringify(response)}\n`)) await once(output, "drain");
    if (!busy) waiting--;
  };
  process.once("SIGTERM", interrupt);
  process.once("SIGINT", interrupt);
  const disconnect = () => {
    void close();
  };
  input.once("end", disconnect);
  output.once("error", interrupt);
  try {
    for await (const line of lines(input)) {
      if (waiting >= 16) {
        await send(line, true);
        continue;
      }
      next = next.then(() => send(line)).catch(interrupt);
      waiting++;
    }
    await next;
  } finally {
    process.off("SIGTERM", interrupt);
    process.off("SIGINT", interrupt);
    input.off("end", disconnect);
    output.off("error", interrupt);
    await close();
  }
}
if (import.meta.main) {
  const [data = process.env.CLAUDE_PLUGIN_DATA ?? "", workspace = process.cwd()] = process.argv.slice(2);
  try {
    await serve(new Server(workspace, {}, data));
  } catch {
    process.exitCode = 1;
  }
}
