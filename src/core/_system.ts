import { realpathSync, statSync } from "node:fs";

export function trustedSystemFile(name: string) {
  const path = realpathSync(name);
  const info = statSync(path);
  if (!info.isFile() || info.uid !== 0 || info.mode & 0o022) throw new Error("Unsafe system helper.");
  return path;
}
