import { execFileSync } from "node:child_process";
import { measure, workingFiles } from "./measure.ts";
import { compare, parts, read, readVersion, versions } from "./release.ts";

export const LINE_LIMIT = 34_000;
const SHIPPED = [
  ".claude-plugin",
  ".mcp.json",
  "config.example.toml",
  "src",
  "skills",
  "hooks",
  "scripts/dokimos",
  "scripts/node-runtime.mjs",
  "dist",
  "package.json",
  "package-lock.json",
  "lib",
  "uv.lock",
  "pyproject.toml",
];
const assets = [
  "dist/guard.mjs",
  "dist/web-tree-sitter.wasm",
  "dist/tree-sitter-bash.wasm",
  "dist/guard-LICENSES.txt",
];
const opts = { timeout: 15000, maxBuffer: 64 * 1024 * 1024, stdio: "pipe" as const };

function git(...args: string[]) {
  return execFileSync("git", args, { ...opts, encoding: "utf8" }).trimEnd();
}
function commit(value: string) {
  try {
    if (value) return git("rev-parse", "--verify", "--end-of-options", `${value}^{commit}`);
  } catch {}
  throw Error("Cannot resolve commit");
}
function tree(rev: string, candidate: boolean) {
  const files = new Map<string, string>();
  const text = git("ls-tree", "-rz", "--full-tree", rev);
  const linkTarget = "lib/dokimos/config.example.toml";
  let linked = false;
  for (const entry of text.split("\0").filter(Boolean)) {
    const tab = entry.indexOf("\t"),
      path = entry.slice(tab + 1),
      [mode, type, oid] = entry.slice(0, tab).split(" ");
    if (
      !candidate &&
      mode === "120000" &&
      path === "config.example.toml" &&
      oid &&
      execFileSync("git", ["cat-file", "blob", oid], { ...opts, encoding: "utf8" }) === linkTarget
    ) {
      linked = true;
      continue;
    }
    if (!oid || type !== "blob" || !["100644", "100755"].includes(mode ?? ""))
      throw Error("Expected regular files in release");
    files.set(path, oid);
  }
  if (linked && !files.has(linkTarget)) throw Error("Missing historical settings template");
  return files;
}
function contents(files: Map<string, string>) {
  if (!files.size) return new Map<string, string>();
  // Read blobs by their object IDs, without executing anything from the revisions.
  const input = `${Array.from(files.values()).join("\n")}\n`;
  const out = execFileSync("git", ["cat-file", "--batch"], { ...opts, input });
  let start = 0;
  const values = new Map<string, string>();
  for (const [name, id] of files) {
    const end = out.indexOf(10, start);
    const [hash, kind, length] = out.toString("utf8", start, end).split(" ");
    const stop = end + 1 + Number(length);
    if (hash !== id || kind !== "blob" || out[stop] !== 10) throw Error("Incomplete Git data");
    values.set(name, out.toString("utf8", end + 1, stop));
    start = stop + 1;
  }
  return values;
}
function legacy(path: string) {
  return path.endsWith(".py") || path === "pyproject.toml" || path === "uv.lock";
}
function revision(ref: string, candidate: boolean) {
  const files = tree(ref, candidate);
  const node = files.has("package.json");
  if (candidate && [...files.keys()].some(legacy)) throw Error("Remove legacy runtime files");
  const source = new Map<string, string>();
  for (const [name, oid] of files) {
    if (
      (name.startsWith("src/") && /\.[cm]?tsx?$/.test(name)) ||
      Object.hasOwn(versions, name) ||
      name === "src/core/inventory.json"
    )
      source.set(name, oid);
  }
  const values = contents(source);
  const at = (name: string) => {
    const text = values.get(name);
    if (text === undefined) throw Error(`Incomplete release, missing ${name}`);
    return text;
  };
  if (!node && !candidate) {
    const version = JSON.parse(at(".claude-plugin/plugin.json")).version;
    parts(version);
    return { version, total: 0 };
  }
  for (const asset of assets) if (!files.has(asset)) throw Error("Missing Guard bundle or grammar");
  const inventory = JSON.parse(at("src/core/inventory.json"));
  if (!Array.isArray(inventory) || inventory.some((item) => typeof item !== "string" || !files.has(item)))
    throw Error("Missing shipped asset");
  if (candidate)
    for (const required of ["config.example.toml", "scripts/dokimos", ".mcp.json", "hooks/hooks.json"])
      if (!files.has(required)) throw Error(`Missing shipped asset ${required}`);
  const version = readVersion(at);
  let total = 0;
  for (const [path, text] of values)
    if (path.startsWith("src/") && /\.[cm]?tsx?$/.test(path)) total += measure(path, text, false);
  return { version, total };
}
function format(n: number) {
  return n.toLocaleString("en-US");
}
function report(total: number, previous?: number) {
  const growth = total - (previous ?? 0);
  const info =
    previous === undefined
      ? `${format(LINE_LIMIT - total)} remaining`
      : (growth >= 0 ? "+" : "") + format(growth);
  console.log(`TypeScript lines ${format(total)} / ${format(LINE_LIMIT)} (${info})`);
  if (total > LINE_LIMIT) throw Error("Production line limit exceeded");
}
function release(args: string[]) {
  if (args.length === 1 && args[0] === "--working-tree") {
    readVersion(read);
    const files = workingFiles();
    report(Object.entries(files).reduce((count, [path, src]) => count + measure(path, src, false), 0));
    return;
  }
  const draft = args.includes("--draft");
  const ids = args.filter((arg) => arg !== "--draft");
  if (ids.length !== 2 || !ids[0] || !ids[1])
    throw Error("Use --working-tree or supply base and candidate commits.");
  const base = commit(ids[0]),
    head = commit(ids[1]);
  if (base === head) throw Error("Supply distinct commits");
  try {
    git("merge-base", "--is-ancestor", base, head);
  } catch {
    throw Error("The base must be a verified ancestor of the candidate");
  }
  const before = revision(base, false),
    after = revision(head, true);
  const order = compare(after.version, before.version);
  if (order < 0) throw Error("The plugin version cannot decrease");
  const changes = git(
    "diff-tree",
    "-r",
    "--no-relative",
    "--no-renames",
    "--name-only",
    base,
    head,
    "--",
    ...SHIPPED.map((name) => `:(top)${name}`),
  );
  if (changes && !order && !draft)
    throw Error(`Please increase the version for changes to ${changes.split("\n")[0]}`);
  report(after.total, before.total);
  console.log(
    base,
    "->",
    head,
    changes ? (order ? "version increased" : "draft awaiting version bump") : "no shipped changes",
  );
}
if (import.meta.main) {
  try {
    release(process.argv.slice(2));
  } catch (error) {
    console.error(error instanceof Error ? error.message : "Could not verify release.");
    process.exitCode = 1;
  }
}
