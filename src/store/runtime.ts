import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import {
  copyFileSync,
  lstatSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  realpathSync,
  renameSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import { dirname, join, resolve } from "node:path";
import { buildHash, shippedFiles } from "../core/build.ts";
import { verifiedBinding } from "./_native.ts";

export { verifiedBinding as verifyRuntime };

function checkDirectory(path: string, ownerOnly = false) {
  const stat = lstatSync(path);
  if (
    !stat.isDirectory() ||
    realpathSync(path) !== path ||
    stat.uid !== process.getuid?.() ||
    (ownerOnly ? (stat.mode & 0o777) !== 0o700 : !!(stat.mode & 0o022))
  )
    throw new Error("Unsafe plugin data directory");
}

function fingerprint(root: string) {
  const digest = createHash("sha256");
  const entries = readdirSync(root, { recursive: true, encoding: "utf8" }).sort();
  for (const name of entries) {
    if (name === ".ready") continue;
    const file = join(root, name);
    const stat = lstatSync(file);
    if (stat.uid !== process.getuid?.() || stat.mode & 0o022)
      throw new Error("Unsafe dependency permissions");
    if (stat.isDirectory()) continue;
    if (!stat.isFile() || stat.nlink !== 1 || stat.size > 128 * 1024 * 1024)
      throw new Error("Unsafe dependency file");
    digest
      .update(name)
      .update("\0")
      .update(createHash("sha256").update(readFileSync(file)).digest());
  }
  return digest.digest("hex");
}

const source = resolve(import.meta.dirname, "../..");
function lockDigest(root: string) {
  return createHash("sha256")
    .update(readFileSync(join(root, "package-lock.json")))
    .digest("hex");
}
type Package = { version: string; dev?: boolean; optional?: boolean; devOptional?: boolean };
function verifyPackages(root: string) {
  const { packages }: { packages: Record<string, Package> } = JSON.parse(
    readFileSync(join(root, "package-lock.json"), "utf8"),
  );
  const required = new Set([
    `node_modules/@koromix/koffi-linux-${process.arch}`,
    `node_modules/@ast-grep/napi-linux-${process.arch}-gnu`,
    `node_modules/@oxc-resolver/binding-linux-${process.arch}-gnu`,
  ]);
  for (const [path, { dev, devOptional, optional, version }] of Object.entries(packages)) {
    if (dev || devOptional || (optional && !required.has(path))) continue;
    const file = join(root, path, "package.json");
    if (
      !file.startsWith(`${root}/`) ||
      realpathSync(file) !== file ||
      JSON.parse(readFileSync(file, "utf8")).version !== version
    )
      throw new Error("Missing or stale runtime dependency");
  }
  verifiedBinding(root);
}

function stage(draft: string, lock: string, run: typeof execFileSync) {
  for (const name of shippedFiles(source)) {
    const path = join(draft, name);
    if (!path.startsWith(`${draft}/`)) throw new Error("Unsafe plugin inventory");
    mkdirSync(dirname(path), { recursive: true, mode: 0o700 });
    copyFileSync(join(source, name), path);
  }
  if (lockDigest(draft) !== lock) throw new Error("Lock changed before installation");
  run("npm", ["ci", "--ignore-scripts", "--omit=dev", "--no-bin-links", "--no-audit", "--no-fund"], {
    cwd: draft,
    timeout: 180000,
    stdio: "pipe",
    env: { PATH: process.env.PATH, HOME: process.env.HOME, PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD: "1" },
  });
  if (lockDigest(source) !== lock || lockDigest(draft) !== lock)
    throw new Error("Lock changed during installation");
  if (buildHash(draft) !== buildHash(source)) throw new Error("Plugin changed during installation");
  verifyPackages(draft);
  run(
    process.execPath,
    [
      "--input-type=module",
      "-e",
      'import "better-sqlite3"; import "koffi"; import "smol-toml"; import "valibot";',
    ],
    { cwd: draft, timeout: 5000, stdio: "pipe", env: {} },
  );
  writeFileSync(join(draft, ".ready"), fingerprint(draft), { flag: "wx", mode: 0o600 });
}

function install(data: string, folder: string, lock: string, run: typeof execFileSync) {
  const draft = mkdtempSync(join(data, ".node-"));
  const { dev: device, ino: inode } = lstatSync(draft);
  const owned = () => {
    const { dev, ino } = lstatSync(draft, { throwIfNoEntry: false }) ?? {};
    return ino === inode && dev === device && realpathSync(draft) === draft;
  };
  try {
    stage(draft, lock, run);
    if (!owned()) throw new Error("Installation draft changed");
    try {
      renameSync(draft, folder);
    } catch (error) {
      if (!["ENOTEMPTY", "EEXIST"].includes((error as NodeJS.ErrnoException).code ?? "")) throw error;
    }
  } finally {
    if (owned()) rmSync(draft, { recursive: true });
  }
}

function verifyInstall(folder: string) {
  checkDirectory(folder, true);
  const receipt = join(folder, ".ready");
  const stat = lstatSync(receipt);
  if (
    !stat.isFile() ||
    stat.nlink !== 1 ||
    (stat.mode & 0o777) !== 0o600 ||
    stat.uid !== process.getuid?.() ||
    stat.size !== 64 ||
    buildHash(folder) !== buildHash(source) ||
    readFileSync(receipt, "utf8") !== fingerprint(folder)
  )
    throw new Error("Incomplete Node runtime");
  verifyPackages(folder);
}

export function setup(args: string[], run = execFileSync) {
  const [data, project, mode, approval] = args;
  if (
    !data ||
    !project ||
    resolve(data) !== data ||
    realpathSync(project) !== project ||
    project === "/" ||
    data === project ||
    data.startsWith(`${project}/`) ||
    !lstatSync(project).isDirectory()
  )
    throw new Error("Unsafe project or data path");
  const lock = lockDigest(source);
  if (mode !== "--check" && !(mode === "--install" && approval === lock))
    throw new Error("Installation requires approval");
  const name = `node-${process.arch}-${buildHash(source)}`;
  const folder = join(data, name);
  if (!lstatSync(data, { throwIfNoEntry: false })) {
    if (realpathSync(dirname(data)) !== dirname(data)) throw new Error("Linked data directory");
    if (mode === "--check") return `APPROVAL_REQUIRED ${lock}`;
    try {
      mkdirSync(data, { mode: 0o700 });
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error;
    }
  }
  checkDirectory(data);
  if (!lstatSync(folder, { throwIfNoEntry: false })) {
    if (mode === "--check") return `APPROVAL_REQUIRED ${lock}`;
    install(data, folder, lock, run);
  }
  verifyInstall(folder);
  return `READY ${name}`;
}
