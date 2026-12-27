import { basename } from "node:path";
import type { Operation } from "./_bash.ts";
import { approval, type Paths } from "./_paths.ts";
import type { Decision } from "./_policy.ts";

const reads = new Set(["cat", "head", "tail", "less", "grep", "rg", "wc", "stat", "ls", "diff", "file"]);

function destinations(args: string[]) {
  const result: string[] = [];
  let last = "";
  for (let i = 0; i < args.length; i++) {
    const arg = args[i] ?? "";
    if (arg === "--") {
      if (i + 1 < args.length) last = args.at(-1) ?? "";
      break;
    }
    if (["-t", "--target-directory"].includes(arg)) result.push(args[++i] ?? "");
    else if (arg.startsWith("--target-directory=")) result.push(arg.slice("--target-directory=".length));
    else if (arg.startsWith("-t")) result.push(arg.slice(2));
    else if (!arg.startsWith("-")) last = arg;
  }
  if (last) result.push(last);
  return result;
}

function targets(op: Operation) {
  const [command, ...args] = op.words;
  const cmd = basename(command ?? "");
  if (op.kind !== "call") return { writes: op.kind === "write" ? op.words : [], copies: [] };
  const rest = args.join(" ");
  const read = reads.has(cmd) || (cmd === "sed" && !/(?:^| )(?:-\w*i|--in-place)/.test(rest));
  const copies = ["cp", "mv", "install", "rsync", "ln"].includes(cmd) ? destinations(args) : [];
  const writes = read ? [] : ["cp", "install", "rsync"].includes(cmd) ? [...copies] : args;
  for (const match of rest.matchAll(/(?:>>?\|?|(?<![a-zA-Z])[wW])\s*(\S+)/g)) writes.push(match[1] ?? "");
  return { writes, copies };
}

export function edits(op: Operation, work: Paths): Decision | undefined {
  const { writes, copies } = targets(op);
  if (copies.some((dest) => /\/\.dokimos$/m.test(work.spellings(op.folder, dest)))) {
    return ["ask", "Verify the settings folder."];
  }
  for (const target of writes) {
    const result = approval(work.spellings(op.folder, target));
    if (result) return result;
  }
}
