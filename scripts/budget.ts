import { existsSync, readFileSync, realpathSync } from "node:fs";
import { join, relative, resolve } from "node:path";

export type HookEvent = {
  session_id?: string;
  turn_id?: string;
  cwd?: string;
  hook_event_name?: string;
  tool_name?: string;
  tool_input?: {
    file_path?: string;
    command?: string;
    cmd?: string;
    workdir?: string;
    old_string?: string;
    new_string?: string;
    content?: string;
    replace_all?: boolean;
  };
  prompt?: string;
  stop_hook_active?: boolean;
};
type Edit = { name: string; added?: string };
const header = /^\*\*\* (Add|Delete|Update) File: (.+)$/gm;
const budgets = /^\s*(?:export\s+)?(?:const|let|var)\s+([A-Z][A-Z_]*_(?:LIMIT|BUDGET))\s*=\s*([\d_]+)\b/gm;

export function* edits(root: string, event: HookEvent): Generator<Edit> {
  const input = event.tool_input;
  if (!input) return;
  const name = (path: string) => {
    const file = resolve(event.cwd ?? root, path.trim());
    return relative(root, existsSync(file) ? realpathSync(file) : file);
  };
  if (event.tool_name !== "apply_patch") {
    if (input.file_path) yield { name: name(input.file_path) };
    return;
  }
  const parts = (input.command ?? "").split(header);
  for (let i = 1; i < parts.length; i += 3) {
    const from = parts[i + 1],
      body = parts[i + 2];
    if (!from || !body) continue;
    const lines = body.split(/\r?\n/);
    const changed = (prefix: string) =>
      lines
        .filter((part) => part.startsWith(prefix))
        .map((part) => part.slice(1))
        .join("\n");
    const to = /^\*\*\* Move to: (.+)$/m.exec(body)?.[1];
    const edit = { added: changed("+") };
    yield { name: name(from), ...edit };
    if (to) yield { name: name(to), ...edit };
  }
}
function propose(event: HookEvent, old: string) {
  const input = event.tool_input;
  if (event.tool_name === "Write") return input?.content ?? "";
  if (!input?.old_string) return old;
  const after = input.new_string ?? "";
  return input.replace_all
    ? old.replaceAll(input.old_string, () => after)
    : old.replace(input.old_string, () => after);
}
function amounts(text: string) {
  const pairs = new Map<string, number>();
  for (const [, key, value] of text.matchAll(budgets))
    if (key && value) pairs.set(key, Number(value.replaceAll("_", "")));
  return pairs;
}
function guard(root: string, event: HookEvent) {
  for (const edit of edits(root, event)) {
    const { name } = edit;
    if (!/^(?:tests|scripts)\//.test(name)) continue;
    if (name === "tests/size_baseline.json")
      return "tests/size_baseline.json freezes the size budget. Shrink the code.";
    if (edit.added !== undefined && !amounts(edit.added).size) continue;
    const file = join(root, name);
    const old = existsSync(file) ? readFileSync(file, "utf8") : "";
    const added = edit.added ?? propose(event, old);
    const before = amounts(old);
    for (const [key, value] of amounts(added)) {
      const was = before.get(key);
      if (was !== undefined && value > was) return `Raising ${key} from ${was} to ${value}.`;
    }
  }
}
export function budget(root: string, event: HookEvent) {
  const reason = guard(root, event);
  if (!reason) return;
  if (event.tool_name === "apply_patch") throw Error(`${reason} Ask the user before changing this budget.`);
  console.log(
    JSON.stringify({
      hookSpecificOutput: {
        hookEventName: "PreToolUse",
        permissionDecision: "ask",
        permissionDecisionReason: reason,
      },
    }),
  );
}
