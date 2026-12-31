import { hash } from "node:crypto";
import { lstatSync, readFileSync, realpathSync } from "node:fs";
import { basename, isAbsolute, join } from "node:path";
import { Paths } from "./_paths.ts";
import type { Decision } from "./_policy.ts";

const allowed = new Set([
  "report",
  "context",
  "ticket",
  "find",
  "trace",
  "impact",
  "doctor",
  "finding",
  "plans",
]);

function safe(sub: string, rest: string[]) {
  if (sub === "export")
    return (
      rest[0] === "spec" &&
      !rest[1]?.startsWith("-") &&
      (rest.length === 2 || (rest.length === 4 && rest[2] === "--case" && !rest[3]?.startsWith("-")))
    );
  if (sub === "auth")
    return rest[0] === "status" && (rest.length === 1 || (rest.length === 2 && rest[1] === "--live"));
  if (sub === "map") return rest[0] === "sync" || rest[0] === "unresolved";
  if (sub === "records") return rest.length === 1 && !rest[0]?.startsWith("-");
  if (sub === "fact")
    return (
      (rest[0] === "list" && !rest.some((arg) => arg.startsWith("--history"))) ||
      ((rest.length === 5 || (rest.length === 7 && rest[5] === "--after")) &&
        rest[0] === "save" &&
        rest[1] === "--batch" &&
        rest[3] === "--summary") ||
      (rest.length === 6 && rest[0] === "invalidate" && rest[2] === "--batch" && rest[4] === "--version")
    );
  return allowed.has(sub);
}

function verified(argv: string[] | undefined, root: string, cwd: string) {
  if (!argv) return false;
  const [command, data, project, sub] = argv;
  if (!command || !data || !project || !sub || ![command, data, project].every(isAbsolute)) return false;
  try {
    if (realpathSync.native(command) !== join(realpathSync.native(root), "scripts/dokimos")) return false;
    const workspace = realpathSync.native(cwd);
    if (realpathSync.native(project) !== workspace) return false;
    const personal = new Paths().follow(data);
    return personal !== workspace && !personal.startsWith(`${workspace}/`);
  } catch {
    return false;
  }
}

export function launcher(argv: string[] | undefined, root: string, cwd: string) {
  return !!argv?.[3] && safe(argv[3], argv.slice(4)) && verified(argv, root, cwd);
}

const variables = `"\${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "\${CLAUDE_PLUGIN_DATA}" "\${CLAUDE_PROJECT_DIR}"`;
export function installRequest(
  input: string,
  argv: string[] | undefined,
  root: string,
  cwd: string,
): Decision | undefined {
  const request = / --request-install ([a-f0-9]{64})$/.exec(input);
  if (!request) return;
  const prefix = input.slice(0, request.index);
  if (
    prefix !== variables &&
    !(argv?.length === 5 && argv[3] === "--request-install" && verified(argv, root, cwd))
  )
    return;
  const lock = join(root, "package-lock.json");
  if (!lstatSync(lock).isFile() || hash("sha256", readFileSync(lock)) !== request[1])
    return ["deny", "The package lock changed. Run the setup check again before requesting approval."];
  const command = `${prefix} --install ${request[1]}`;
  return [
    "ask",
    `Install locked npm packages in private plugin storage with install scripts disabled? Choosing No installs nothing.\n${command}`,
    { command },
  ];
}

function strayRequest(words: string[]) {
  const position = words.findIndex((word) => basename(word) === "dokimos");
  const shell = ["bash", "sh"].includes(basename(words[0] ?? ""));
  if (position < 0 || (position > 0 && !shell)) return false;
  const args = words.slice(position + 1);
  const end = args.includes("--") ? args.indexOf("--") : args.length;
  return args.slice(0, end).some((arg) => /^--request-install(?:=|$)/.test(arg));
}
export function malformedRequest(calls: string[][]): Decision | undefined {
  if (!calls.some(strayRequest)) return;
  return [
    "deny",
    'Nothing was installed. The Guard reviews an install request in one form only: "<plugin>/scripts/dokimos" "<data>" "<project>" --request-install <lock>. Run it as its own command from the project folder with full paths, an unquoted lock and nothing added. If it already looks like this, ask the user to reopen the project.',
  ];
}
