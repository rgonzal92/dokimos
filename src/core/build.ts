import { createHash } from "node:crypto";
import { lstatSync, readdirSync, readFileSync } from "node:fs";
import { join, resolve } from "node:path";
import inventory from "./inventory.json" with { type: "json" };

function sources(root: string, folder: string, files: string[]) {
  for (const entry of readdirSync(join(root, folder), { withFileTypes: true })) {
    const path = join(folder, entry.name);
    if (entry.isSymbolicLink()) throw new Error("Unexpected link in plugin");
    if (entry.isDirectory()) {
      if (entry.name !== "__pycache__") sources(root, path, files);
    } else if (folder === "lib/dokimos/axe" || /\.(py|json|toml|sql|md|ts)$/.test(path)) files.push(path);
  }
}

export function shippedFiles(root: string) {
  const files = ["scripts/dokimos", ".mcp.json", "uv.lock", "pyproject.toml", ...inventory];
  for (const folder of ["lib", ".claude-plugin", "skills", "hooks", "src"]) sources(root, folder, files);
  for (const name of files) {
    if (!lstatSync(join(root, name)).isFile()) throw new Error("Expected a regular plugin file");
  }
  return files.sort();
}

export function buildHash(root = resolve(import.meta.dirname, "../..")) {
  const digest = createHash("sha256");
  for (const name of shippedFiles(root)) {
    const path = join(root, name);
    digest
      .update(name)
      .update("\0")
      .update(createHash("sha256").update(readFileSync(path)).digest());
  }
  return digest.digest("hex");
}
