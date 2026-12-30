import { lstatSync, opendirSync, realpathSync, type Stats } from "node:fs";
import { homedir } from "node:os";
import { append, expand, Paths, protectedRoot } from "./_paths.ts";
import { record } from "./_policy.ts";
import { settings } from "./_settings.ts";

const source =
  /.+\.(?:[cm]?[jt]sx?|cs|fsx?|vb|pyi?|go|java|kt[s]?|scala|rb|php|vue|svelte|astro|sql|ya?ml|graphql|gql|html|s?css|less|jsonc?|toml|mdx?|rs|swift|c|h|cpp|hpp|cc|hh|cxx|zig|lua|exs?|erl|hrl|clj[cs]?|dart|sh|bash|zsh|ps1|pl|pm|r|jl|hs|ml[i]?|nim|sol|proto|xml|tf)$/i;
const camel = /(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])/g;
const privateNames = [
  /\/\.|secret|credential|passw(?!ord-form\.)|passphrase|passcode|token|private|dotenv/,
  /\/(?:environment\.[^/]+\.[jt]s|(?:appsettings[^/]*|local\.settings|launchsettings)\.json)(?:\/|$)/,
  /key(?:store|file|chain|ring|pair|vault)|(?:api|access|auth|signing|encryption|master|ssh|rsa)-?key/,
  /(?<![a-z])(?:env|creds?|id[-_](?:rsa|dsa|ecdsa|ed25519))(?![a-z])|\.allow(?![a-z])/,
  /\/(?:keys?|(?:priv|jwt|license|client|host|prod)-?keys?)(?:[./]|$)/,
];
const folders = new Set(["src", "hooks", "skills", "docs", "scripts"]);
const files = new Set(["GLOSSARY.md", ".claude-plugin/plugin.json", "scripts/check-env"]);

function privateName(path: string) {
  const names = `${path.replace(camel, "-")}\n${path}`.toLowerCase();
  return privateNames.some((pattern) => pattern.test(names));
}

function direct(path: string) {
  return !path.split("/").some((part) => !part || part === ".." || part === ".");
}

function pluginPath(path: string, root: string) {
  const relative = path.slice(root.length + 1);
  if (!direct(relative)) return false;
  if (!files.has(relative) && (!folders.has(relative.split("/")[0] ?? "") || privateName(`/${relative}`)))
    return false;
  return realpathSync.native(path) === `${realpathSync.native(root)}/${relative}`;
}

function configured(path: string, cwd: string, directory: boolean) {
  const { repos } = settings(cwd);
  if (!Array.isArray(repos)) return false;
  const home = `${realpathSync.native(homedir()).toLowerCase()}/`;
  const base = realpathSync.native(cwd);
  const paths = new Paths();
  for (const repo of repos) {
    if (!record(repo) || typeof repo.root !== "string" || !repo.root.trim()) continue;
    const root = paths.follow(append(base, expand(repo.root)), true);
    if (!root || protectedRoot(root) || home.startsWith(`${root.toLowerCase()}/`)) continue;
    if (path.startsWith(`${root}/`) || (directory && path === root)) return true;
  }
  return false;
}

function file(path: string, info: Stats, plugin: boolean) {
  return info.isFile() && info.nlink === 1 && (plugin || source.test(path));
}

const grepFields = new Set([
  "path",
  "pattern",
  "glob",
  "type",
  "output_mode",
  "-i",
  "-n",
  "-B",
  "-A",
  "-C",
  "context",
  "-o",
  "head_limit",
  "offset",
  "multiline",
]);
const globFields = new Set(["path", "pattern"]);
const control = /[\p{C}\p{Zl}\p{Zp}]/u;

function validGlob(value: unknown) {
  return (
    typeof value === "string" &&
    /^[A-Za-z0-9_.*?/-]{1,500}$/.test(value) &&
    !value.startsWith("-") &&
    direct(value) &&
    !privateName(`/${value}`)
  );
}

function searchArgs(tool: string, args: Record<string, unknown>) {
  const { pattern, glob, type } = args;
  if (typeof pattern !== "string" || !pattern || pattern.startsWith("-") || pattern.includes("\0"))
    return false;
  const fields = tool === "Glob" ? globFields : grepFields;
  if (Object.keys(args).some((key) => !fields.has(key))) return false;
  if (tool === "Glob") return validGlob(pattern);
  if ("glob" in args && !validGlob(glob)) return false;
  return !("type" in args) || (typeof type === "string" && /^[a-z0-9]+$/.test(type));
}

function tree(path: string, plugin: string | undefined) {
  const pending = [path];
  let remaining = 4096;
  while (pending.length) {
    const dir = opendirSync(pending.pop() ?? path);
    try {
      for (let item = dir.readSync(); item; item = dir.readSync()) {
        const target = append(dir.path, item.name);
        const exception = plugin && files.has(target.slice(plugin.length + 1));
        if (--remaining < 0 || control.test(item.name) || (!exception && privateName(`/${item.name}`)))
          return false;
        const info = lstatSync(target);
        if (info.isDirectory()) pending.push(target);
        else if (!file(target, info, !!plugin)) return false;
      }
    } finally {
      dir.closeSync();
    }
  }
  return true;
}

export function inspect(
  path: string,
  root: string,
  cwd: string,
  tool: string,
  args: Record<string, unknown>,
) {
  if (path.length > 4096 || control.test(path)) return false;
  if (tool !== "Read" && (/[*?[\]{}!\\]/.test(path) || !searchArgs(tool, args))) return false;
  const plugin = path === root || path.startsWith(`${root}/`);
  const info = lstatSync(path);
  if (plugin) {
    if (!pluginPath(path, root)) return false;
  } else if (
    privateName(path) ||
    realpathSync.native(path) !== path ||
    !configured(path, cwd, info.isDirectory())
  )
    return false;
  if (info.isDirectory()) return tool !== "Read" && tree(path, plugin ? root : undefined);
  return tool !== "Glob" && file(path, info, plugin);
}
