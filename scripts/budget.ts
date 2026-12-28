import { execFileSync } from "node:child_process";
import { existsSync, readFileSync, realpathSync, unlinkSync, writeFileSync } from "node:fs";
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
type Edit = { name: string; added?: string; removed?: string; move?: boolean };
const release = "scripts/check-release.ts";
const header = /^\*\*\* (Add|Delete|Update) File: (.+)$/gm;
const line = /^\s*(?:export\s+)?(?:const|let|var)\s+LINE_LIMIT\b/m;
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
    const edit = { added: changed("+"), removed: changed("-"), move: !!to || parts[i] === "Delete" };
    yield { name: name(from), ...edit };
    if (to) yield { name: name(to), ...edit };
  }
}
function lineCap(text: string) {
  const caps = text.split("\n").filter((row) => line.test(row));
  const value =
    caps.length === 1
      ? /^(?:export )?const LINE_LIMIT\s*=\s*([1-9](?:_?\d)*)\s*;\s*(?:\/\/.*)?$/.exec(caps[0] ?? "")?.[1]
      : undefined;
  const amount = Number(value?.replaceAll("_", ""));
  if (!value || !Number.isSafeInteger(amount))
    throw Error("Keep one numeric LINE_LIMIT in scripts/check-release.ts.");
  return amount;
}
function approval(root: string, event: HookEvent, old: number, value: number) {
  const ids = [event.session_id, event.turn_id];
  if (!ids.every((key) => typeof key === "string" && /^[\w-]{1,64}$/.test(key)))
    throw Error("Missing Codex session or turn.");
  const folder = execFileSync("git", ["rev-parse", "--absolute-git-dir"], {
    cwd: root,
    encoding: "utf8",
    timeout: 5000,
  }).trim();
  return join(folder, ["dokimos-cap", ...ids, old, value].join("."));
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
  let cap: [number, number] | undefined;
  for (const edit of edits(root, event)) {
    const { name, removed } = edit;
    if (!/^(?:tests|scripts)\//.test(name)) continue;
    if (name === "tests/size_baseline.json")
      return "tests/size_baseline.json freezes the size budget. Shrink the code.";
    if (name === release && edit.move) throw Error(`Keep the production cap in ${release}`);
    if (edit.added !== undefined && name !== release && !amounts(edit.added).size) continue;
    const file = join(root, name);
    const old = existsSync(file) ? readFileSync(file, "utf8") : "";
    const added = edit.added ?? propose(event, old);
    if (name === release && (removed === undefined || line.test(removed) || line.test(added))) {
      if (cap) throw Error("Change the production cap once per patch.");
      const current = lineCap(old),
        value = lineCap(added);
      if (current !== value) cap = [current, value];
    }
    const before = amounts(old);
    for (const [key, value] of amounts(added)) {
      const was = before.get(key);
      if (key === "LINE_LIMIT" && name === release) continue;
      if (was !== undefined && value > was) return `Raising ${key} from ${was} to ${value}.`;
    }
  }
  if (!cap) return;
  const [old, value] = cap;
  const target = value.toLocaleString("en-US");
  const reason = `Change the production line cap from ${old.toLocaleString("en-US")} to ${target}?`;
  if (event.tool_name !== "apply_patch") return reason;
  try {
    unlinkSync(approval(root, event, old, value));
  } catch {
    throw Error(`${reason} Ask the user to reply "Approve line cap ${target}".`);
  }
}
export function budget(root: string, event: HookEvent) {
  if (event.hook_event_name === "UserPromptSubmit") {
    const proposed = /^Approve line cap ([1-9]\d*|[1-9]\d{0,2}(?:,\d{3})+)\.?$/i.exec(
      event.prompt?.trim() ?? "",
    )?.[1];
    if (proposed) {
      const current = lineCap(readFileSync(join(root, release), "utf8"));
      writeFileSync(approval(root, event, current, Number(proposed.replaceAll(",", ""))), "", {
        flag: "wx",
        mode: 0o600,
      });
    }
    return;
  }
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
