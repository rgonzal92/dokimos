import { createHash, randomBytes } from "node:crypto";
import {
  closeSync,
  constants,
  fstatSync,
  fsyncSync,
  openSync,
  readSync,
  realpathSync,
  renameSync,
  type Stats,
  unlinkSync,
  writeFileSync,
} from "node:fs";
import { homedir } from "node:os";
import { isAbsolute, join, relative, resolve } from "node:path";
import { createDirectoryAt, openAt } from "./linux.ts";

function directPath(path: string) {
  if (!path || path.split("/").includes("..") || path.includes("\0")) throw new Error("Use a direct path.");
  return resolve(path);
}

function walk(path: string, flags: number, before?: (fd: number, name: string, remaining: number) => void) {
  const parts = directPath(path).split("/").filter(Boolean);
  let fd = openSync("/", constants.O_DIRECTORY);
  try {
    for (const [i, name] of parts.entries()) {
      before?.(fd, name, parts.length - i);
      const parent = fd;
      fd = openAt(parent, name, i === parts.length - 1 ? flags : constants.O_DIRECTORY);
      closeSync(parent);
    }
    return fd;
  } catch (error) {
    closeSync(fd);
    throw error;
  }
}

export function openRegular(path: string, flags = 0) {
  if (flags & constants.O_TRUNC || path.endsWith("/")) throw new Error("Expected a regular file.");
  const fd = walk(path, flags);
  if (fstatSync(fd).isFile()) return fd;
  closeSync(fd);
  throw new Error("Expected a regular file.");
}

export function safeFile(info: Stats, options: { limit?: number; private?: boolean } = {}) {
  const safeMode = options.private === false ? !(info.mode & 0o022) : (info.mode & 0o7777) === 0o600;
  return (
    info.isFile() &&
    info.uid === process.getuid?.() &&
    info.nlink === 1 &&
    safeMode &&
    (options.limit === undefined || info.size <= options.limit)
  );
}

export function verifiedRead(fd: number, options: { limit: number; private?: boolean }): Buffer {
  try {
    const info = fstatSync(fd);
    if (!safeFile(info, options)) throw new Error("Unsafe ownership, type, size or permissions.");
    return readBounded(fd, info.size);
  } finally {
    closeSync(fd);
  }
}

export function readRegular(path: string, options: { limit: number; private?: boolean }) {
  return verifiedRead(openRegular(path), options);
}

export function readBounded(fd: number, size: number) {
  const data = Buffer.alloc(size + 1);
  let length = 0;
  while (length < data.length) {
    const bytes = readSync(fd, data, { offset: length });
    if (!bytes) break;
    length += bytes;
  }
  if (length !== size) throw new Error("File changed during read.");
  return data.subarray(0, length);
}

export function openDirectory(path: string) {
  return walk(path, constants.O_DIRECTORY);
}

export const MAX_ENTRY = 65536;
export const MAX_RUN = 4 * 1024 * 1024;
export const ACTIVE_RUN_PREFIX = ".active-";

function storage(create: boolean) {
  const home = homedir();
  const path = resolve(directPath(home), ".local/share/dokimos");
  const rel = relative(process.cwd(), path);
  if (!isAbsolute(home) || !(rel === ".." || rel.startsWith("../"))) {
    throw new Error("Keep private Dokimos data outside the application.");
  }
  const uid = process.getuid?.();
  const fd = walk(path, constants.O_DIRECTORY, (parent, name, remaining) => {
    const info = fstatSync(parent);
    const sticky = info.uid === 0 && remaining > 3 && info.mode & 0o1000;
    if ((info.uid !== uid && info.uid !== 0) || (!sticky && info.mode & 0o022)) {
      throw new Error("Unsafe private directory component.");
    }
    if (create && remaining <= 3) createDirectoryAt(parent, name);
  });
  const info = fstatSync(fd);
  if (info.uid !== uid || (info.mode & 0o7777) !== 0o700) {
    closeSync(fd);
    throw new Error("Unsafe ownership, type or permissions on dokimos.");
  }
  return { path, fd };
}

export function withPersonalStorage<T>(visit: (dir: number) => T) {
  const { fd } = storage(true);
  try {
    return visit(fd);
  } finally {
    closeSync(fd);
  }
}

export function personalStorage(create = false) {
  const { path, fd } = storage(create);
  closeSync(fd);
  return path;
}

export function readAllowlist(name: string, createDir = false) {
  if (!/^[a-z]+\.(?:allow|trust)$/.test(name)) throw new Error("Use a direct path.");
  const { fd } = storage(createDir);
  try {
    const raw = verifiedRead(openAt(fd, name, constants.O_RDONLY), { limit: 65536 }).toString("latin1");
    const lines = raw.split(/\r\n?|\n/u);
    if (lines.at(-1) === "") lines.pop();
    if (lines.some((line) => !/^[0-9a-f]{64}$/.test(line)))
      throw new Error("Invalid grant. Use one SHA-256 per line.");
    return new Set(lines);
  } finally {
    closeSync(fd);
  }
}

function workspaceTrustDigest(workspace: string, configText: string) {
  const cfgHash = createHash("sha256").update(configText).digest("hex");
  return createHash("sha256")
    .update(JSON.stringify([realpathSync(workspace), cfgHash]))
    .digest("hex");
}

export function isWorkspaceTrusted(workspace: string, configText?: string) {
  try {
    const raw =
      configText ??
      readRegular(join(workspace, ".dokimos/config.toml"), { limit: 1_048_576, private: false }).toString(
        "utf8",
      );
    return readAllowlist("workspaces.trust").has(workspaceTrustDigest(workspace, raw));
  } catch {
    return false;
  }
}

export function trustWorkspace(workspace: string, configText?: string) {
  const raw =
    configText ??
    readRegular(join(workspace, ".dokimos/config.toml"), { limit: 1_048_576, private: false }).toString(
      "utf8",
    );
  const digest = workspaceTrustDigest(workspace, raw);
  const { path, fd } = storage(true);
  try {
    let existing = new Set<string>();
    try {
      existing = readAllowlist("workspaces.trust", true);
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
    }
    if (existing.has(digest)) return digest;
    existing.add(digest);
    const tmp = `.workspaces.trust.${randomBytes(8).toString("hex")}.tmp`;
    const out = openAt(fd, tmp, constants.O_WRONLY | constants.O_CREAT | constants.O_EXCL);
    try {
      writeFileSync(out, `${[...existing].join("\n")}\n`);
      fsyncSync(out);
    } finally {
      closeSync(out);
    }
    try {
      renameSync(join(path, tmp), join(path, "workspaces.trust"));
    } catch (error) {
      try {
        unlinkSync(join(path, tmp));
      } catch {}
      throw error;
    }
    return digest;
  } finally {
    closeSync(fd);
  }
}

export function requireApproval(identity: readonly unknown[], description: string) {
  const digest = createHash("sha256")
    .update(JSON.stringify([process.cwd(), identity]))
    .digest("hex");
  try {
    if (readAllowlist("counted.allow", true).has(digest)) return;
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "ENOENT")
      throw new Error("Use an owner-only regular counted.allow file (chmod 0600).");
  }
  throw new Error(`Personal approval required for ${description}: ${digest}`);
}
