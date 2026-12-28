import { hash, randomBytes } from "node:crypto";
import {
  closeSync,
  constants,
  fstatSync,
  fsyncSync,
  linkSync,
  lstatSync,
  renameSync,
  type Stats,
  unlinkSync,
  writeFileSync,
} from "node:fs";
import { join } from "node:path";
import * as v from "valibot";
import { buildHash } from "../../core/build.ts";
import { openDirectory, openRegular, readRegular, safeFile } from "../../core/files.ts";
import { flock } from "../../core/linux.ts";
import { BLOCKED, type Config, code, exists, HostError, profileId, same, storage } from "./_profile.ts";

const number = v.pipe(v.number(), v.safeInteger());
const processId = v.strictObject({ pid: number, parent: number, start: number, group: number });
const text = v.string();
export const identity = v.strictObject({
  project: text,
  profile: text,
  settings: text,
  build: text,
  protocol: v.literal(2),
});
export type Identity = v.InferOutput<typeof identity>;
const record = v.strictObject({ identity, owner: processId, chrome: v.nullable(processId) });
export type Entry = v.InferOutput<typeof record>;
let build: string | undefined;
export function current(cfg: Config, workspace: string): Identity {
  build ??= buildHash();
  return {
    project: workspace,
    profile: profileId(cfg, workspace),
    settings: hash("sha256", JSON.stringify([cfg.app, cfg.browser])),
    build,
    protocol: 2,
  };
}
export class Registry {
  readonly #root: string;
  readonly lock: string;
  readonly record: string;
  readonly socket: string;
  #ours?: Stats;
  constructor(workspace: string, create = true) {
    this.#root = storage(workspace, create);
    const path = join(this.#root, `shared-${hash("sha256", workspace).slice(0, 16)}`);
    this.lock = `${path}.lock`;
    this.record = `${path}.json`;
    this.socket = `${path}.sock`;
  }
  gate(create = true) {
    const fd = openRegular(this.lock, constants.O_RDWR | (create ? constants.O_CREAT : 0));
    try {
      this.authorize(fd);
      return fd;
    } catch (e) {
      closeSync(fd);
      if (code(e) === "EAGAIN") return;
      throw e;
    }
  }
  authorize(fd: number) {
    const stat = fstatSync(fd);
    if (!safeFile(stat) || !same(stat, lstatSync(this.lock))) throw new HostError(BLOCKED);
    flock(fd, { nonblocking: true });
    if (exists(this.socket) || exists(this.record)) throw new HostError(BLOCKED);
  }
  socketInfo() {
    const info = lstatSync(this.socket);
    if (
      !info.isSocket() ||
      info.uid !== process.getuid?.() ||
      info.nlink !== 1 ||
      (info.mode & 0o7777) !== 0o700
    )
      throw new HostError(BLOCKED);
    return info;
  }
  address() {
    const fd = openDirectory(this.#root);
    return {
      path: `/proc/self/fd/${fd}/${this.socket.slice(this.#root.length + 1)}`,
      close: () => closeSync(fd),
    };
  }
  read() {
    return v.parse(record, JSON.parse(readRegular(this.record, { limit: 65536 }).toString()));
  }
  #check() {
    const saved = lstatSync(this.record);
    if (!this.#ours || !safeFile(saved) || !same(this.#ours, saved)) throw new HostError(BLOCKED);
  }
  #sync() {
    const fd = openDirectory(this.#root);
    try {
      fsyncSync(fd);
    } finally {
      closeSync(fd);
    }
  }
  publish(entry: Entry) {
    const tmp = `${this.record}.${randomBytes(12).toString("hex")}`;
    const fd = openRegular(tmp, constants.O_CREAT | constants.O_EXCL | constants.O_WRONLY);
    const own = fstatSync(fd);
    try {
      writeFileSync(fd, JSON.stringify(entry));
      fsyncSync(fd);
      if (!same(own, lstatSync(tmp))) throw new HostError(BLOCKED);
      if (this.#ours) {
        this.#check();
        renameSync(tmp, this.record);
      } else {
        linkSync(tmp, this.record);
        unlinkSync(tmp);
      }
      this.#ours = own;
      this.#sync();
    } finally {
      closeSync(fd);
    }
  }
  forget() {
    this.#check();
    unlinkSync(this.record);
    this.#sync();
  }
}
