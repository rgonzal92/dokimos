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

export class SetupError extends Error {}
export function withHint<T>(hint: string, action: () => T): T {
  try {
    return action();
  } catch (error) {
    throw error instanceof SetupError ? error : new SetupError(hint, { cause: error });
  }
}
export const badLocation =
  "Dokimos cannot use this project or plugin data path. Open the project from its real folder and keep plugin data in a real folder outside it. Then run /dokimos:setup.";
const wrongLock =
  "The lock does not match this plugin version. Run setup preflight --json again and request approval for the lock it reports.";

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

function installHint(cause: unknown) {
  const error = cause as { status?: number; stderr?: Buffer | string; code?: string } | null;
  const stderr = error?.stderr?.slice(0, 8192).toString() ?? "";
  const code = /^npm (?:error|ERR!) code ([A-Z0-9_]+)[ \t]*\r?$/m.exec(stderr)?.[1] ?? error?.code ?? "";
  const exit = Number.isInteger(error?.status) ? ` (exit ${error?.status})` : "";
  const reason = installReason(code);
  return `npm could not install the locked packages${exit}, so nothing was kept. ${reason} Then request the install again.`;
}

function installReason(code: string) {
  if (["E404", "ETARGET"].includes(code))
    return `${code} — package or version not found. Check the configured registry.`;
  if (["E401", "E403", "ENEEDAUTH"].includes(code))
    return `${code} — check registry authentication and access.`;
  if (["EAI_AGAIN", "ENOTFOUND", "ECONNREFUSED", "ENETUNREACH", "ECONNRESET", "EHOSTUNREACH"].includes(code))
    return `${code} — check network access to the registry.`;
  if (
    [
      "CERT_HAS_EXPIRED",
      "SELF_SIGNED_CERT_IN_CHAIN",
      "UNABLE_TO_VERIFY_LEAF_SIGNATURE",
      "UNABLE_TO_GET_ISSUER_CERT_LOCALLY",
    ].includes(code)
  )
    return `${code} — check registry certificate trust.`;
  if (code === "ETIMEDOUT") return "ETIMEDOUT — the install timed out. Check network access to the registry.";
  if (code === "ENOENT") return "ENOENT — check npm and required files.";
  if (code === "EINTEGRITY") return "EINTEGRITY — check registry package integrity.";
  return "Check that npm runs and can reach its registry.";
}

function stage(draft: string, lock: string, run: typeof execFileSync) {
  for (const name of shippedFiles(source)) {
    const path = join(draft, name);
    if (!path.startsWith(`${draft}/`)) throw new Error("Unsafe plugin inventory");
    mkdirSync(dirname(path), { recursive: true, mode: 0o700 });
    copyFileSync(join(source, name), path);
  }
  if (lockDigest(draft) !== lock) throw new SetupError(wrongLock);
  try {
    run("npm", ["ci", "--ignore-scripts", "--omit=dev", "--no-bin-links", "--no-audit", "--no-fund"], {
      cwd: draft,
      timeout: 180000,
      stdio: "pipe",
      env: { PATH: process.env.PATH, HOME: process.env.HOME, PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD: "1" },
    });
  } catch (cause) {
    throw new SetupError(installHint(cause), { cause });
  }
  if (lockDigest(source) !== lock || lockDigest(draft) !== lock) throw new SetupError(wrongLock);
  if (buildHash(draft) !== buildHash(source))
    throw new SetupError("The plugin changed during installation, so nothing was kept. Run /dokimos:setup.");
  withHint(
    "npm finished, but the installed packages are incomplete or do not load, so nothing was kept. Check that npm settings do not leave out optional packages, then run /dokimos:setup.",
    () => {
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
    },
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

function checkLocation(data: string, project: string) {
  if (
    resolve(data) !== data ||
    realpathSync(project) !== project ||
    project === "/" ||
    data === project ||
    data.startsWith(`${project}/`) ||
    !lstatSync(project).isDirectory() ||
    realpathSync(dirname(data)) !== dirname(data)
  )
    throw new Error("Unsafe project or data path");
}

function prepareStorage(data: string) {
  if (!lstatSync(data, { throwIfNoEntry: false }))
    try {
      mkdirSync(data, { mode: 0o700 });
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error;
    }
  checkDirectory(data);
}

export function setup(args: string[], run = execFileSync) {
  const [data = "", project = "", mode, approval] = args;
  withHint(badLocation, () => checkLocation(data, project));
  const lock = lockDigest(source);
  if (mode === "--install" && approval !== lock) throw new SetupError(wrongLock);
  if (mode !== "--check" && mode !== "--install") throw new Error("Unknown setup mode");
  const name = `node-${process.arch}-${buildHash(source)}`;
  const folder = join(data, name);
  if (mode === "--check" && !lstatSync(data, { throwIfNoEntry: false })) return `APPROVAL_REQUIRED ${lock}`;
  withHint(
    "The plugin data folder must be a real folder that belongs to you and that others cannot change. Correct its owner or permissions, then run /dokimos:setup.",
    () => prepareStorage(data),
  );
  if (!lstatSync(folder, { throwIfNoEntry: false })) {
    if (mode === "--check") return `APPROVAL_REQUIRED ${lock}`;
    withHint(
      "Dokimos could not save the private installation, so nothing was kept. Check free disk space, then run /dokimos:setup.",
      () => install(data, folder, lock, run),
    );
  }
  withHint(
    "The installed Dokimos packages are damaged or were changed. Move the node-* folders out of plugin data, then run /dokimos:setup.",
    () => verifyInstall(folder),
  );
  return `READY ${name}`;
}
