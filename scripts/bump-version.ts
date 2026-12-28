import { chmodSync, copyFileSync, lstatSync, mkdtempSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { basename, join } from "node:path";
import { compare, parts, read, readVersion, versions } from "./release.ts";

function publish(files: Map<string, string>) {
  const tmp = mkdtempSync(".dokimos-version-");
  const replaced: string[] = [];
  let complete = true;
  try {
    for (const [name, text] of files) {
      const staged = join(tmp, basename(name));
      copyFileSync(name, `${staged}.original`);
      writeFileSync(staged, text, { flag: "wx" });
      chmodSync(staged, lstatSync(name).mode & 0o777);
    }
    for (const name of files.keys()) {
      renameSync(join(tmp, basename(name)), name);
      replaced.push(name);
    }
  } catch (error) {
    complete = false;
    for (const name of replaced.reverse()) renameSync(join(tmp, `${basename(name)}.original`), name);
    complete = true;
    throw error;
  } finally {
    if (complete) rmSync(tmp, { recursive: true });
    else console.error("Restore originals from", tmp);
  }
}

function bump(target: string, dryRun: boolean) {
  const old = readVersion(read);
  const [major, minor, patch] = parts(old);
  const proposed = target === "patch" ? [major, minor, (patch ?? 0) + 1].join(".") : target;
  if (compare(old, proposed) >= 0) throw Error("The version must increase.");
  const files = new Map<string, string>();
  for (const [name, prefix] of Object.entries(versions)) {
    const pattern = new RegExp(`(${prefix.source})${old.replaceAll(".", "\\.")}"`, "gm");
    const text = read(name);
    if (text.match(pattern)?.length !== (name === "package-lock.json" ? 2 : 1))
      throw Error(`Unexpected version count in ${name}`);
    files.set(name, text.replace(pattern, `$1${proposed}"`));
  }
  if (readVersion((name) => files.get(name) ?? "") !== proposed) throw Error("Check proposed version");
  if (!dryRun) publish(files);
  console.log(old, "->", proposed, "in", [...files.keys()].join(", "), dryRun ? "(preview)" : "");
}

try {
  const args = process.argv.slice(2),
    names = args.filter((arg) => arg !== "--dry-run");
  if (names.length !== 1 || !names[0])
    throw Error("Use patch or a version like 1.2.3, with an optional --dry-run.");
  bump(names[0], args.includes("--dry-run"));
} catch (error) {
  console.error(error instanceof Error ? error.message : "Could not update version files.");
  process.exitCode = 1;
}
