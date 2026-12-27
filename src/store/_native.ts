import { createHash } from "node:crypto";
import { lstatSync, readFileSync, realpathSync } from "node:fs";
import { resolve } from "node:path";

const pins = new Map([
  ["linux-x64", "1a03a2916dd210925f8a074d460f0f7a2a28b1aeed2a1c3e2bf1a3b0322276cf"],
  ["linux-arm64", "bfa8c1f220b9430cb99c1197d5772e255aad3c90847572a202b29872ce1bcb4e"],
]);

export function verifiedBinding(root = resolve(import.meta.dirname, "../..")): string {
  const platform = `${process.platform}-${process.arch}`;
  const path = resolve(root, "node_modules/better-sqlite3/prebuilds", `${platform}.node`);
  const expected = pins.get(platform);
  const stat = lstatSync(path, { throwIfNoEntry: false });
  if (
    !expected ||
    !stat?.isFile() ||
    stat.nlink !== 1 ||
    stat.size > 4 * 1024 * 1024 ||
    realpathSync(path) !== path ||
    createHash("sha256").update(readFileSync(path)).digest("hex") !== expected
  ) {
    throw new Error("Cannot verify the SQLite library. Check the installed Dokimos release.");
  }
  return path;
}
