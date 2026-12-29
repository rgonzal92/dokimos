import { homedir } from "node:os";
import { basename, resolve } from "node:path";
import { Language, type Node, Parser } from "web-tree-sitter";

type Word = { text: string; dynamic?: boolean };
export type Request = { action: string; args: string[]; folder: string; override: boolean };

const actions = ["new", "create", "merge", "ready"];
// Words that can come before a command. After time or !, the parser also reads shell keywords as commands.
const wrappers = new Set(
  "time env command builtin exec sudo nohup nice timeout xargs setsid ! { do then else if elif while until".split(
    " ",
  ),
);
const overrides = /^(?:GH_REPO|GIT_DIR|GIT_WORK_TREE)=/;
// Constructs that run their commands in order and in the same shell.
const sequential = ["program", "list", "redirected_statement"];
const scopes = [...sequential, "compound_statement", "subshell", "command_substitution"];
const isolated = ["subshell", "command_substitution", "process_substitution"];

let parser: Promise<Parser> | undefined;
async function load() {
  await Parser.init();
  const grammar = resolve(import.meta.dirname, "../dist/tree-sitter-bash.wasm");
  return new Parser().setLanguage(await Language.load(grammar));
}
async function parse(script: string) {
  parser ??= load();
  const root = (await parser).parse(script)?.rootNode;
  if (!root) throw Error("Cannot read the command.");
  return root;
}
const children = (node: Node) => node.children.filter((child) => child !== null);
const loose = (text: string): Word[] =>
  text
    .replace(/\\\n/g, " ")
    .split(/\s+/)
    .filter(Boolean)
    .map((part) => ({ text: part }));
function word(node: Node): Word {
  const dynamic = node.descendantsOfType([
    "expansion",
    "simple_expansion",
    "command_substitution",
    "process_substitution",
    "arithmetic_expansion",
  ]).length;
  if (dynamic) return { text: node.text.replace(/^"/, ""), dynamic: true };
  const text = node.text.replace(
    /'([^']*)'|"((?:\\.|[^"\\])*)"|\\(.)/gs,
    (_, single?: string, double?: string, escaped?: string) =>
      single ?? double?.replace(/\\([$`"\\\n])/g, "$1") ?? escaped ?? "",
  );
  return { text };
}
// Returns the arguments that the parser stored with a redirect instead of its command.
function redirected(node: Node, source: string): Word[] {
  if (node.type === "herestring_redirect") return [];
  const words: Word[] = [];
  let targets = node.type === "heredoc_redirect" || node.child(0)?.type.endsWith("&-") ? 0 : 1;
  for (const [i, child] of children(node).entries()) {
    const field = node.fieldNameForChild(i);
    if (child.type.endsWith("&-")) targets = 0;
    // A shell can read a long number before a redirect as an argument.
    if (field === "descriptor" && child.text.length > 1) words.push({ text: child.text });
    else if (child.type.endsWith("_redirect")) words.push(...redirected(child, source));
    else if (field === "argument" || (field === "destination" && targets-- <= 0)) words.push(word(child));
  }
  return words;
}
function commandWords(command: Node, source: string) {
  const words: Word[] = [];
  let end = command.startIndex;
  const add = (node: Node) => {
    words.push(...loose(source.slice(end, node.startIndex)));
    end = node.endIndex;
    if (node.type.endsWith("_redirect")) words.push(...redirected(node, source));
    else words.push(word(node));
  };
  for (const child of children(command)) add(child);
  // A redirect after the last command of a list or pipeline is stored with the whole group.
  for (let node = command; node.parent; node = node.parent) {
    const parent = node.parent;
    if (parent.type === "redirected_statement") {
      for (const child of children(parent)) if (child.startIndex >= node.endIndex) add(child);
    } else if (
      !["list", "pipeline", "negated_command"].includes(parent.type) ||
      parent.lastChild?.id !== node.id
    )
      break;
  }
  return words;
}
// Finds a subcommand after any options. Reports when an earlier argument is only known at run time.
function find(words: Word[], names: string[]) {
  let unclear = false;
  for (const [i, { text, dynamic }] of words.entries()) {
    if (!dynamic && names.includes(text)) return { at: i, unclear };
    if (dynamic || /^(?:\d+|\{\w+\})$/.test(text)) unclear = true;
    else if (!text.startsWith("-") && !words[i - 1]?.text.startsWith("-")) break;
  }
}
// Finds one of the named commands, directly or after a wrapper.
function locate(words: Word[], names: string[]) {
  const named = ({ text }: Word) => names.includes(basename(text));
  const start = words.findIndex(({ text }) => !/^\w+\+?=/.test(text));
  const first = basename(words[start]?.text ?? "");
  // The parser stores a long descriptor before the command as its first word.
  if (wrappers.has(first) || /^(?:\d+|\{\w+\})$/.test(first)) return { start: words.findIndex(named), first };
  return { start: names.includes(first) ? start : -1, first };
}
function request(command: Node, source: string) {
  const words = commandWords(command, source);
  const { start, first } = locate(words, ["gh"]);
  if (start < 0) return;
  const rest = words.slice(start + 1);
  const group = find(rest, ["pr"]);
  if (!group) return;
  const others = rest.toSpliced(group.at, 1);
  const action = find(others.slice(group.at), actions);
  const at = group.at + (action?.at ?? 0);
  if (!action) return;
  return {
    action: others[at]?.text ?? "",
    args: others.toSpliced(at, 1).map(({ text }) => text),
    override: words.slice(0, start).some(({ text }) => overrides.test(text)),
    unclear: group.unclear || action.unclear || first === "xargs" || /^[\d{]/.test(first),
  };
}
function ancestors(node: Node) {
  const found = [node];
  for (let up = node.parent; up; up = up.parent) found.push(up);
  return found;
}
// Follows one folder change. Returns undefined when it may not apply to the later command.
function follow(folder: string, change: Node, command: Node, source: string) {
  const above = ancestors(command);
  const path = ancestors(change);
  const shared = path.findIndex((node) => above.some(({ id }) => id === node.id));
  const between = path.slice(0, shared);
  if (between.slice(1).some(({ type }) => isolated.includes(type))) return folder;
  if (!between.slice(1).every(({ type }) => sequential.includes(type))) return;
  if (!scopes.includes(path[shared]?.type ?? "")) return;
  if (between.some((node) => node.nextSibling?.type === "&" || node.previousSibling?.type === "||")) return;
  // After &&, the change only applies for sure to later commands in the same list.
  if (change.previousSibling?.type === "&&" && path[shared]?.type !== "list") return;
  const words = commandWords(change, source).filter(({ text }, i) => i > 1 || text !== "command");
  const [name, target, ...extra] = words.filter(({ text }) => text !== "--");
  if (name?.text !== "cd" || !target || target.dynamic || extra.length || /^(?:-|~[^/])/.test(target.text))
    return;
  return resolve(folder, target.text.replace(/^~(?=\/|$)/, homedir()));
}

/** Lists the pull request commands in a script. Returns undefined when one can't be read reliably. */
export async function pullRequests(text: string, cwd: string): Promise<Request[] | undefined> {
  // The parser can't read a heredoc followed by 2>&1 and a pipe. Dropping that redirect changes nothing here.
  const script = text.replace(/(<<-?\s*[\w'"]+)[ \t]+2>&1(?=[ \t]*\|)/g, "$1");
  const root = await parse(script);
  if (root.hasError) return;
  const all = root.descendantsOfType("command").filter((node) => node !== null);
  const changes = all.filter(
    (node) => locate(commandWords(node, script), ["cd", "pushd", "popd"]).start >= 0,
  );
  const override = root
    .descendantsOfType("variable_assignment")
    .some((node) => overrides.test(node?.text ?? ""));
  const requests: Request[] = [];
  for (const command of all) {
    const found = request(command, script);
    if (!found) continue;
    if (found.unclear || ancestors(command).some(({ type }) => type === "function_definition")) return;
    let folder: string | undefined = cwd;
    for (const change of changes)
      if (change.startIndex < command.startIndex && folder !== undefined)
        folder = follow(folder, change, command, script);
    if (folder === undefined) return;
    requests.push({ ...found, folder, override: override || found.override });
  }
  return requests;
}
