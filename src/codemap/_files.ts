import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { closeSync, fstatSync, lstatSync, readdirSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, resolve } from "node:path";
import { blake3 } from "@noble/hashes/blake3.js";
import { openDirectory, openRegular, readBounded } from "../core/files.ts";
import { isPrivate, mask } from "../core/sanitize.ts";
import type { Repo, Warning } from "../store/codemap/types.ts";

const skip = new Set([".git", ".dokimos", "node_modules"]);
const build = new Set(["dist", "build", "bin", "obj", ".venv"]);
const code = /\.(?:[cm]?[jt]sx?|cs|gql|graphql)$/;
const generated = /(?:^|\/)migrations\/.*\.cs$|\.(?:g|designer|generated)\.cs$/i;
export const digest = (data: Uint8Array | string) =>
  Buffer.from(blake3(typeof data === "string" ? Buffer.from(data) : data)).toString("hex");
export type Git = (root: string, ...args: string[]) => string | null;
function git(root: string, ...args: string[]) {
  const result = spawnSync("git", ["-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", ...args], {
    cwd: root,
    timeout: 15000,
    maxBuffer: 32 * 1024 * 1024,
    encoding: "utf8",
    env: {
      PATH: process.env.PATH,
      HOME: process.env.HOME,
      GIT_OPTIONAL_LOCKS: "0",
      GIT_TERMINAL_PROMPT: "0",
    },
  });
  return result.status === 0 ? result.stdout : null;
}

function isRepository(root: string) {
  for (let dir = root; ; dir = dirname(dir)) {
    if (lstatSync(resolve(dir, ".git"), { throwIfNoEntry: false })) return true;
    if (dirname(dir) === dir) return false;
  }
}

function* walk(root: string, truncated: () => void) {
  const pending = [""];
  let buildEntries = 0;
  while (pending.length) {
    const folder = pending.pop() ?? "";
    const fd = openDirectory(resolve(root, folder));
    try {
      for (const entry of readdirSync(`/proc/self/fd/${fd}`, { withFileTypes: true })) {
        if (skip.has(entry.name)) continue;
        const path = folder + entry.name;
        if (isBuild(path) && ++buildEntries > 10000) {
          if (buildEntries === 10001) truncated();
          continue;
        }
        if (entry.isDirectory()) pending.push(`${path}/`);
        if (entry.isFile()) yield path;
      }
    } finally {
      closeSync(fd);
    }
  }
}
function isBuild(path: string) {
  return path.split("/").some((name) => build.has(name));
}

function identity(path: string) {
  try {
    const fd = openDirectory(path);
    try {
      const { dev, ino } = fstatSync(fd);
      return `${dev}:${ino}`;
    } finally {
      closeSync(fd);
    }
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return "";
    throw error;
  }
}

function listing(root: string, run: Git, known: boolean, truncated: () => void = () => {}) {
  const list = run(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", ".");
  if (list === null && (known || isRepository(root)))
    throw new Error("Git could not list files. Check repository access and retry map sync.");
  const names = list === null ? Array.from(walk(root, truncated)) : list.split("\0").filter(Boolean);
  return { tracked: list !== null, paths: [...new Set(names)].sort() };
}

function safeInput(path: string) {
  const parts = path.split("/");
  return (
    parts.every((s) => s && s !== ".." && s !== "." && !skip.has(s) && !s.includes("\uFFFD")) &&
    !isPrivate(path) &&
    mask(path) === path
  );
}
function read(path: string) {
  const fd = openRegular(path);
  try {
    const info = fstatSync(fd, { bigint: true });
    if (info.size > 32n * 1024n * 1024n)
      throw new Error("A source file exceeds 32 MiB. Split or exclude it.");
    const bytes = readBounded(fd, Number(info.size));
    if (info.ctimeNs !== fstatSync(fd, { bigint: true }).ctimeNs) throw new Error("Map inputs changed.");
    const { dev, ino, ctimeNs, mtimeNs, size } = info;
    return { bytes, stamp: [dev, ino, ctimeNs, mtimeNs, size].join(":") };
  } finally {
    closeSync(fd);
  }
}

function eligible(path: string, warnings: Warning[], repo: string, cited: ReadonlySet<string>) {
  if (!safeInput(path)) return false;
  if (
    !(
      code.test(path) ||
      path.endsWith(".json") ||
      path === "index.scip" ||
      (path.endsWith(".md") && cited.has(path))
    )
  )
    return false;
  if (isBuild(path) || generated.test(path)) {
    if (code.test(path) && warnings.length === 100)
      warnings.push({
        repo,
        path: "",
        line: 0,
        reason: "Note: showing 100 excluded files, additional paths omitted",
      });
    else if (code.test(path) && warnings.length < 100)
      warnings.push({ repo, path, line: 1, reason: "Note: build or generated file excluded" });
    return false;
  }
  return true;
}
function collect(repo: Repo, paths: string[], warnings: Warning[], cited: ReadonlySet<string>) {
  const files = new Map<string, string>(),
    hashes = new Map<string, string>();
  const revisions = createHash("sha256");
  let scip: Buffer | undefined;
  for (const path of paths) {
    if (!eligible(path, warnings, repo.id, cited)) continue;
    const name = resolve(repo.root, path);
    const info = lstatSync(name, { throwIfNoEntry: false });
    if (!info?.isFile()) continue;
    const { bytes, stamp } = read(name);
    const hash = digest(bytes);
    hashes.set(path, hash);
    revisions.update(JSON.stringify([path, stamp, hash]));
    if (path === "index.scip") scip = bytes;
    else if (!path.endsWith(".md")) files.set(path, bytes.toString("utf8"));
  }
  return { files, hashes, scip, stamp: revisions.digest("hex") };
}

function history(root: string, run: Git) {
  const head = run(root, "rev-parse", "--verify", "HEAD")?.trim() ?? null;
  const log = run(
    root,
    "log",
    "--since=30 days ago",
    "--format=",
    "--name-only",
    "-z",
    "--relative",
    "--",
    ".",
  );
  const churn = new Map<string, number>();
  for (const path of log?.split("\0") ?? []) if (path) churn.set(path, (churn.get(path) ?? 0) + 1);
  return { head, churn, available: log !== null };
}
export function capture(input: Repo, known: boolean, run: Git = git, cited: ReadonlySet<string> = new Set()) {
  const repo = { ...input, root: resolve(input.root.replace(/^~(?=\/|$)/, homedir())) };
  const root = identity(repo.root);
  const warnings: Warning[] = [];
  let limited = false;
  const listed = root
    ? listing(repo.root, run, known, () => {
        limited = true;
      })
    : { tracked: known, paths: [] };
  const data = collect(repo, listed.paths, warnings, cited);
  if (limited)
    warnings.push({
      repo: repo.id,
      path: "",
      line: 0,
      reason: "Note: build folder inspection stopped at 10,000 entries",
    });
  const stats =
    root && listed.tracked
      ? history(repo.root, run)
      : { head: null, churn: new Map<string, number>(), available: false };
  if (!root || !stats.available)
    warnings.push({
      repo: repo.id,
      path: "",
      line: 0,
      reason: root ? "Note: Git history unavailable" : "Gap: repository unavailable",
    });
  const generation = digest(
    JSON.stringify([repo, root, listed.tracked, stats.head, [...data.hashes], [...stats.churn]]),
  );
  function validate() {
    if (identity(repo.root) !== root) throw new Error("Repository changed during scan.");
    if (!root) return;
    const again = listing(repo.root, run, listed.tracked);
    if (again.tracked !== listed.tracked || collect(repo, again.paths, [], cited).stamp !== data.stamp)
      throw new Error("Map inputs changed during scan.");
    if (again.tracked && (run(repo.root, "rev-parse", "--verify", "HEAD")?.trim() ?? null) !== stats.head)
      throw new Error("Git history changed during scan.");
  }
  return { ...data, ...stats, validate, repo, generation, warnings, tracked: listed.tracked, missing: !root };
}

export function changedFiles(root: string, base: string) {
  if (!/^[A-Za-z0-9_][A-Za-z0-9_./~^-]{0,199}$/.test(base)) throw new Error("Use a branch name or revision.");
  const names = git(
    resolve(root),
    "diff",
    "--no-ext-diff",
    "--no-textconv",
    "--name-only",
    "-z",
    base,
    "--",
    ".",
  );
  if (names === null) return null;
  return names
    .split("\0")
    .filter((path) => path && safeInput(path) && /\.(?:[cm]?[tj]sx?|cs|graphql|gql|json)$/i.test(path));
}
