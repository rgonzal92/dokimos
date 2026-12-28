import { hash } from "node:crypto";
import { fields, type Item, type Tree } from "./_tree.ts";
import { UiError } from "./_types.ts";
export const moved =
  "An earlier entry may have moved the records. Take a fresh Snapshot before using this control, even after a goto.";
export class NotShown extends UiError {
  constructor() {
    super("A step after an entry names a control not yet shown. End the batch before that step.");
  }
}
const controls = new Set([
  ...fields,
  ..."button link tab option menuitem menuitemcheckbox menuitemradio checkbox radio switch slider".split(" "),
]);
export function key(role: string, name: string) {
  const label = name.trim().replace(/\s+/g, " ");
  return label && controls.has(role) ? `${role}:${label}` : "";
}
function text(node: Item | string, join: string): string {
  if (typeof node === "string") return node;
  return node.name || node.text || node.children?.map((c) => text(c, join)).join(join) || "";
}
function labels(item: Item) {
  const role = item.role;
  if (item.name || fields.has(role)) return [key(role, item.name ?? "")];
  return [...new Set([" ", ""].map((join) => key(role, text(item, join))))];
}
function group(node: Item) {
  if (node.role === "article") return true;
  if (!["generic", "group", "region"].includes(node.role)) return false;
  const roles = node.children?.flatMap((child) => (typeof child === "string" ? [] : [child.role])) ?? [];
  return roles.includes("heading") || (roles.includes("button") && roles.some((r) => fields.has(r)));
}
const digest = (...values: unknown[]) => hash("sha256", JSON.stringify(values));
function siblings(children: Tree, inside = false, context = "") {
  const nodes = children.filter((n) => typeof n !== "string");
  const groups = new Set(nodes.filter(group));
  let owner = context;
  return nodes.map((node) => {
    const shared =
      inside || node.role === "row" || node.role === "listitem" || (groups.has(node) && groups.size > 1);
    if (node.role === "heading") owner = digest(owner, node.name);
    const record = node.role === "article" ? digest(owner, node.ref, node.name) : owner;
    return { node, shared, record };
  });
}
export class Records {
  readonly #blocked = new Set([""]);
  readonly #owners = new Map<string, string>();
  readonly byRef = new Map<string, string>();
  readonly refs = new Map<string, string>();
  note(tree: Tree) {
    this.byRef.clear();
    this.refs.clear();
    const all: { names: string[]; shared: boolean }[] = [];
    const nodes = siblings(tree);
    while (nodes.length) {
      const current = nodes.pop();
      if (!current) break;
      const { node, record, shared } = current;
      if (controls.has(node.role)) {
        const names = labels(node);
        const raw = node.ref ?? "";
        this.byRef.set(raw, names[0] ?? "");
        for (const name of names) {
          if (!this.#owners.has(name)) this.#owners.set(name, record);
          if (this.#owners.get(name) !== record || this.refs.has(name)) this.#blocked.add(name);
          this.refs.set(name, raw);
        }
        all.push({ names, shared });
      }
      nodes.push(...siblings(node.children ?? [], shared, record));
    }
    for (const { names, shared } of all)
      if (shared || names.some((n) => this.#blocked.has(n))) for (const n of names) this.#blocked.add(n);
  }
  require(name: string, repeated = false) {
    const detail = repeated && /^(textbox|combobox|spinbutton):/.test(name);
    if (this.#blocked.has(name) || (detail && this.#owners.get(name))) throw new UiError(moved);
    if (!this.refs.has(name)) throw new NotShown();
  }
}
