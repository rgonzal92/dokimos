import { closeSync, constants, fstatSync, lstatSync, renameSync, rmSync } from "node:fs";
import { basename, dirname } from "node:path";
import Database from "better-sqlite3";
import { openDirectory, safeFile } from "../core/files.ts";
import { openAt } from "../core/linux.ts";
import { verifiedBinding } from "./_native.ts";

function create(folder: number, name: string) {
  try {
    closeSync(openAt(folder, name, constants.O_RDWR | constants.O_CREAT | constants.O_EXCL));
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error;
  }
}

export class MissingDatabase extends Error {}

function check(path: string, required: boolean) {
  const info = lstatSync(path, { throwIfNoEntry: false });
  if (!info && required) throw new MissingDatabase();
  if (info && !safeFile(info)) throw new Error("Unsafe database or journal.");
  return info;
}

export function openDatabase(path: string, readonly = false) {
  const name = basename(path);
  if (!name || name !== name.trim() || path.endsWith("/") || path.includes("\0") || !path.isWellFormed())
    throw new Error("Unsafe database name.");
  const folder = openDirectory(dirname(path));
  try {
    const dir = fstatSync(folder);
    if (dir.uid !== process.getuid?.() || dir.mode & 0o022) throw new Error("Unsafe database folder.");
    const file = `/proc/self/fd/${folder}/${name}`;
    for (const suffix of ["-wal", "-shm", "-journal"]) check(file + suffix, false);
    if (!check(file, readonly)) {
      create(folder, name);
      check(file, true);
    }
    return new Database(file, {
      readonly,
      fileMustExist: true,
      timeout: readonly ? 50 : 5000,
      nativeBinding: verifiedBinding(),
    });
  } finally {
    closeSync(folder);
  }
}

export function backupDatabase(db: Database.Database, path: string, target: string, version: number) {
  const folder = openDirectory(dirname(path));
  try {
    const draft = `${target}.${process.pid}`;
    const at = (name: string) => `/proc/self/fd/${folder}/${name}`;
    create(folder, draft);
    try {
      db.prepare("VACUUM INTO ?").run(at(draft));
      const copy = new Database(at(draft), { readonly: true, nativeBinding: verifiedBinding() });
      const saved = copy.pragma("user_version", { simple: true });
      try {
        if (saved !== version || copy.pragma("quick_check", { simple: true }) !== "ok")
          throw new Error("Backup verification failed.");
      } finally {
        copy.close();
      }
      renameSync(at(draft), at(target));
    } finally {
      rmSync(at(draft), { force: true });
    }
  } finally {
    closeSync(folder);
  }
}

export function verifiedSnapshot(path: string, validate: (db: Database.Database) => void) {
  const db = openDatabase(path, true);
  try {
    db.exec("PRAGMA trusted_schema=OFF; PRAGMA query_only=ON; BEGIN");
    validate(db);
    return db;
  } catch {
    db.close();
    throw new Error("Could not open a verified read-only snapshot.");
  }
}
