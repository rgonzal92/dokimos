import { hash } from "node:crypto";
import { readFileSync } from "node:fs";
import { basename, join } from "node:path";
import { Language, type Node, Parser } from "web-tree-sitter";
import { append, expand } from "./_paths.ts";

declare global {
  interface EmscriptenModule {
    wasmBinary: Uint8Array;
  }
}

function wasm(path: string, digest: string) {
  const bytes = readFileSync(path);
  if (hash("sha256", bytes) !== digest) throw new Error("Guard parser damaged.");
  return bytes;
}

async function initialize(root: string) {
  const dist = join(root, "dist");
  const runtime = wasm(
    join(dist, "web-tree-sitter.wasm"),
    "b64cf74c14a04c90fd4fc8a343632fd25a29ef9d91ae0ada0fe3eaf80cdcd658",
  );
  const bash = wasm(
    join(dist, "tree-sitter-bash.wasm"),
    "8292919c88a0f7d3fb31d0cd0253ca5a9531bc1ede82b0537f2c63dd8abe6a7a",
  );
  await Parser.init({ wasmBinary: runtime });
  return new Parser().setLanguage(await Language.load(bash));
}

let initialized: Promise<Parser> | undefined;

function command(node: Node) {
  const name = node.childForFieldName("name");
  return name ? [name, ...node.childrenForFieldName("argument")].map((n) => word(n.text)) : [];
}

// Bash permits another command after a heredoc opener on the same line.
function commandOrError(node: Node) {
  if (node.type === "command") return command(node);
  const words = node.childrenForFieldName("argument").map((arg) => word(arg.text));
  if (node.firstNamedChild?.type === "command_name") words.unshift(word(node.firstNamedChild.text));
  return words;
}

// Strip shell quoting from one grammar-delimited word without expanding or executing it.
function word(value: string) {
  return value.replace(
    /'([^']*)'|"((?:\\.|[^"\\])*)"|\\(.)/gs,
    (_match, single, double, escaped) => single ?? double?.replace(/\\(["$\\\x60])/g, "$1") ?? escaped,
  );
}
const wrappers = new Map<string, string>([
  ["command", ""],
  ["exec", "a"],
  ["--", ""],
  ["nohup", ""],
  ["setsid", ""],
  ["time", "fo"],
  ["sudo", "ugpCDhRTU"],
  ["env", "uC"],
  ["timeout", "sk"],
  ["nice", "n"],
  ["xargs", "IdaEnLPs"],
]);

function unwrap(words: string[]) {
  let wrapper = "";
  let start = 0;
  while (start < words.length) {
    const raw = words[start] ?? "";
    const cmd = basename(raw);
    const opts = wrappers.get(wrapper);
    if (wrappers.has(cmd)) wrapper = cmd;
    else if (wrapper === "command" && /^-.*[vV]/.test(raw)) return [];
    else if (opts !== undefined && /^-.+/.test(raw)) {
      if (raw.length === 2 && opts.includes(raw.slice(1))) start++;
    } else if (!/^\w+=/.test(raw) && !(wrapper === "timeout" && /^[\d.]+[smhd]?$/.test(raw))) break;
    start++;
  }
  return start ? words.slice(start) : words;
}

export type Operation = { kind: "call" | "read" | "write"; words: string[]; folder: string };
const scopes = ["subshell", "command_substitution", "process_substitution"];
type Scope = { folder: string; end: number; call?: Operation };

function trackDirectory(scope: Scope, call: Operation) {
  const words = unwrap(call.words);
  if (words[0] === "cd" && call.folder.length <= 4096) {
    scope.folder = append(call.folder, expand(words.length > 1 ? (words.at(-1) ?? "") : "~"));
  }
}

function redirect(node: Node, scope: Scope): Operation {
  // The grammar groups arguments following a redirect under its destination field.
  const [target, ...args] = node.childrenForFieldName("destination").map((n) => word(n.text));
  if (scope.call && args.length) {
    scope.call.words = scope.call.words.concat(args);
    trackDirectory(scope, scope.call);
  }
  const kind = /^\d*</.test(node.text) ? "read" : "write";
  return { kind, folder: scope.folder, words: target ? [target] : [] };
}

function operations(nodes: Node[], cwd: string) {
  const ops: Operation[] = [];
  const stack: Scope[] = [{ folder: cwd, end: Infinity }];
  for (const node of nodes) {
    while ((stack.at(-1)?.end ?? Infinity) <= node.startIndex) stack.pop();
    const scope = stack.at(-1);
    if (!scope) throw new Error("Missing shell scope.");
    const folder = scope.folder;
    if (scopes.includes(node.type)) {
      stack.push({ folder, end: node.endIndex });
    } else if (node.type === "file_redirect") {
      ops.push(redirect(node, scope));
    } else {
      scope.call = { kind: "call", words: commandOrError(node), folder };
      ops.push(scope.call);
      trackDirectory(scope, scope.call);
    }
  }
  for (const op of ops) if (op.kind === "call") op.words = unwrap(op.words);
  return ops;
}

export async function commands(text: string, root: string, cwd: string, now = () => performance.now()) {
  initialized ??= initialize(root);
  const parser = await initialized;
  const deadline = now() + 1_000;
  const tree = parser.parse(text, null, { progressCallback: () => now() > deadline });
  if (!tree) {
    parser.reset();
    return;
  }
  try {
    const program = tree.rootNode;
    const nodes = program.descendantsOfType([...scopes, "command", "file_redirect", "ERROR"]);
    if (nodes.reduce((size, n) => size + n.endIndex - n.startIndex, 0) > 4_000_000) return;
    return {
      ops: operations(nodes, cwd),
      unclear: program.hasError,
      argv: program.hasError ? undefined : single(program, text),
    };
  } finally {
    tree.delete();
  }
}

function plain(node: Node) {
  const term = node.type === "command_name" ? node.firstNamedChild : node;
  if (!term) return false;
  if (term.type === "raw_string") return true;
  if (term.type === "string")
    return term.namedChildren.every((part) => part.type === "string_content") && !/[$\x60]/.test(term.text);
  return ["word", "number"].includes(term.type) && !/[\x60$?*()[\]{}~#!]/.test(term.text);
}

function single(root: Node, text: string) {
  const call = root.firstNamedChild;
  if (!call || root.childCount !== 1 || call.type !== "command" || /[\r\n]/.test(text)) return;
  if (!call.namedChildren.every(plain)) return;
  return command(call);
}
