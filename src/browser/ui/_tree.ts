import { capLines, evidenceText, mask } from "../../core/sanitize.ts";
import { UiError } from "./_types.ts";
export type Tree = (Item | string)[];
export type Item = {
  role: string;
  name?: string;
  ref?: string;
  text?: string;
  children?: Tree;
  checked?: boolean | "mixed";
  selected?: boolean;
  disabled?: boolean;
  expanded?: boolean;
  pressed?: boolean;
  required?: boolean;
  invalid?: boolean;
};
export const fields = new Set(["spinbutton", "textbox", "searchbox", "combobox"]);
const flags = ["checked", "selected", "disabled", "expanded", "pressed", "required", "invalid"] as const;
export type Token = { raw: string; frame: string; role: string; name: string };
export type Row = { record?: boolean; hint?: boolean; text: string; role?: string; token?: Token };
function clean(text: string) {
  return capLines(evidenceText(text.replace(/\s+/gu, " ").trim()), { maxChars: 160 });
}
function state(node: Item) {
  return flags
    .filter((key) => key in node)
    .map(
      (key) =>
        ` [${key}=${String(node[key]).replace(/^(true|false)$/, (v) => v[0]?.toUpperCase() + v.slice(1))}]`,
    )
    .join("");
}
function tokenFor(node: Item): Token | undefined {
  if (!node.ref) return;
  const child = node.children?.[0];
  const frame =
    node.role === "iframe" && child && typeof child !== "string" ? child.ref?.match(/^f\d+/)?.[0] : "";
  const name = node.name ?? "";
  return { raw: node.ref, frame: frame ?? "", role: node.role, name: mask(name) === name ? name : "" };
}
function matches(label: string, query: string) {
  return label
    .toLowerCase()
    .split("[masked]")
    .some((part) => part.includes(query));
}
export function render(tree: Tree, query: string) {
  const rows: Row[] = [];
  let remaining = 20000;
  function walk(node: Item | string, depth: number, record = false) {
    if (depth > 128 || --remaining < 0)
      throw new UiError("Accessible tree too large to verify references. Narrow the page.");
    const indent = "  ".repeat(Math.min(depth, 6));
    if (typeof node === "string") {
      const text = clean(node);
      if (matches(text, query)) rows.push({ text: indent + text });
      return;
    }
    const field = fields.has(node.role);
    const label = clean(node.name || (!field && node.text) || "");
    const token = tokenFor(node);
    const prefix = token ? [token.raw, token.frame].filter(Boolean).join(" ") : "";
    const text = `${indent + prefix} ${node.role} ${label}${state(node)}`.trimEnd();
    const at = rows.length;
    rows.push({ text, token, role: node.role, record });
    for (const child of node.children ?? []) {
      if (!field || (node.role === "combobox" && typeof child !== "string" && child.role === "option"))
        walk(child, depth + 1, record || node.role === "row" || node.role === "listitem");
    }
    if (rows.length === at + 1 && !matches(label, query) && !node.role.includes(query)) rows.pop();
  }
  for (const node of tree) walk(node, 0);
  if (query && !rows.length)
    rows.push({
      text: "No match in this accessible view. This never proves absence. Scan unfiltered to the end.",
    });
  return rows;
}

import { hash } from "node:crypto";
export function identities(tree: Tree) {
  const labels = new Map<string, [string, Item | undefined]>(),
    contents = new Map<Item, string>();
  let left = 20000;
  function visit(node: string | Item, depth: number, owner?: Item): string {
    if (--left < 0 || depth > 128)
      throw new UiError("Accessible tree too large to verify references. Narrow the page.");
    if (typeof node === "string") return hash("sha256", node);
    const record = node.role === "row" || node.role === "listitem";
    const row = record ? node : owner;
    const label = JSON.stringify([node.role, node.name, node.text]);
    if (node.ref) labels.set(node.ref, [label, row]);
    const children = node.children?.map((child) => visit(child, depth + 1, row));
    const digest = hash("sha256", JSON.stringify([label, node.role === "option" && node.selected, children]));
    if (record) contents.set(node, digest);
    return digest;
  }
  for (const node of tree) visit(node, 0);
  const ids = new Map<string, string>();
  for (const [ref, [label, row]] of labels)
    ids.set(ref, hash("sha256", JSON.stringify([label, row && contents.get(row)])));
  return ids;
}

function* descendants(nodes: Tree): Generator<Item> {
  for (const node of nodes) {
    if (typeof node === "string") continue;
    yield node;
    yield* descendants(node.children ?? []);
  }
}
export function controlFor(tree: Tree, raw: string) {
  return [...descendants(tree)].find((item) => item.ref === raw);
}
export function entered(tree: Tree, raw: string, value: string) {
  const control = controlFor(tree, raw);
  if (!control) return;
  const options = [...descendants(control.children ?? [])].filter((item) => item.role === "option");
  for (const option of options) delete option.selected;
  const label = value.trim().replace(/\s+/g, " ");
  const selected = options.find((item) => item.name === label);
  if (selected) selected.selected = true;
  else if (label) control.text = label;
  else delete control.text;
  return identities(tree);
}

export function key(role: string, name: string) {
  const label = name.trim().replace(/\s+/g, " ");
  return label && `${role}:${label}`;
}
export function references(tree: Tree) {
  const refs = new Map<string, string>(),
    byRef = new Map<string, string>();
  const grouped = new Set<Item | string>();
  const headings: string[] = [];
  const queue = tree.slice();
  for (const item of queue) {
    if (typeof item === "string") continue;
    if (item.role === "heading") headings.push(item.name ?? "");
    if (item.children) {
      queue.push(...item.children);
      if (grouped.has(item) || item.role === "row" || item.role === "listitem")
        for (const child of item.children) grouped.add(child);
    }
    if (!item.ref || !item.name) continue;
    const name = key(item.role, item.name);
    byRef.set(item.ref, name);
    refs.set(name, refs.has(name) ? "" : item.ref);
  }
  const records = new Set(
    [...grouped].flatMap((item) => (typeof item !== "string" && item.ref ? [item.ref] : [])),
  );
  return { refs, byRef, records, headings: JSON.stringify(headings) };
}

function control(row: Row) {
  return (
    !row.record &&
    !!row.token &&
    /^(button|link|textbox|searchbox|checkbox|radio|switch|spinbutton|combobox|alert|status)$/.test(
      row.token.role,
    )
  );
}
export function changes(previous: Row[], current: Row[]) {
  if ([...previous, ...current].some((row) => /…|\[masked\]/.test(row.text))) return;
  const before = new Map(previous.map((row) => [row.token?.raw, row.text]));
  const now = new Set(current.map((row) => row.token?.raw));
  const changed = current.filter((row) => row.token && before.get(row.token.raw) !== row.text);
  const removed = previous.filter((row) => row.token && !now.has(row.token.raw));
  if (!changed.every(control) || !removed.every(control)) return;
  function context(
    rows: Row[],
    other: ReadonlySet<string | undefined> | ReadonlyMap<string | undefined, string>,
  ) {
    return rows
      .filter((row) => !row.hint && (!control(row) || other.has(row.token?.raw)))
      .map((row) => (control(row) ? row.token?.raw : row.text))
      .join("\n");
  }
  if (context(previous, now) !== context(current, before)) return;
  const gone = removed.map((row) => ({
    text: `Removed: ${row.text.trimStart().slice((row.token?.raw.length ?? 0) + 1)}`,
  }));
  return [...gone, ...changed];
}
