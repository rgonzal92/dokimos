import { lstatSync, readFileSync, realpathSync } from "node:fs";
import { resolve } from "node:path";
import { isDeepStrictEqual } from "node:util";

export const versions = {
  ".claude-plugin/plugin.json": /"version"\s*:\s*"/,
  "package.json": /^\{\s*"name":\s*"dokimos",\s*"version":\s*"/,
  "package-lock.json": /"name":\s*"dokimos",\s*"version":\s*"/,
  "src/version.ts": /^export const VERSION = "/m,
};

export function read(path: string) {
  if (!lstatSync(path).isFile() || realpathSync(path) !== resolve(path))
    throw Error(`Expected a regular file at ${path}`);
  return readFileSync(path, "utf8");
}
export function parts(value: unknown) {
  if (typeof value !== "string" || !/^(?:0|[1-9]\d*)(?:\.(?:0|[1-9]\d*)){2}$/.test(value))
    throw Error("Use a version such as 1.2.3.");
  const parts = value.split(".").map(Number);
  if (!parts.every(Number.isSafeInteger)) throw Error("Invalid version");
  return parts;
}
export function compare(first: string, second: string) {
  const right = parts(second);
  return parts(first).reduce((order, value, index) => order || value - (right[index] ?? 0), 0);
}
export function readVersion(get: (path: string) => string) {
  const manifest = JSON.parse(get(".claude-plugin/plugin.json"));
  const value: string = manifest.version;
  parts(value);
  const pkg = JSON.parse(get("package.json")),
    lock = JSON.parse(get("package-lock.json")),
    root = lock.packages?.[""];
  if (
    ![pkg, lock, root].every((item) => item?.name === "dokimos" && item.version === value) ||
    get("src/version.ts").trim() !== `export const VERSION = "${value}";`
  )
    throw Error("Dokimos version mismatch");
  for (const key of ["dependencies", "devDependencies", "optionalDependencies", "engines"]) {
    if (!isDeepStrictEqual(pkg[key], root[key])) throw Error(`Lock disagrees with package.json for ${key}`);
  }
  for (const group of [pkg.dependencies, pkg.devDependencies]) {
    for (const [name, expected] of Object.entries(group ?? {})) {
      if (lock.packages[`node_modules/${name}`]?.version !== expected)
        throw Error(`Check locked version for ${name}`);
    }
  }
  return value;
}
