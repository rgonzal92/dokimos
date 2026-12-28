import { hash } from "node:crypto";
import { closeSync, constants, fstatSync, fsyncSync, ftruncateSync, writeSync } from "node:fs";
import { join } from "node:path";
import * as v from "valibot";
import { openRegular, personalStorage, readBounded, safeFile } from "../core/files.ts";
import { flock } from "../core/linux.ts";
import { ticketPattern } from "./_auth.ts";

const limit = 1_048_576;
const key = v.pipe(v.string(), v.regex(ticketPattern), v.maxLength(80));
const session = v.strictObject({
  question: v.pipe(v.string(), v.regex(/^[a-f0-9]{64}$/)),
  started: v.number(),
  site: v.string(),
  remaining: v.pipe(v.number(), v.integer(), v.minValue(0), v.maxValue(5)),
  ms: v.pipe(v.number(), v.maxValue(60_000)),
  eligible: v.record(key, v.picklist([0, 1, 2])),
  seen: v.record(key, v.tuple([v.number(), v.string()])),
});
const store = v.record(v.pipe(v.string(), v.regex(/^[a-f0-9]{24}$/)), session);
export type Session = v.InferOutput<typeof session>;
type Active = Record<string, Session>;
export class Gap extends Error {}
function read(fd: number, now: number) {
  flock(fd, { nonblocking: true });
  const info = fstatSync(fd);
  if (!safeFile(info, { limit })) throw new Error();
  const saved = v.parse(store, JSON.parse(readBounded(fd, info.size).toString() || "{}"));
  return Object.fromEntries(
    Object.entries(saved).filter(([, state]) => now >= state.started && now - state.started < 900_000),
  );
}
function write(fd: number, active: Active) {
  const bytes = Buffer.from(JSON.stringify(active));
  if (bytes.length > limit || writeSync(fd, bytes, 0, bytes.length, 0) !== bytes.length) throw new Error();
  ftruncateSync(fd, bytes.length);
  fsyncSync(fd);
}
export function sessions(
  workspace: string,
  now: number,
  visit: (active: Active, save: () => void) => string,
) {
  let fd: number | undefined;
  try {
    const path = join(personalStorage(true), `jira-${hash("sha256", workspace)}`);
    const file = openRegular(path, constants.O_RDWR | constants.O_CREAT);
    fd = file;
    const active = read(file, now);
    const save = () => write(file, active);
    try {
      return visit(active, save);
    } finally {
      save();
    }
  } catch (e) {
    if (e instanceof Gap) throw e;
    throw new Gap("Gap. Could not safely access private Jira investigation storage.");
  } finally {
    if (fd !== undefined) closeSync(fd);
  }
}
