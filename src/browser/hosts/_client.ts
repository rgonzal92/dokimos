import { spawn } from "node:child_process";
import { randomBytes } from "node:crypto";
import { once } from "node:events";
import { closeSync } from "node:fs";
import { connect, type Socket } from "node:net";
import { setTimeout as sleep } from "node:timers/promises";
import { fileURLToPath } from "node:url";
import type { Command, Outcome } from "../types.ts";
import { deadline, type Notice } from "./_chrome.ts";
import { peer, proc, requireNative } from "./_native.ts";
import {
  BLOCKED,
  BUSY,
  type Config,
  code,
  HostError,
  hold,
  LOST,
  MISMATCH,
  message,
  same,
} from "./_profile.ts";
import { current, Registry } from "./_registry.ts";
import { fail, ok } from "./_tabs.ts";
import { type Hello, type Request, reply, startup, Wire } from "./_wire.ts";

const environment =
  "HOME PATH LANG LC_ALL LC_CTYPE DISPLAY XAUTHORITY WAYLAND_DISPLAY XDG_RUNTIME_DIR DBUS_SESSION_BUS_ADDRESS TMPDIR".split(
    " ",
  );
async function start(lock: number, hello: Hello) {
  const env = Object.fromEntries(environment.map((k) => [k, process.env[k]]));
  const path = fileURLToPath(new URL("./_owner.ts", import.meta.url));
  const child = spawn(process.execPath, [path, "bootstrap"], {
    cwd: hello.project,
    env,
    detached: true,
    stdio: ["ignore", "ignore", "ignore", lock, "pipe"],
  });
  const portal = new Wire(child.stdio[4] as Socket);
  try {
    const exit = once(child, "exit");
    await portal.send(hello);
    const [status] = await deadline(exit, startup, BLOCKED);
    if (status !== 0 || (await portal.read(reply, startup)).text !== "listening")
      throw new HostError(BLOCKED);
  } finally {
    portal.close();
  }
}
async function dial(reg: Registry, hello: Hello) {
  const info = reg.socketInfo();
  const entry = reg.read();
  if (entry.identity.project !== hello.project || proc(entry.owner.pid).start !== entry.owner.start)
    throw new HostError(BLOCKED);
  if (hello.identity && JSON.stringify(hello.identity) !== JSON.stringify(entry.identity))
    throw new HostError(MISMATCH);
  const address = reg.address();
  const socket = connect(address.path);
  try {
    await deadline(once(socket, "connect"), startup, LOST);
    if (
      peer(socket) !== entry.owner.pid ||
      proc(entry.owner.pid).start !== entry.owner.start ||
      !same(info, reg.socketInfo()) ||
      reg.read().owner.start !== entry.owner.start
    )
      throw new HostError(BLOCKED);
    const wire = new Wire(socket);
    await wire.send(hello);
    const ack = await wire.read(reply, startup);
    if (ack.error || ack.text !== "ready") throw new HostError(ack.error || BLOCKED);
    return wire;
  } catch (e) {
    socket.destroy();
    throw e;
  } finally {
    address.close();
  }
}
async function open(reg: Registry, workspace: string, cfg: Config | undefined, action: string) {
  const hello: Hello = {
    project: workspace,
    identity: cfg ? current(cfg, workspace) : null,
    challenge: "",
    protocol: 2,
  };
  const lock = reg.gate();
  try {
    if (lock !== undefined) {
      if (!cfg) return;
      if (action !== "login") hold(cfg, workspace).close();
      hello.challenge = randomBytes(32).toString("hex");
      await start(lock, hello);
    }
    return await dial(reg, hello);
  } catch (e) {
    if (code(e) === "ENOENT") throw new HostError(BUSY);
    throw e;
  } finally {
    if (lock !== undefined) closeSync(lock);
  }
}
async function released(reg: Registry) {
  const end = performance.now() + startup;
  while (performance.now() < end) {
    const fd = reg.gate();
    if (fd !== undefined) {
      closeSync(fd);
      return;
    }
    await sleep(30);
  }
  throw new HostError(BLOCKED);
}
function tool(cmd: Command): Request {
  if ("reload_auth" in cmd) return { action: "reset" };
  if ("steps" in cmd) return { action: "act", command: cmd };
  return { action: "snapshot", command: cmd };
}
export class Client {
  readonly #workspace: string;
  readonly #cfg?: Config;
  #wire?: Wire;
  lost = false;
  #closed = false;
  constructor(workspace: string, cfg?: Config) {
    this.#workspace = workspace;
    this.#cfg = cfg;
  }
  close() {
    this.#closed = true;
    this.#detach();
  }
  #detach() {
    this.#wire?.close();
    this.#wire = undefined;
  }
  async #answer(wire: Wire, notice?: Notice) {
    const end = performance.now() + 645000;
    while (true) {
      const answer = await wire.read(reply, Math.max(1, end - performance.now()));
      if (!answer.notice) return answer;
      notice?.(answer.text);
    }
  }
  async call(command: Command | "status" | "login" | "release", notice?: Notice): Promise<Outcome> {
    if (this.lost) return fail(LOST);
    try {
      if (this.#cfg) requireNative(this.#cfg);
      const reg = new Registry(this.#workspace);
      const request = typeof command === "string" ? { action: command } : tool(command);
      this.#wire ??= await open(reg, this.#workspace, this.#cfg, request.action);
      if (!this.#wire) return ok("No registered shared owner. Profile safety unchecked.");
      if (this.#closed) throw new HostError(LOST);
      await this.#wire.send(request);
      const answer = await this.#answer(this.#wire, notice);
      if (answer.detach || typeof command === "string") this.#detach();
      if (command === "release" && !answer.error) await released(reg);
      return { text: answer.text, result: answer.result, error: answer.error };
    } catch (e) {
      const reason = this.#wire ? LOST : message(e, BLOCKED);
      this.lost = reason === LOST;
      this.#detach();
      return fail(reason);
    }
  }
}
export async function shared(
  workspace: string,
  action: "status" | "login" | "release",
  cfg?: Config,
  notice?: Notice,
) {
  const reply = await new Client(workspace, cfg).call(action, notice);
  return {
    text: reply.error || reply.text,
    ok: !reply.error && (action === "release" || reply.text === "VALID"),
  };
}
