import type { SgNode } from "@ast-grep/napi";
import * as v from "valibot";
import { effect } from "../../core/models.ts";
import type { CodeSymbol } from "../../store/codemap/types.ts";
import { type Attributes, nameOf, symbol } from "./_syntax.ts";

function templates(attrs: Attributes) {
  const routes = attrs.flatMap((a) => (a.name === "Route" && a.literal !== undefined ? [a.literal] : []));
  return [...new Set(routes.length ? routes : [""])];
}

function* combinations(attrs: Attributes, prefixes: string[]) {
  const alternatives = templates(attrs);
  const seen = new Set<string>();
  for (const attr of attrs) {
    const verb = /^Http(Get|Post|Put|Patch|Delete|Head|Options)$/.exec(attr.name)?.[1]?.toUpperCase();
    if (!verb) continue;
    const key = `${verb} ${attr.literal ?? ""}`;
    if (seen.has(key)) continue;
    seen.add(key);
    for (const suffix of attr.literal ? [attr.literal] : alternatives) {
      for (const prefix of prefixes) yield { verb, prefix, suffix };
    }
  }
}

function expander(controller: string, action: string) {
  return (path: string) => path.replaceAll("[controller]", controller).replaceAll("[action]", action);
}
function trimmed(path: string) {
  return path.replace(/^\/+|\/+$/g, "");
}

export function prefixed(item: CodeSymbol, parents: string[], controller: string, action: string) {
  const [path = "", ...verb] = item.name.split(" ");
  const expand = expander(controller, action);
  return [...new Set(parents.map((parent) => trimmed(expand(parent))))].map((prefix) => ({
    ...structuredClone(item),
    name: [`/${[prefix, trimmed(path)].filter(Boolean).join("/")}`, ...verb].join(" "),
    aliases: item.aliases.filter((alias) => alias !== path),
    owner: prefix ? `/${prefix}` : "",
  }));
}

export function endpoints(method: SgNode, controller: string, parents: Attributes, attrs: Attributes) {
  const name = nameOf(method);
  const action = attrs.find((a) => a.name === "ActionName")?.literal || name.replace(/Async$/, "");
  const expand = expander(controller, action);
  const prefixes = templates(parents)
    .map((t) => trimmed(expand(t)))
    .sort();
  const routes = new Map<string, CodeSymbol>();
  let count = 0;
  for (const { verb, prefix, suffix } of combinations(attrs, prefixes)) {
    if (count++ === 128) {
      routes.values().next().value?.issues.push("limit: route combinations exceed 128");
      break;
    }
    const tail = expand(suffix);
    const absolute = /^~?\//.test(tail);
    const path = `/${[absolute ? "" : prefix, tail.replace(/^~?\/+|\/+$/g, "")].filter(Boolean).join("/")}`;
    const key = `${verb} ${path}`;
    const owner = prefix ? `/${prefix}` : "";
    const item = routes.get(key);
    if (item) {
      if (item.owner !== owner) item.owner = [...new Set([item.owner, owner].flat())];
    } else {
      const refs: CodeSymbol["refs"] = absolute ? [] : [["relative", action]];
      const endpoint = symbol(method, "api", path, { aliases: [name], category: verb, owner, refs });
      endpoint.effects.push(
        v.parse(effect, { line: endpoint.line, action: "handles", subject: name, value: verb }),
      );
      routes.set(key, endpoint);
    }
  }
  return [...routes.values()];
}

export function separateVerbs(symbols: CodeSymbol[]) {
  const apis = symbols.filter((s) => s.kind === "api");
  const groups = Map.groupBy(apis, (api) => api.name);
  for (const group of groups.values()) {
    if (group.length < 2) continue;
    for (const item of group) {
      item.aliases.push(item.name);
      item.name += ` ${item.category}`;
    }
  }
}
