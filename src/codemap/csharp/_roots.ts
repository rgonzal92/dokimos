import type { SgNode } from "@ast-grep/napi";
import type { CodeSymbol } from "../../store/codemap/types.ts";
import { dropInternal, inheritAttributes, linkRequests, linkServices } from "./_bind.ts";
import { access } from "./_guards.ts";
import { type Attributes, children, hasModifier, nameOf, symbol } from "./_syntax.ts";
import { has, Types } from "./_types.ts";

export function registrations(root: SgNode) {
  const found: CodeSymbol[] = [];
  for (const call of root.findAll({ rule: { kind: "invocation_expression" } })) {
    const fn = call.field("function");
    const name = fn?.field("name") ?? fn;
    const [, root, key] =
      /^Add(?:(Query|Mutation|Subscription)?Type|TypeExtension)\s*<\s*([\w.]+)\s*>$/.exec(
        name?.text() ?? "",
      ) ?? [];
    const category = root?.toLowerCase() ?? "";
    if (key) found.push(symbol(call, "registration", key.split(".").at(-1) ?? key, { owner: key, category }));
  }
  return found;
}

function markers(attrs: Attributes) {
  return attrs.flatMap((attr) => {
    const root = /^(Query|Mutation|Subscription)Type$/.exec(attr.name);
    if (root?.[1]) return [root[1].toLowerCase()];
    const text = attr.name + (attr.arguments === undefined ? "" : `(${attr.arguments})`);
    const match =
      /^ExtendObjectType\s*(?:<\s*|\(\s*(?:Name\s*=\s*)?(?:OperationTypeNames\.|"|typeof\(\s*))(Query|Mutation|Subscription)\s*(?:>|"?\s*\)+)$/.exec(
        text,
      );
    return match?.[1] ? [match[1].toLowerCase()] : [];
  });
}

export function resolver(method: SgNode, attrs: Attributes, owner: string) {
  const action = nameOf(method).replace(/Async$/, "");
  const root = attrs.find((a) => /^(?:Query|Mutation|Subscription)$/.test(a.name))?.name.toLowerCase();
  const alias = attrs.find((a) => a.name === "GraphQLName")?.literal ?? action.replace(/^Get/, "");
  const category = root ?? (attrs.some((a) => a.name === "Subscribe") ? "subscription" : "");
  const kind = root ? "resolver" : "csharp-method";
  return symbol(method, kind, action, { owner, aliases: [alias], category, method: nameOf(method) });
}

function typeName(node: SgNode) {
  const params = children(node, "type_parameter_list")[0];
  return nameOf(node) + (params ? `#${children(params, "type_parameter").length}` : "");
}

export function usings(root: SgNode): CodeSymbol["refs"] {
  return root.findAll({ rule: { kind: "using_directive" } }).map((node) => {
    const text = node.text().replace(/^(?:global\s+)?using\s+(?:static\s+)?|\s*;$/g, "");
    return text.includes("=") ? ["alias", text.replace(/\s+/g, "")] : ["using", text];
  });
}
function traits(cls: SgNode, attrs: Attributes) {
  const refs: CodeSymbol["refs"] = [];
  if (cls.kind() === "interface_declaration") refs.push(["interface", ""]);
  if (hasModifier(cls, "abstract")) refs.push(["abstract", ""]);
  if (attrs.some((a) => a.name === "AllowAnonymous")) refs.push(["anonymous", ""]);
  for (const list of children(cls, "base_list"))
    for (const base of list.namedChildren()) refs.push(["base", base.text().replace(/\s*\(.*$/s, "")]);
  for (const { name, literal } of attrs)
    if (name === "Route" && literal !== undefined) refs.push(["route", literal]);
  return refs;
}

export function typeHeader(cls: SgNode, prefix: string, attrs: Attributes, context: CodeSymbol["refs"]) {
  const parents = cls
    .ancestors()
    .filter((n) => /^(?:namespace|class|record|struct)_declaration$/.test(String(n.kind())));
  const key = [prefix, ...parents.reverse().map(typeName), typeName(cls)].filter(Boolean).join(".");
  return symbol(cls, "csharp-type", key, {
    aliases: markers(attrs),
    category: hasModifier(cls, "partial") ? "partial" : "",
    refs: [...context, ...traits(cls, attrs)],
    rules: access(attrs),
  });
}

function short(key: string) {
  return key.split(".").at(-1) ?? key;
}

function roots(files: ReadonlyMap<string, CodeSymbol[]>) {
  const types: CodeSymbol[] = [];
  const registered = new Map<string, string>();
  for (const items of files.values()) {
    for (const item of items) {
      if (item.kind === "registration" && typeof item.owner === "string")
        registered.set(item.owner, item.category || "registered");
      if (item.kind === "csharp-type" && !has(item, "interface")) types.push(item);
    }
  }
  const grouped = Map.groupBy(types, (t) => t.name);
  const owners = Map.groupBy(grouped.keys(), short);
  const categories = new Map<string, string>();
  for (const [key, parts] of grouped) {
    const name = short(key);
    const bound =
      (key.includes(".") && registered.has(key)) || (owners.get(name)?.length === 1 && registered.has(name));
    const markers = new Set(parts.flatMap((part) => part.aliases));
    const root = registered.get(key) ?? registered.get(name) ?? "registered";
    if (!markers.size && !bound) continue;
    const conflict =
      markers.size > 1 || (parts.length > 1 && parts.some((part) => part.category !== "partial"));
    categories.set(key, conflict ? "conflict" : (markers.values().next().value ?? root));
  }
  return categories;
}

function bindMethod(item: CodeSymbol, category: string, service: CodeSymbol | undefined) {
  if (
    category &&
    category !== "conflict" &&
    item.category !== "private" &&
    (!item.category || category === "registered" || item.category === category)
  ) {
    item.kind = "resolver";
    item.category ||= category;
    return true;
  }
  service?.rules.push(...item.rules);
  service?.refs.push(...item.refs);
  return false;
}

function bindMethods(symbols: CodeSymbol[], categories: Map<string, string>) {
  let category = "";
  let service: CodeSymbol | undefined;
  for (const item of symbols) {
    if (item.kind === "csharp-type") {
      service = undefined;
      category = categories.get(item.name) ?? "";
      if (category !== "conflict") continue;
      Object.assign(item, { kind: "conflict", name: short(item.name), refs: [], rules: [] });
      item.issues.push("limit: conflicting partial roots");
    } else if (item.kind === "csharp-method") bindMethod(item, category, service);
    else if (services.has(item.kind)) service = item;
  }
}
const services = new Set(["handler", "validator", "consumer", "worker"]);

function keepLinked(symbols: CodeSymbol[]) {
  let count = 0,
    keepChecks = false,
    service = false;
  for (const item of symbols) {
    if (item.kind === "injection") continue;
    if (item.kind === "csharp-type" || item.kind === "csharp-method") {
      service &&= item.kind === "csharp-method";
      keepChecks = service;
      continue;
    }
    if (item.kind === "csharp-guard") {
      if (!keepChecks) continue;
      item.kind = "guard";
    } else if (item.method) keepChecks = true;
    else if (services.has(item.kind)) service = true;
    symbols[count++] = item;
  }
  symbols.length = count;
  dropInternal(symbols);
}

export function bindCsharp(files: ReadonlyMap<string, CodeSymbol[]>) {
  const types = new Types(files);
  const categories = roots(files);
  inheritAttributes(types, files);
  for (const items of files.values()) bindMethods(items, categories);
  linkServices(types, files);
  linkRequests(types, files);
  for (const items of files.values()) keepLinked(items);
}
