import { randomUUID } from "node:crypto";
import * as fs from "node:fs";
import { homedir } from "node:os";
import { basename, dirname, join, resolve } from "node:path";
import { loadConfig } from "../core/config.ts";
import { openDirectory, safeFile } from "../core/files.ts";
import { flock, openAt } from "../core/linux.ts";
import { privateDirectory } from "../core/private.ts";
import { identifier } from "../core/report/index.ts";
import { printable } from "../core/sanitize.ts";

type Output = { out?: string; overwrite?: boolean };

function destination(workspace: string, path: string) {
  const folder = dirname(path);
  if (folder === resolve(workspace, ".dokimos/exports")) return privateDirectory(folder, true);
  if (path.includes("/.")) throw new Error("Choose a visible file and folder.");
  const { repos } = loadConfig(join(workspace, ".dokimos/config.toml"), { safe: true });
  const inside = repos.some(({ root }) => {
    const base = root.replace(/^~(?=\/|$)/, () => homedir());
    return path.startsWith(`${resolve(workspace, base)}/`);
  });
  if (!inside) throw new Error("Choose a .spec.ts file inside a configured repository.");
  return openDirectory(folder);
}

function unchanged(path: string, saved: fs.Stats, privateFile: boolean) {
  const file = fs.lstatSync(path, { throwIfNoEntry: false });
  if (!file || !safeFile(file, { private: privateFile })) return false;
  const { dev, ino, ctimeMs } = saved;
  const { dev: device } = file;
  return dev === device && ino === file.ino && ctimeMs === file.ctimeMs;
}

function publish(dir: number, name: string, body: string, overwrite: boolean) {
  const folder = `/proc/self/fd/${dir}/`;
  const draft = `.${randomUUID()}`;
  const target = folder + name;
  flock(dir, { nonblocking: true });
  const old = fs.lstatSync(target, { throwIfNoEntry: false });
  if (old && !safeFile(old, { private: false })) throw new Error("Use a regular file you own without links.");
  if (old && !overwrite) throw new Error("A test already exists. Review it before using --overwrite.");
  const { O_WRONLY, O_CREAT, O_EXCL } = fs.constants;
  const fd = openAt(dir, draft, O_WRONLY | O_CREAT | O_EXCL);
  let moved = false;
  try {
    fs.writeFileSync(fd, body);
    fs.fsyncSync(fd);
    if (!unchanged(folder + draft, fs.fstatSync(fd), true) || (old && !unchanged(target, old, false)))
      throw new Error("The file changed during export. Check the destination before retrying.");
    if (old) {
      fs.renameSync(folder + draft, target);
      moved = true;
    } else fs.linkSync(folder + draft, target);
  } finally {
    fs.closeSync(fd);
    if (!moved) fs.unlinkSync(folder + draft);
  }
  fs.fsyncSync(dir);
}

export function writeSpec(workspace: string, id: string, body: string, options: Output) {
  identifier(id);
  const out = options.out ?? `.dokimos/exports/${id}.spec.ts`;
  if (
    !printable(out) ||
    !out.endsWith(".spec.ts") ||
    basename(out).startsWith(".") ||
    out.split("/").includes("..")
  )
    throw new Error("Use a direct path to a visible .spec.ts file.");
  const path = resolve(workspace, out);
  const dir = destination(workspace, path);
  try {
    publish(dir, basename(path), body, options.overwrite === true);
    return path;
  } finally {
    fs.closeSync(dir);
  }
}
