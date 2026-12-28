import type { CodeSymbol } from "../../store/codemap/types.ts";
import { prefixed } from "./_routes.ts";
import { has, type Member, type Type, type Types, values } from "./_types.ts";

type Files = ReadonlyMap<string, CodeSymbol[]>;
const internal = new Set(
  "using alias base route anonymous relative type request service interface abstract".split(" "),
);
const callers = new Set(["api", "resolver", "handler", "validator", "consumer", "worker"]);

export function inheritAttributes(types: Types, files: Files) {
  for (const type of types.all.values()) {
    const [, ...parents] = types.chain(type);
    const inherited = parents.flatMap((parent) => parent.parts);
    if (!inherited.length) continue;
    const open = inherited.some((part) => has(part, "anonymous"));
    const rules = open ? [] : inherited.flatMap((part) => part.rules);
    const routed = type.parts.some((part) => has(part, "route"))
      ? undefined
      : parents.find((parent) => parent.parts.some((part) => has(part, "route")));
    const templates = routed?.parts.flatMap((part) => values(part, "route")) ?? [];
    for (const { path, symbol } of [...type.members]) {
      if (["api", "resolver", "csharp-method"].includes(symbol.kind) && !has(symbol, "anonymous"))
        symbol.rules.push(...rules.filter((rule) => !symbol.rules.some((r) => r.join() === rule.join())));
      const [action] = values(symbol, "relative");
      if (symbol.kind !== "api" || action === undefined || !templates.length) continue;
      const [first, ...more] = prefixed(symbol, templates, type.name.replace(/Controller$/, ""), action);
      if (first) Object.assign(symbol, first);
      for (const item of more) {
        files.get(path)?.push(item);
        types.owners.set(item, type);
        type.members.push({ path, symbol: item });
      }
    }
  }
}

function publish(type: Type, symbol: CodeSymbol, overloads: Member[]) {
  if (symbol.kind === "csharp-method") {
    for (const { symbol: other } of overloads) {
      symbol.rules.push(...other.rules);
      symbol.refs.push(...other.refs);
    }
    symbol.kind = "service";
    symbol.name = `${type.name}.${symbol.method}`;
    symbol.aliases = [];
    symbol.category = "";
    symbol.owner = type.name;
  }
  return symbol;
}

function target(types: Types, from: Type, call: string) {
  const dot = call.lastIndexOf(".");
  const text = call.slice(0, dot),
    name = call.slice(dot + 1);
  const type =
    text === "this" ? from : text === "base" ? types.chain(from)[1] : types.implementation(text, from);
  if (type === null) return null;
  const [found, ...overloads] = (type && types.method(type, name)) ?? [];
  return found && { ...found, overloads, owner: types.owners.get(found.symbol) ?? from };
}

export function linkServices(types: Types, files: Files) {
  const queue = [...files.values()].flat().filter((item) => callers.has(item.kind));
  const seen = new Set(queue);
  for (const item of queue) {
    const from = types.owners.get(item);
    if (!from) continue;
    for (const call of values(item, "service")) {
      const result = target(types, from, call);
      if (result === null) item.refs.push(["ambiguous_service", call]);
      if (!result) continue;
      const symbol = publish(result.owner, result.symbol, result.overloads);
      if (symbol === item) continue;
      item.refs.push(["call", `${result.path}#${symbol.name}`]);
      if (!seen.has(symbol)) queue.push(symbol);
      seen.add(symbol);
    }
  }
}

function requested(types: Types, { symbol }: Member, name: string) {
  const type = types.owners.get(symbol);
  if (!type) return;
  if (symbol.kind === "input") return type;
  const [text] = values(symbol, "request");
  return text?.split(".").at(-1) === name ? types.resolve(text, type) : undefined;
}

export function linkRequests(types: Types, files: Files) {
  const kinds = new Set(["handler", "consumer", "validator", "input"]);
  const named = new Map<string, Member[]>();
  for (const [path, items] of files)
    for (const symbol of items)
      if (kinds.has(symbol.kind))
        for (const name of new Set([symbol.name, ...symbol.aliases])) {
          const key = `${symbol.kind}:${name}`;
          named.set(key, [...(named.get(key) ?? []), { path, symbol }]);
        }
  for (const item of [...files.values()].flat()) {
    const from = types.owners.get(item);
    if (!from) continue;
    const full = new Map(values(item, "type").map((text) => [text.split(".").at(-1), text]));
    item.refs = item.refs.map(([kind, name]) => {
      const found = kinds.has(kind) ? (named.get(`${kind}:${name}`) ?? []) : [];
      if (found.length < 2) return [kind, name];
      const type = types.resolve(full.get(name) ?? name, from);
      const exact = type ? found.filter((member) => requested(types, member, name) === type) : [];
      return exact.length === 1 && exact[0]
        ? [kind, `${exact[0].path}#${exact[0].symbol.name}`]
        : [kind, name];
    });
  }
}

export function dropInternal(items: CodeSymbol[]) {
  for (const item of items) item.refs = item.refs.filter(([kind]) => !internal.has(kind));
}
