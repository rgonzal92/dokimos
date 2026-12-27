import type { SgNode } from "@ast-grep/napi";
import type { CodeSymbol } from "../../store/codemap/types.ts";
import { type Attributes, children, hasModifier, nameOf, symbol } from "./_syntax.ts";

export function registrations(root: SgNode) {
  const found: CodeSymbol[] = [];
  for (const call of root.findAll({ rule: { kind: "invocation_expression" } })) {
    const fn = call.field("function");
    const name = fn?.field("name") ?? fn;
    const key = /^AddType\s*<\s*([\w.]+)\s*>$/.exec(name?.text() ?? "")?.[1];
    if (key) found.push(symbol(call, "registration", key.split(".").at(-1) ?? key, { owner: key }));
  }
  return found;
}

function markers(attrs: Attributes) {
  return attrs.flatMap((attr) => {
    const text = attr.name + (attr.arguments === undefined ? "" : `(${attr.arguments})`);
    const match =
      /^ExtendObjectType\s*(?:<\s*|\(\s*(?:OperationTypeNames\.|"|typeof\(\s*))(Query|Mutation|Subscription)\s*(?:>|"?\s*\)+)$/.exec(
        text,
      );
    return match?.[1] ? [match[1].toLowerCase()] : [];
  });
}

export function resolver(method: SgNode, attrs: Attributes, owner: string) {
  const action = nameOf(method).replace(/Async$/, "");
  const alias = attrs.find((a) => a.name === "GraphQLName")?.literal ?? action.replace(/^Get/, "");
  const category = attrs.some((a) => a.name === "Subscribe") ? "subscription" : "";
  return symbol(method, "csharp-method", action, { owner, aliases: [alias], category });
}

function typeName(node: SgNode) {
  const params = children(node, "type_parameter_list")[0];
  return nameOf(node) + (params ? `#${children(params, "type_parameter").length}` : "");
}

export function typeHeader(cls: SgNode, prefix: string, attrs: Attributes) {
  const parents = cls
    .ancestors()
    .filter((n) => /^(?:namespace|class|record|struct)_declaration$/.test(String(n.kind())));
  const key = [prefix, ...parents.reverse().map(typeName), typeName(cls)].filter(Boolean).join(".");
  return symbol(cls, "csharp-type", key, {
    aliases: markers(attrs),
    category: hasModifier(cls, "partial") ? "partial" : "",
  });
}

function short(key: string) {
  return key.split(".").at(-1) ?? key;
}

function roots(files: ReadonlyMap<string, CodeSymbol[]>) {
  const types: CodeSymbol[] = [];
  const registered = new Set<string>();
  for (const items of files.values()) {
    for (const item of items) {
      if (item.kind === "registration" && typeof item.owner === "string") registered.add(item.owner);
      if (item.kind === "csharp-type") types.push(item);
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
    if (!markers.size && !bound) continue;
    const conflict =
      markers.size > 1 || (parts.length > 1 && parts.some((part) => part.category !== "partial"));
    categories.set(key, conflict ? "conflict" : (markers.values().next().value ?? "registered"));
  }
  return categories;
}

function bindMethod(item: CodeSymbol, category: string, service: CodeSymbol | undefined) {
  if (
    category &&
    category !== "conflict" &&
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

function bindFile(symbols: CodeSymbol[], categories: Map<string, string>) {
  let category = "",
    count = 0,
    keepChecks = false;
  let service: CodeSymbol | undefined;
  for (const item of symbols) {
    if (item.kind === "csharp-type") {
      service = undefined;
      category = categories.get(item.name) ?? "";
      if (category !== "conflict") continue;
      item.kind = "conflict";
      item.name = short(item.name);
      item.issues.push("limit: conflicting partial roots");
    } else if (item.kind === "csharp-method") {
      const resolved = bindMethod(item, category, service);
      keepChecks = resolved || !!service;
      if (!resolved) continue;
    } else if (item.kind === "csharp-guard") {
      if (!keepChecks) continue;
      item.kind = "guard";
    } else if (["handler", "validator", "consumer", "worker"].includes(item.kind)) {
      service = item;
    }
    symbols[count++] = item;
  }
  symbols.length = count;
}

export function bindCsharp(files: ReadonlyMap<string, CodeSymbol[]>) {
  const categories = roots(files);
  for (const items of files.values()) bindFile(items, categories);
}
