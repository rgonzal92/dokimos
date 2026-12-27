import { closeSync, constants, fstatSync, fsyncSync, writeSync } from "node:fs";
import { join } from "node:path";
import { knownId } from "../../core/config.ts";
import { openDirectory, safeFile } from "../../core/files.ts";
import { createDirectoryAt, flock, openAt } from "../../core/linux.ts";
import type { Detail } from "./_events.ts";

const cap = 256 * 1024;
function enter(fd: number, name: string) {
  createDirectoryAt(fd, name);
  const dir = openAt(fd, name, constants.O_DIRECTORY);
  const { mode, uid } = fstatSync(dir);
  if (uid === process.getuid?.() && (mode & 0o7777) === 0o700) return dir;
  closeSync(dir);
  throw new Error("Unsafe run folder.");
}
function append(dir: number, batch: string, rows: Detail[]) {
  const fd = openAt(dir, "console-raw.jsonl", constants.O_APPEND | constants.O_CREAT | constants.O_WRONLY);
  try {
    flock(fd, { nonblocking: true });
    const file = fstatSync(fd);
    if (!safeFile(file, { limit: cap })) return false;
    let written = 0;
    for (const [i, entry] of rows.entries()) {
      const buffer = Buffer.from(`${JSON.stringify({ batch, index: i + 1, ...entry })}\n`);
      if (file.size + written + buffer.length > cap) break;
      if (writeSync(fd, buffer) !== buffer.length) return false;
      written += buffer.length;
    }
    fsyncSync(fd);
    return written > 0;
  } finally {
    closeSync(fd);
  }
}

export function saveRaw(workspace: string, run: string, batch: string, rows: Detail[]) {
  if (!rows.length || !workspace || !knownId(run)) return false;
  const dirs: number[] = [];
  try {
    const base = openDirectory(join(workspace, ".dokimos"));
    dirs.push(base);
    const info = fstatSync(base);
    if (info.uid !== process.getuid?.() || info.mode & 0o022) return false;
    const runs = enter(base, "runs");
    dirs.push(runs);
    const directory = enter(runs, run);
    dirs.push(directory);
    return append(directory, batch, rows);
  } catch {
    return false;
  } finally {
    for (const dir of dirs) closeSync(dir);
  }
}
