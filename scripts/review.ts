import { execFileSync } from "node:child_process";
import { resolve } from "node:path";
import type { HookEvent } from "./budget.ts";

class Refusal extends Error {}
type Repo = { url: string; nameWithOwner: string; defaultBranchRef: { name: string } };
function read(cwd: string, cmd: string, ...args: string[]) {
  return execFileSync(cmd, args, { cwd, encoding: "utf8", stdio: "pipe", timeout: 15000 }).trim();
}
function options(args: string[], merging: boolean) {
  const flags = new Map<string, string>();
  const rest = [];
  const names: Record<string, string> = merging ? {} : { "-d": "--draft" };
  const known: Record<string, string> = {
    "-R": "--repo",
    "-b": "--body",
    "-t": "--title",
    "-F": "--body-file",
    ...(merging ? { "-A": "--author-email" } : { "-B": "--base", "-H": "--head", "-m": "--milestone" }),
  };
  const keys = new Set([...Object.values(known), "--subject", "--match-head-commit"]);
  const switches = merging ? /^-[smrd](?=[^=])/ : /^-[dfew](?=[^=])/;
  for (let i = 0; i < args.length; i++) {
    let arg = args[i] ?? "";
    // Splits joined short options such as -sd.
    for (; switches.test(arg); arg = `-${arg.slice(2)}`)
      flags.set(names[arg.slice(0, 2)] ?? arg.slice(0, 2), "");
    const short = known[arg.slice(0, 2)];
    const sep = short || /^-\w=/.test(arg) ? 2 : arg.startsWith("--") ? arg.indexOf("=") : -1;
    const name = short ?? (sep >= 0 ? arg.slice(0, sep) : arg);
    const value = sep >= 0 ? arg.slice(sep).replace(/^=/, "") : "";
    if (keys.has(name)) {
      const data = value || (short || sep < 0 ? args[++i] : "");
      if (!data) throw new Refusal("Check PR arguments.");
      flags.set(name, data);
    } else if (arg.startsWith("-")) flags.set(names[name] ?? name, value);
    else rest.push(arg);
  }
  const enabled = (name: string) => /^(?:1|true|t|)$/i.test(flags.get(name) ?? "false");
  return { enabled, rest, flags };
}
function creation(root: string, branch: string, repo: Repo, flags: Map<string, string>) {
  const configured = read(root, "git", "config", "--default", "", "--get", `branch.${branch}.gh-merge-base`);
  const base = flags.get("--base") || configured || repo.defaultBranchRef.name;
  const target = flags.get("--head") || branch;
  if (![branch, `${repo.nameWithOwner.split("/")[0]}:${branch}`].includes(target))
    throw new Refusal("Check out the requested PR head first.");
  const baseName = `refs/heads/${base}`,
    headName = `refs/heads/${branch}`;
  const remote = read(root, "git", "ls-remote", "--refs", "origin", baseName, headName);
  const refs = new Map(
    remote.split("\n").map((line) => {
      const [sha, name] = line.split("\t");
      return [name, sha];
    }),
  );
  return { baseRefName: base, baseRefOid: refs.get(baseName), headRefOid: refs.get(headName) };
}
function details(root: string, branch: string, repo: Repo, rest: string[]) {
  const foreign = rest.find((id) => id.includes("://") && !id.startsWith(`${repo.url}/pull/`));
  const extra = foreign ?? rest[1];
  if (extra !== undefined)
    throw new Refusal(
      `Specify one PR in the current repository. Unexpected argument ${JSON.stringify(extra.slice(0, 100))}.`,
    );
  const fields = "baseRefName,baseRefOid,headRefName,headRefOid,isCrossRepository";
  const pr = JSON.parse(read(root, "gh", "pr", "view", ...rest, "--json", fields));
  if (pr.isCrossRepository !== false || pr.headRefName !== branch)
    throw new Refusal("Check out the PR branch in its repository first.");
  return pr;
}
function verify(project: string, cwd: string, action: string, args: string[], override: boolean) {
  const { flags, enabled, rest } = options(args, action === "merge");
  const creating = action === "create" || action === "new";
  if (
    enabled("--help") ||
    (creating && (enabled("--draft") || enabled("--dry-run"))) ||
    (action === "ready" && enabled("--undo"))
  )
    return;
  if (override) throw new Refusal("Remove the repository override and run gh from the PR worktree.");
  const root = read(cwd, "git", "rev-parse", "--show-toplevel");
  const common = (dir: string) => read(dir, "git", "rev-parse", "--path-format=absolute", "--git-common-dir");
  if (common(root) !== common(project)) throw new Refusal("Use a worktree of this repository.");
  const branch = read(root, "git", "branch", "--show-current");
  if (!branch || read(root, "git", "status", "--porcelain"))
    throw new Refusal("Use a clean worktree on the PR branch.");
  const head = read(root, "git", "rev-parse", "HEAD");
  const repo: Repo = JSON.parse(
    read(root, "gh", "repo", "view", "--json", "nameWithOwner,defaultBranchRef,url"),
  );
  const name = flags.get("--repo")?.toLowerCase();
  if (
    name &&
    ![repo.nameWithOwner.toLowerCase(), repo.url.replace(/^https:\/\//, "").toLowerCase()].includes(name)
  )
    throw new Refusal("Use the PR repository.");
  const refs = creating ? creation(root, branch, repo, flags) : details(root, branch, repo, rest);
  if (
    head !== refs.headRefOid ||
    (flags.has("--match-head-commit") && flags.get("--match-head-commit") !== head)
  )
    throw new Refusal("PR head differs from HEAD. Sync the branch and push the tested commit.");
  if (
    !refs.baseRefOid ||
    read(root, "git", "rev-parse", "--verify", `refs/remotes/origin/${refs.baseRefName}`) !== refs.baseRefOid
  )
    throw new Refusal("PR base differs from the local base. Fetch origin and recheck.");
}
export async function review(project: string, event: HookEvent) {
  const input = event.tool_input;
  const script = input?.command ?? input?.cmd ?? "";
  if (!/\bgh\b.*\bpr\b.*\b(?:new|create|merge|ready)\b/s.test(script)) return;
  try {
    // Loaded here so that the other hooks work before dependencies are installed.
    const { pullRequests } = await import("./pr-requests.ts").catch(() => {
      throw new Refusal("Run npm ci --ignore-scripts first.");
    });
    const requests = await pullRequests(script, resolve(event.cwd ?? project, input?.workdir ?? "."));
    if (!requests) throw new Refusal("Run the plain gh pr command on its own.");
    for (const { action, args, folder, override } of requests)
      verify(project, folder, action, args, override || !!process.env.GH_REPO);
  } catch (error) {
    const reason =
      error instanceof Refusal ? error.message : "Check Git, gh authentication and PR arguments.";
    throw Error(
      `Cannot verify the PR. ${reason} Fetch origin and retry from the PR worktree, or create a draft.`,
    );
  }
}
