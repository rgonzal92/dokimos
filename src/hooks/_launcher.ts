import { realpathSync } from "node:fs";
import { isAbsolute, join } from "node:path";
import { Paths } from "./_paths.ts";

const allowed = new Set([
  "report",
  "context",
  "ticket",
  "find",
  "trace",
  "impact",
  "doctor",
  "audit",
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
  return allowed.has(sub);
}

export function launcher(argv: string[] | undefined, root: string, cwd: string) {
  if (!argv) return false;
  const [command, data, project, sub, ...rest] = argv;
  if (!command || !data || !project || !sub || ![command, data, project].every(isAbsolute)) return false;
  try {
    if (realpathSync.native(command) !== join(realpathSync.native(root), "scripts/dokimos")) return false;
    const workspace = realpathSync.native(cwd);
    if (realpathSync.native(project) !== workspace) return false;
    const personal = new Paths().follow(data);
    if (personal === workspace || personal.startsWith(`${workspace}/`)) return false;
    return safe(sub, rest);
  } catch {
    return false;
  }
}
