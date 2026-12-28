import * as v from "valibot";
import { fieldContract, restContract } from "../core/endpoints.ts";
import { codeSymbol } from "../core/models.ts";
import type { Point, Warning } from "../store/codemap/types.ts";

type Side = "declared" | "handlers" | "requests";
type Group = Record<Side, Set<Point>> & { name: string };
type Links = { edges: [Point, Point, string][]; warnings: (Omit<Warning, "node"> & { at: Point })[] };

function warn(links: Links, at: Point, reason: string, target: string, kind: string) {
  const { repo, path, symbol } = at;
  links.warnings.push({ at, repo, path, line: symbol.line, reason, target, kind });
}

class Catalog {
  readonly groups = new Map<string, Group>();
  readonly #rest = new Map<string, string[]>();
  readonly #matched = new Map<string, string>();

  add(side: Side, name: string, point: Point) {
    const key = name.toLowerCase();
    let group = this.groups.get(key);
    if (!group) {
      group = { name, declared: new Set(), handlers: new Set(), requests: new Set() };
      this.groups.set(key, group);
      const shape = shapeOf(key);
      this.#rest.set(shape, [...(this.#rest.get(shape) ?? []), key]);
    }
    group[side].add(point);
  }

  match(name: string) {
    const key = name.toLowerCase();
    if (this.groups.has(key) || !key.startsWith("rest:")) return name;
    let found = this.#matched.get(key);
    if (found === undefined) {
      const parts = key.split("/");
      const hits = (this.#rest.get(shapeOf(key)) ?? [])
        .filter((item) => item.split("/").every((part, i) => fits(part, parts[i] ?? "")))
        .sort((a, b) => (rank(a) < rank(b) ? -1 : 1));
      found = hits[0] && this.groups.get(hits[0])?.name;
      this.#matched.set(key, found ?? name);
    }
    return found ?? name;
  }
}
function shapeOf(key: string) {
  return `${key.split(" ")[0]} ${key.split("/").length}`;
}
function fits(pattern: string, part: string) {
  if (pattern === part) return true;
  if (!pattern.includes("{param}") || !part || part.includes("{")) return false;
  const [before = "", after = ""] = pattern.split("{param}");
  return part.length > before.length + after.length && part.startsWith(before) && part.endsWith(after);
}
function rank(key: string) {
  return key
    .split("/")
    .map((part) => (part.includes("{param}") ? "1" : "0"))
    .join("");
}

function handled({ symbol: { kind, name, category, aliases } }: Point) {
  if (kind === "api") return restContract(category, name.split(" ")[0] ?? "");
  const field = kind === "resolver" ? fieldContract(category, aliases[0] ?? "") : "";
  return field ? [field] : [];
}
function collect(nodes: Point[], links: Links) {
  const catalog = new Catalog();
  for (const point of nodes) {
    if (point.symbol.kind === "contract") catalog.add("declared", point.symbol.name, point);
    for (const name of handled(point)) catalog.add("handlers", name, point);
  }
  const requests: [string, Point][] = [];
  for (const point of nodes)
    for (const [kind, ref] of point.symbol.refs) {
      if (kind !== "api" && kind !== "resolver") continue;
      const [verb = "", path = ""] = ref.split(" ");
      const name = kind === "api" ? restContract(verb, path)[0] : fieldContract(point.symbol.category, ref);
      if (name) requests.push([catalog.match(name), point]);
      else warn(links, point, "unresolved reference", ref, kind);
    }
  for (const [name, point] of requests) catalog.add("requests", name, point);
  return catalog.groups.values();
}

function scoped(group: Group): Group[] {
  const repos = new Set([...group.handlers].map((p) => p.repo));
  if (repos.size < 2) return [group];
  const within = (repo: string) => (points: Set<Point>) =>
    new Set([...points].filter((p) => p.repo === repo));
  const own = [...repos].map((repo) => {
    const pick = within(repo);
    const { name, declared, handlers, requests } = group;
    return { name, declared: pick(declared), handlers: pick(handlers), requests: pick(requests) };
  });
  const requests = new Set([...group.requests].filter((p) => !repos.has(p.repo)));
  const declared = new Set([...group.declared].filter((p) => !repos.has(p.repo)));
  return requests.size || declared.size ? [...own, { ...group, requests, declared }] : own;
}

function meaning({ symbol }: Point) {
  return JSON.stringify(symbol.rules.map((rule) => rule.join(" ")).sort());
}
function located({ handlers, requests }: Group) {
  const shared = new Set([...handlers].map((point) => point.repo)).size > 1;
  return (shared ? undefined : [...handlers][0]) ?? [...requests][0];
}
function declare(group: Group, links: Links, removed: Set<Point>) {
  const { name, handlers } = group;
  const home = [...handlers][0]?.repo;
  const declared = [...group.declared].sort((a, b) => Number(b.repo === home) - Number(a.repo === home));
  const [first, ...copies] = declared;
  const source = first ?? located(group);
  if (!source) return;
  for (const copy of copies) removed.add(copy);
  if (!first) {
    const { line } = source.symbol;
    return { ...source, symbol: v.parse(codeSymbol, { kind: "contract", name, line }) };
  }
  const conflicts = copies.filter((copy) => meaning(copy) !== meaning(first));
  for (const copy of conflicts)
    warn(links, first, "conflicting API schemas", `${copy.repo}:${copy.path}`, "contract");
  if (conflicts.length) first.symbol.rules = [];
  return first;
}

export function bindContracts(nodes: Point[]) {
  const links: Links = { edges: [], warnings: [] };
  const removed = new Set<Point>();
  const added: Point[] = [];
  for (const found of collect(nodes, links))
    for (const group of scoped(found)) {
      const contract = declare(group, links, removed);
      if (!contract) continue;
      if (!group.declared.has(contract)) added.push(contract);
      for (const request of group.requests) links.edges.push([request, contract, "request"]);
      const [handler, ...others] = group.handlers;
      if (handler && !others.length && !handler.symbol.ambiguous)
        links.edges.push([contract, handler, "handles"]);
      else if (handler)
        for (const { path, symbol } of [...group.handlers].slice(0, 10))
          warn(links, contract, "ambiguous API handler", `${path}#${symbol.name}`, "handler");
      else if (group.requests.size)
        warn(links, contract, "API Contract has no mapped handler", contract.symbol.name, "handler");
    }
  return { ...links, nodes: [...nodes.filter((point) => !removed.has(point)), ...added] };
}
