import { hash, randomUUID } from "node:crypto";
import { closeSync, constants, fstatSync, fsyncSync, renameSync, unlinkSync, writeFileSync } from "node:fs";
import { basename, dirname, join } from "node:path";
import { openDirectory, verifiedRead } from "./files.ts";
import { createDirectoryAt, flock, openAt } from "./linux.ts";

export function privateDirectory(path: string, create = false) {
  if (create) {
    const parent = openDirectory(dirname(path));
    try {
      createDirectoryAt(parent, basename(path));
    } finally {
      closeSync(parent);
    }
  }
  const fd = openDirectory(path);
  const info = fstatSync(fd);
  if (info.uid !== process.getuid?.() || (info.mode & 0o7777) !== 0o700) {
    closeSync(fd);
    throw new Error("Use a private directory owned by you (0700).");
  }
  return fd;
}
export function privateFolder(path: string, create = false) {
  closeSync(privateDirectory(path, create));
}
function prior(dir: number, name: string) {
  let fd: number;
  try {
    fd = openAt(dir, name, constants.O_RDONLY);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return;
    throw error;
  }
  return verifiedRead(fd, { limit: 16 * 1024 * 1024 });
}
function write(dir: number, name: string, data: Buffer) {
  const fd = openAt(dir, name, constants.O_WRONLY | constants.O_EXCL | constants.O_CREAT);
  try {
    writeFileSync(fd, data);
    fsyncSync(fd);
  } finally {
    closeSync(fd);
  }
}
function generated(bytes: Buffer) {
  const content = bytes.toString("utf8");
  const match = /<!-- dokimos-node sha256=([a-f0-9]{64}) -->\n$/.exec(content);
  return !!match && hash("sha256", content.slice(0, match.index)) === match[1];
}
export function publishText(path: string, text: string, stamp = true) {
  const fd = privateDirectory(dirname(path), false);
  const name = basename(path),
    root = `/proc/self/fd/${fd}/`,
    draft = `.${randomUUID()}`;
  let kept = "";
  try {
    flock(fd, { nonblocking: true });
    const bytes = Buffer.from(stamp ? `${text}<!-- dokimos-node sha256=${hash("sha256", text)} -->\n` : text);
    const old = prior(fd, name);
    if (old && (stamp ? !generated(old) : !old.equals(bytes))) {
      kept = `${name}.${randomUUID()}.preserved`;
      write(fd, kept, old);
    }
    write(fd, draft, bytes);
    try {
      const current = prior(fd, name);
      if (old ? !current?.equals(old) : current)
        throw new Error("Document changed. Check the original before rendering.");
      renameSync(root + draft, root + name);
    } catch (error) {
      unlinkSync(root + draft);
      throw error;
    }
    fsyncSync(fd);
    return kept;
  } finally {
    closeSync(fd);
  }
}

export function runLock(workspace: string) {
  const fd = privateDirectory(join(workspace, ".dokimos/runs"), true);
  try {
    flock(fd, { nonblocking: true });
    return () => closeSync(fd);
  } catch {
    closeSync(fd);
    throw new Error("An action or report is in progress. Check the run before continuing.");
  }
}
