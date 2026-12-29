import { hash } from "node:crypto";
import fs, { closeSync, constants, fstatSync } from "node:fs";
import { isDeepStrictEqual } from "node:util";
import * as v from "valibot";
import { readBounded, safeFile, verifiedRead, withPersonalStorage } from "../core/files.ts";
import { flock, openAt } from "../core/linux.ts";
import { ticketPattern } from "./_auth.ts";

const limit = 1_048_576;
const key = v.pipe(v.string(), v.regex(ticketPattern), v.maxLength(80));
const original = v.strictObject({
  question: v.pipe(v.string(), v.regex(/^[a-f0-9]{64}$/)),
  started: v.pipe(v.number(), v.safeInteger(), v.minValue(0)),
  site: v.pipe(v.string(), v.regex(/^(?:https:\/\/[a-z0-9.-]+)?$/), v.maxLength(261)),
  remaining: v.pipe(v.number(), v.integer(), v.minValue(0), v.maxValue(5)),
  ms: v.pipe(v.number(), v.maxValue(60_000)),
  eligible: v.record(key, v.picklist([0, 1, 2])),
  seen: v.record(
    key,
    v.tuple([
      v.pipe(v.number(), v.integer(), v.minValue(0), v.maxValue(6)),
      v.pipe(v.string(), v.maxLength(22404)),
    ]),
  ),
});
const session = v.pipe(
  v.strictObject({
    ...original.entries,
    pending: v.optional(v.pipe(v.string(), v.regex(/^[a-f0-9]{32}$/))),
  }),
  v.check(({ site, pending, remaining, eligible, seen }) => {
    const roots = Object.keys(eligible).filter((key) => eligible[key] === 0);
    const root = roots[0];
    if (!root || roots.length !== 1 || !seen[root] || Object.keys(eligible).length > 50) return false;
    if (site) return true;
    return (
      !!pending &&
      remaining === 4 &&
      Object.keys(eligible).length === 1 &&
      Object.keys(seen).length === 1 &&
      seen[root][0] === 0 &&
      !seen[root][1]
    );
  }),
);
const legacy = /^[a-f0-9]{24}$/;
const cursor = /^v2-[a-f0-9]{24}$/;
const ttl = 900_000;
function decode(bytes: Buffer, pattern: RegExp) {
  const raw = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes));
  const saved = v.parse(
    v.record(v.pipe(v.string(), v.regex(pattern)), pattern === legacy ? original : session),
    raw,
  );
  if (Object.keys(saved).length > 4 || !isDeepStrictEqual(raw, saved)) throw new Error();
  return saved;
}
export type Session = v.InferOutput<typeof session>;
type Active = Record<string, Session>;
export class Gap extends Error {}
function existing(dir: number, name: string) {
  try {
    return openAt(dir, name, constants.O_RDONLY);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return;
    throw error;
  }
}
function read(dir: number, name: string) {
  const fd = existing(dir, name);
  return fd === undefined ? undefined : verifiedRead(fd, { limit });
}

function matches(dir: number, name: string, fd: number) {
  const info = fs.lstatSync(`/proc/self/fd/${dir}/${name}`);
  const { dev: device, ino } = fstatSync(fd);
  const { dev } = info;
  return safeFile(info, { limit }) && dev === device && info.ino === ino;
}

function clearDraft(dir: number, name: string) {
  const fd = existing(dir, name);
  if (fd === undefined) return;
  try {
    if (!matches(dir, name, fd)) throw new Error();
    fs.unlinkSync(`/proc/self/fd/${dir}/${name}`);
    fs.fsyncSync(dir);
  } finally {
    closeSync(fd);
  }
}

function cleanLegacy(dir: number, name: string, now: number) {
  try {
    const fd = openAt(dir, name, constants.O_RDONLY);
    try {
      flock(fd, { nonblocking: true });
      const info = fstatSync(fd);
      if (!safeFile(info, { limit })) return;
      const saved = decode(readBounded(fd, info.size), legacy);
      if (Object.values(saved).every((state) => now - state.started >= ttl) && matches(dir, name, fd)) {
        fs.unlinkSync(`/proc/self/fd/${dir}/${name}`);
        fs.fsyncSync(dir);
      }
    } finally {
      closeSync(fd);
    }
  } catch {
    // A missing, busy or invalid old file must never block a new question.
  }
}

export type Publication = {
  writeSync(fd: number, data: Buffer, offset: number, length: number): number;
  fsyncSync(fd: number): void;
  renameSync(from: string, to: string): void;
};
function publish(dir: number, name: string, bytes: Buffer, io: Publication, prior?: Buffer) {
  if (bytes.length > limit) throw new Error();
  const root = `/proc/self/fd/${dir}/`;
  const draft = `.${name}.draft`;
  const fd = openAt(dir, draft, constants.O_CREAT | constants.O_EXCL | constants.O_WRONLY);
  let moved = false;
  try {
    if (!safeFile(fstatSync(fd))) throw new Error();
    let offset = 0;
    while (offset < bytes.length) {
      const written = io.writeSync(fd, bytes, offset, bytes.length - offset);
      if (!written) throw new Error();
      offset += written;
    }
    io.fsyncSync(fd);
    const current = read(dir, name);
    if (prior ? !current?.equals(prior) : current) throw new Error();
    if (!matches(dir, draft, fd) || fstatSync(fd).size !== bytes.length) throw new Error();
    io.renameSync(root + draft, root + name);
    moved = true;
    io.fsyncSync(dir);
  } finally {
    try {
      if (!moved && matches(dir, draft, fd)) fs.unlinkSync(root + draft);
    } finally {
      closeSync(fd);
    }
  }
}

type Visit<T> = (active: Active, now: number) => T;
function update<T>(dir: number, name: string, now: number, visit: Visit<T>, io: Publication) {
  const prior = read(dir, name);
  const active: Active = prior ? decode(prior, cursor) : {};
  const saved = JSON.stringify(active);
  for (const [id, state] of Object.entries(active)) {
    if (now < state.started || now - state.started >= ttl) delete active[id];
  }
  try {
    return visit(active, now);
  } finally {
    const next = JSON.stringify(active);
    if (next !== saved) publish(dir, name, Buffer.from(next), io, prior);
  }
}

const delay = new Int32Array(new SharedArrayBuffer(4));
export type Retry = { clock(): number; wait(ms: number): void };
const retry: Retry = {
  clock: () => performance.now(),
  wait: (ms) => Atomics.wait(delay, 0, 0, ms),
};
function acquire(fd: number, hint: string, { clock, wait }: Retry = retry) {
  const deadline = clock() + 250;
  do {
    try {
      return flock(fd, { nonblocking: true });
    } catch (error) {
      const code = (error as NodeJS.ErrnoException).code;
      if (code !== "EAGAIN" && code !== "EWOULDBLOCK") throw error;
      wait(Math.min(10, Math.max(0, deadline - clock())));
    }
  } while (clock() < deadline);
  throw new Gap(`Gap. The private Jira investigation file is busy.${hint}`);
}

export function sessions<T>(
  workspace: string,
  now: () => number,
  visit: Visit<T>,
  after?: string,
  io: Publication = fs,
  retry?: Retry,
) {
  const hint = after && cursor.test(after) ? " If blocked, close this question with --done." : "";
  try {
    return withPersonalStorage((dir) => {
      const id = hash("sha256", workspace);
      cleanLegacy(dir, `jira-${id}`, now());
      if (after !== undefined && !cursor.test(after)) {
        if (legacy.test(after))
          throw new Gap("Gap. This continuation is from an older version. Start a new question.");
        throw new Gap("Gap. Use the printed continuation for this question.");
      }
      const name = `jira-v2-${id}`;
      const lock = `${name}.lock`;
      const fd = openAt(dir, lock, constants.O_CREAT | constants.O_RDWR);
      try {
        acquire(fd, hint, retry);
        if (!matches(dir, lock, fd)) throw new Error();
        clearDraft(dir, `.${name}.draft`);
        return update(dir, name, now(), visit, io);
      } finally {
        closeSync(fd);
      }
    });
  } catch (e) {
    if (e instanceof Gap) throw e;
    throw new Gap(`Gap. Could not safely access private Jira investigation storage.${hint}`);
  }
}
