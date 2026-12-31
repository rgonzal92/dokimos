import { basename } from "node:path";
import { commands, type Operation } from "./_bash.ts";
import { gitlab } from "./_gitlab.ts";
import { installRequest, launcher, malformedRequest } from "./_launcher.ts";
import { PathLimit, Paths, protectedRoot, tooLong } from "./_paths.ts";
import { type Decision, humanOnly, jira } from "./_policy.ts";
import { allowedHosts } from "./_settings.ts";
import { edits } from "./_writes.ts";

const readJira =
  /^(?:jira (?:workitem (?:view|search|(?:comment|link|attachment) list)|project (?:view|list))|(?:jira )?auth status)(?: |$)/;
function jiraWrite(args: string[]) {
  const last = args.at(-1);
  if (
    last &&
    ["-h", "--help", "--version"].includes(last) &&
    !args.slice(0, -1).some((arg) => arg.startsWith("-"))
  )
    return false;
  const rest = args.join(" ");
  return rest !== "version" && !readJira.test(rest);
}

function external(rest: string, hosts: Set<string>) {
  const verb = /(?:^| )(?:-X|--(?:request|method)[ =])?\s*(?:POST|PATCH|PUT|DELETE)\b/i;
  const body = /(?:^| )(?:-[dFT]|--(?:data|json|post-|form|upload-file))/;
  if (!verb.test(rest) && !body.test(rest)) return false;
  const urls = Array.from(rest.toLowerCase().matchAll(/https?:\/\/([^/?#\s]+)/g), (match) => match[1] ?? "");
  return (
    !urls.length ||
    urls.some((host) => host.includes("@") || (!hosts.has(host) && !hosts.has(host.split(":")[0] ?? "")))
  );
}

function check(words: string[], hosts: () => Set<string>, input: string): Decision | undefined {
  const [name, ...args] = words;
  const cmd = basename(name ?? "");
  const rest = args.join(" ");
  const lock = args[args.indexOf("--install") + 1] ?? "";
  if (
    args.includes("--install") &&
    (cmd === "dokimos" ||
      /^[a-f0-9]{64}$/.test(lock) ||
      (args[2] === "--install" && /[$\x60]/.test(lock)) ||
      (["node", "bash", "sh"].includes(cmd) &&
        args.some((arg) => ["dokimos", "launch.ts", "node-runtime.mjs"].includes(basename(arg)))))
  )
    return ["ask", `Confirm this direct Dokimos install. Review the lock fingerprint and command.\n${input}`];
  if (cmd === "glab") return gitlab(args);
  if (cmd === "acli" && jiraWrite(args)) return jira;
  if (
    ["dokimos", "node", "bash", "sh"].includes(cmd) &&
    args.some((arg, i) => arg === "export" && args[i + 1] === "spec") &&
    args.some((arg) => /^--(?:out|overwrite)(?:=|$)/.test(arg))
  )
    return ["ask", "Confirm the test draft destination and any replacement."];
  if (
    cmd === "rm" &&
    args.some((arg) => /^-(?:\w*[rfR]|-recursive|-force)/.test(arg)) &&
    args.some(protectedRoot)
  )
    return ["deny", "Removing a protected folder is blocked."];
  if (cmd === "git" && /(?:^| )(?:push .*?(?:-f\b|--force)|clean .*?-\w*f|reset .*?--hard)/.test(rest))
    return ["ask", "Confirm this destructive Git command."];
  if (
    ["psql", "sqlite3", "mysql", "sqlcmd", "echo"].includes(cmd) &&
    /\b(?:drop\s+(?:database|table)|truncate)\b/i.test(rest)
  )
    return ["ask", "Confirm this destructive SQL statement."];
  if (["curl", "wget", "xh"].includes(cmd) && external(rest, hosts()))
    return ["ask", "Confirm this HTTP write to an unlisted or unclear host."];
}

function commandPolicy(ops: Operation[], cwd: string, input: string) {
  let question: Decision | undefined;
  let hosts: Set<string> | undefined;
  function configured() {
    hosts ??= allowedHosts(cwd);
    return hosts;
  }
  for (const op of ops) {
    if (op.kind !== "call") continue;
    const result = check(op.words, configured, input);
    if (op.words.includes("readback") && op.words.some((word) => basename(word) === "dokimos"))
      question = ["ask", "Approve this independent API read?"];
    if (result?.[0] === "deny") return result;
    question ??= result;
  }
  return question;
}

function pathPolicy(ops: Operation[], reportRecord: boolean) {
  const work = new Paths();
  try {
    if (!reportRecord)
      for (const op of ops) {
        const tokens = op.kind === "call" ? op.words.slice(1) : op.words;
        if (tokens.some((token) => work.spellings(op.folder, token).includes("console-raw")))
          return humanOnly;
      }
    for (const op of ops) {
      if (op.folder.length > 4096) return tooLong;
      const grant = edits(op, work);
      if (grant) return grant;
    }
  } catch (error) {
    if (error instanceof PathLimit) return tooLong;
    throw error;
  }
}

export async function shell(input: unknown, root: string, cwd: string): Promise<Decision | undefined> {
  if (typeof input !== "string" || !input.trim()) return;
  const parsed = input.length <= 131_072 ? await commands(input, root, cwd) : undefined;
  if (!parsed) return ["deny", "The command exceeded the Guard limit. Split it into smaller commands."];
  const { ops, unclear, argv } = parsed;
  const risk = commandPolicy(ops, cwd, input);
  if (risk?.[0] === "deny") return risk;
  const safe = launcher(argv, root, cwd);
  const reportRecord = safe && argv?.[3] === "report" && argv.includes("--record");
  if (!reportRecord && input.includes("console-raw")) return humanOnly;
  const calls = ops.map((op) => (op.kind === "call" ? op.words : []));
  const request = installRequest(input, argv, root, cwd) ?? malformedRequest(calls);
  if (request?.[0] === "deny") return request;
  const decision = pathPolicy(ops, reportRecord) ?? risk;
  if (decision) return decision;
  if (unclear) return ["ask", "Bash syntax was unclear. Review the command."];
  return request ?? (safe ? ["allow", "Safe Dokimos launcher command."] : undefined);
}
