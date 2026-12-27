import type { Decision } from "./_policy.ts";

const deny: Decision = [
  "deny",
  "Dokimos only reads GitLab releases and deployments. Changes and credentials are blocked.",
];
const ask: Decision = ["ask", "Confirm this GitLab command. Dokimos needs only releases and deployments."];
const readPath =
  /^\/?projects\/[^/?$]+\/(?:deployments|environments|merge_requests|releases|repository\/(?:commits|compare|tags))(?:[/?][^$]*)?$/;
const credentials = new Set(["alias", "auth", "config", "securefile", "token", "variable"]);

function api(args: string[]): Decision | undefined {
  const paths: string[] = [];
  for (let index = 0; index < args.length; index++) {
    const arg = args[index] ?? "";
    if (!arg.startsWith("-")) {
      paths.push(arg);
      continue;
    }
    if (["-i", "--include", "--paginate", "--silent"].includes(arg)) continue;
    const option = /^--(method|hostname|jq|output)(?:=(.*))?$/.exec(
      arg.replace(/^-i*X=?(.+)?$/, (_s, value) => (value ? `--method=${value}` : "--method")),
    );
    if (!option) return deny;
    const value = option[2] ?? args[++index];
    if (!value || value.startsWith("-") || (option[1] === "method" && value.toUpperCase() !== "GET"))
      return deny;
  }
  if (paths.some((p) => /graphql\/*(?:\?|$)/.test(p))) return deny;
  const [path] = paths;
  if (paths.length === 1 && path && readPath.test(path) && !/\.\.|%2e/i.test(path)) return;
  return ask;
}

function help(words: string[]) {
  if (words.length === 0 || (words.length === 1 && ["version", "--version", "-v"].includes(words[0] ?? "")))
    return true;
  return ["-h", "--help"].includes(words.at(-1) ?? "") && !words.slice(0, -1).some((w) => /^[-$]/.test(w));
}

export function gitlab(words: string[]): Decision | undefined {
  if (help(words)) return;
  const names: string[] = [];
  for (let i = 0; i < words.length; i++) {
    const word = words[i] ?? "";
    if (word === "-R" || word === "--repo") i++;
    else if (/^(-R.|--repo=)/.test(word)) continue;
    else if (word === "api" && !names.length) return api(words.slice(i + 1));
    else if (word.startsWith("-") || names.length === 2) break;
    else names.push(word);
  }
  const [noun = "", verb = ""] = names;
  if (noun === "release" && ["list", "view"].includes(verb)) return;
  const read = ["diff", "list", "status", "view"].includes(verb);
  return read && /^[a-z]+$/.test(noun) && !credentials.has(noun) ? ask : deny;
}
