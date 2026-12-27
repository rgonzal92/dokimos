import ts from "typescript";
import { isPrivate, mask, shown, sourceLocator } from "../../core/sanitize.ts";
import type { CodeSymbol } from "../../store/codemap/types.ts";
import { handler } from "./effects.ts";
import {
  ancestors,
  evidence,
  issue,
  type Opening,
  opening,
  properties,
  type Scope,
  string,
  symbol,
  unwrap,
} from "./syntax.ts";

type Props = Map<string, ts.Node>;
const roles = new Map(
  Object.entries({
    button: "button",
    textarea: "textbox",
    select: "combobox",
    nav: "navigation",
    main: "main",
    form: "form",
    aside: "complementary",
    header: "banner",
    footer: "contentinfo",
    section: "region",
    dialog: "dialog",
    article: "article",
  }),
);
const inputs = new Map(
  Object.entries({
    text: "textbox",
    email: "textbox",
    tel: "textbox",
    url: "textbox",
    checkbox: "checkbox",
    radio: "radio",
    range: "slider",
    number: "spinbutton",
    submit: "button",
    reset: "button",
    button: "button",
    search: "searchbox",
  }),
);
function role(tag: string, props: Props) {
  if (props.has("role")) return string(props.get("role"));
  if (tag === "input") return inputs.get(props.has("type") ? string(props.get("type")) : "text") ?? "";
  if (tag === "select" && props.has("multiple")) return "listbox";
  if (tag === "a" && props.has("href")) return "link";
  if (/^h[1-6]$/.test(tag)) return "heading";
  return roles.get(tag) ?? "";
}
function visible(text: string) {
  return isPrivate(text) || mask(text) !== text ? "" : text.trim().replace(/\s+/g, " ");
}

export function ancestor(node: Opening, tag: string) {
  for (const parent of ancestors(node)) {
    if (
      ts.isJsxElement(parent) &&
      parent.openingElement !== node &&
      parent.openingElement.tagName.getText() === tag
    )
      return parent.openingElement;
  }
}
function content(node: Opening, skip?: ts.Node) {
  if (!ts.isJsxOpeningElement(node)) return "";
  let text = "";
  for (const child of node.parent.children) {
    if (child === skip) continue;
    if (ts.isJsxText(child)) text += child.text;
    else {
      const value = unwrap(child);
      if (!ts.isStringLiteralLike(value)) return null;
      text += value.text;
    }
  }
  return text.trim().replace(/\s+/g, " ");
}
function identifyFrame(owner: CodeSymbol, props: Props) {
  for (const key of ["id", "data-testid", "name", "title"]) {
    const text = string(props.get(key));
    if (!/^[\w .:-]{1,180}$/.test(text) || !visible(text)) continue;
    owner.frames.push(
      key === "id" && /^[a-zA-Z_][\w-]*$/.test(text) ? `#${text}` : `iframe[${key}="${text}"]`,
    );
    return;
  }
  owner.frames.push("");
  issue(owner, "dynamic frame");
}
type Control = { owner: CodeSymbol; node: Opening; tag: string; props: Props; role: string };
function accessibleName(item: Control, labels?: Map<string, string | null>) {
  const { props, node, tag, role } = item;
  if (props.has("aria-labelledby") || node.attributes.properties.some(ts.isJsxSpreadAttribute)) return null;
  if (props.has("aria-label")) return string(props.get("aria-label")) || null;
  const label = labels?.get(string(props.get("id")));
  if (label !== undefined) return label;
  const wrapper = ancestor(node, "label");
  if (wrapper && ["input", "select", "textarea"].includes(tag))
    return content(wrapper, ts.isJsxOpeningElement(node) ? node.parent : node);
  if (/^(button|link|heading|switch|checkbox|radio|tab|menuitem)$/.test(role)) return content(node);
  return "";
}
function action(item: Control) {
  const { owner, node, props, tag } = item;
  const event = props.has("onClick") ? "onClick" : "onSubmit";
  let value = props.get(event);
  const type = string(props.get("type"));
  if (
    !value &&
    (tag === "button" || (tag === "input" && type === "submit")) &&
    !["reset", "button"].includes(type)
  ) {
    const form = ancestor(node, "form");
    if (form) value = properties(form).get("onSubmit");
  }
  const target = value && handler(value).getText();
  if (!target || shown(target) !== target || shown(owner.name) !== owner.name) return "";
  return `${owner.name}.${event} → ${target}`;
}
function control(item: Control, labels?: Map<string, string | null>) {
  const { owner, props, role } = item;
  const name = accessibleName(item, labels);
  const dom = string(props.get("id"));
  const selector = /^[a-zA-Z_][\w-]*$/.test(dom) ? `#${dom}` : "";
  const testId = string(props.get("data-testid"));
  const locator = name === null || isPrivate(dom) ? null : sourceLocator(testId, role, name, selector);
  if (locator) owner.controls.push([locator, action(item)]);
  else if (name !== "" || ["data-testid", "role", "id"].some((k) => props.has(k) && !string(props.get(k))))
    issue(owner, "dynamic control or unsafe identity");
}
function navigation(owner: CodeSymbol, node: Opening, props: Props) {
  const key = props.has("to") ? "to" : props.has("href") ? "href" : "";
  if (!key && node.tagName.getText() !== "h1") return;
  const name = visible(props.has("aria-label") ? string(props.get("aria-label")) : (content(node) ?? ""));
  if (!name || name.length > 80) return;
  const address = string(props.get(key));
  if (key) owner.links.push([name, address.startsWith("/") && visible(address) ? address : "?"]);
  else owner.headings.push(name);
}
export function controls() {
  const pending: Control[] = [];
  const labels = new Map<CodeSymbol, Map<string, string | null>>();
  const texts = new Set<string>();
  function label(node: ts.Node, text: string, { owner, results }: Scope) {
    const name = visible(text);
    if (!/\p{L}/u.test(name)) return;
    if (texts.size >= 60) return issue(owner, "limit: UI text truncated at 60");
    if (name.length > 80) issue(owner, "limit: UI text shortened at 80");
    const clipped = name.slice(0, 80);
    if (!texts.has(clipped)) results.push(symbol("ui_text", clipped, node));
    texts.add(clipped);
    owner.refs.push(["ui_text", clipped]);
  }
  function collect(node: ts.Node, scope: Scope) {
    const { owner } = scope;
    if (ts.isJsxText(node)) return label(node, node.text, scope);
    if (ts.isJsxExpression(node) && ts.isJsxElement(node.parent))
      return label(node, string(node.expression), scope);
    if (!opening(node)) return;
    const tag = node.tagName.getText();
    const props = properties(node);
    navigation(owner, node, props);
    controlState(scope, node, props);
    for (const k of ["title", "alt", "placeholder", "aria-label", "label"])
      label(node, string(props.get(k)), scope);
    if (owner.kind !== "component" || !/^[a-z]/.test(tag)) return;
    if (tag === "iframe") return identifyFrame(owner, props);
    const id = string(props.get("htmlFor"));
    if (tag === "label" && id) {
      const names = labels.get(owner) ?? new Map();
      names.set(id, names.has(id) ? null : content(node));
      labels.set(owner, names);
      return;
    }
    const item = { node, owner, props, tag, role: role(tag, props) };
    if (item.role || tag === "input" || ["id", "data-testid", "role", "onClick"].some((k) => props.has(k)))
      pending.push(item);
  }
  return {
    collect,
    finish() {
      for (const item of pending) control(item, labels.get(item.owner));
    },
  };
}
function controlState(scope: Scope, node: Opening, props: Props) {
  for (const key of ["disabled", "readOnly", "hidden"]) {
    const value = props.get(key);
    if (!value) continue;
    const text =
      string(props.get("id")) ||
      string(props.get("name")) ||
      string(props.get("aria-label")) ||
      content(node) ||
      "";
    const label = visible(text).slice(0, 40);
    const name = node.tagName.getText() + (label ? ` (${label})` : "");
    const state =
      ts.isIdentifier(value) && value.parent && ts.isJsxAttribute(value.parent) ? "true" : value.getText();
    evidence(scope, node, "guard", `${name} ${key} if ${state}`, key);
  }
}
