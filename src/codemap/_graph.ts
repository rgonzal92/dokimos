import { declaredPageRoute, matches } from "../core/endpoints.ts";
import type { Graph, Point, Scan, Warning } from "../store/codemap/types.ts";
import { seedPages } from "./_pages.ts";

type Index = Map<string, Set<number>>;
function add(index: Index, key: string, id: number) {
  let set = index.get(key);
  if (!set) {
    set = new Set();
    index.set(key, set);
  }
  set.add(id);
}
const localKinds = new Set([
  "render",
  "event",
  "call",
  "import",
  "reader",
  "write",
  "value",
  "component",
  "input_binding",
  "inner",
  "store",
]);
function catalog(nodes: Point[], scans: Scan[]) {
  const byFile: Index = new Map(),
    byName: Index = new Map(),
    api: number[] = [];
  for (const [id, { repo, path, symbol: s }] of nodes.entries()) {
    if (s.kind === "api") api.push(id);
    for (const name of [s.name, ...s.aliases]) {
      add(byFile, `${repo}:${path}#${name}`, id);
      add(byName, `${s.kind}:${name.toLowerCase()}`, id);
    }
  }
  const front = scans.filter((s) => s.repo.role === "frontend");
  const back = scans.filter((s) => s.repo.role === "backend");
  const pair =
    front.length === 1 && back.length === 1
      ? { frontend: front[0]?.repo.id, backend: back[0]?.repo.id }
      : undefined;
  return { byFile, byName, api, nodes, pair };
}
type Catalog = ReturnType<typeof catalog>;
const localEvidence = new Set(["flag", "guard", "ui_text", "query_param", "storage_key"]);
function candidates(c: Catalog, item: Point, kind: string, name: string) {
  if (kind === "api" || kind === "request") {
    const parts = name.split(" ");
    const verb = parts.length > 1 ? parts[0] : "";
    const path = parts.at(-1) ?? "";
    if (!verb || verb === "?") return [];
    return c.api.filter((i) => {
      const s = c.nodes[i]?.symbol;
      return s && (!s.category || verb === s.category) && matches(s.name, path);
    });
  }
  const binding = name.includes("#") ? name : `${item.path}#${name}`;
  const candidates = c.byFile.get(`${item.repo}:${binding}`);
  if (localEvidence.has(kind) || (name.includes("#") && !localKinds.has(kind)))
    return Array.from(candidates ?? []).filter((i) => c.nodes[i]?.symbol.kind === kind);
  const typed = kind === "operation" || kind === "fragment";
  if (localKinds.has(kind) || typed) {
    const found = Array.from(candidates ?? []).filter((i) => {
      const t = c.nodes[i]?.symbol.kind;
      return typed
        ? t === kind
        : t &&
            ["component", "function", "store", "symbol", "ts_enum", "value", "reader", "writer"].includes(t);
    });
    if (found.length || !typed || name.includes("#")) return found;
  }
  return Array.from(c.byName.get(`${kind}:${name.toLowerCase()}`) ?? []);
}

function resolve(c: Catalog, item: Point, kind: string, name: string) {
  const raw = candidates(c, item, kind, name);
  const found =
    kind === "resolver"
      ? raw.filter((i) => {
          const resolver = c.nodes[i]?.symbol;
          return (
            resolver?.category === item.symbol.category &&
            resolver.aliases.some((alias) => alias.toLowerCase() === name.toLowerCase())
          );
        })
      : raw;
  const local = found.filter((id) => c.nodes[id]?.repo === item.repo);
  if (!["api", "request", "resolver"].includes(kind) || item.repo !== c.pair?.frontend) return local;
  const backend = found.filter((id) => c.nodes[id]?.repo === c.pair?.backend);
  if (kind === "resolver" || !local.length) return local.length ? local : backend;
  const sources = new Set(local.map((id) => isContract(c, id)));
  return [...local, ...backend.filter((id) => !sources.has(isContract(c, id)))];
}

function isContract(c: Catalog, id: number) {
  return c.nodes[id]?.symbol.owner === "openapi";
}

function warning(id: number, node: Point, reason: string, target?: string, kind?: string): Warning {
  return { repo: node.repo, path: node.path, line: node.symbol.line, reason, target, kind, node: id };
}
function groups(c: Catalog, kind: string, found: number[]) {
  return found.length > 1 && (kind === "api" || kind === "request")
    ? Map.groupBy(found, (id) => isContract(c, id)).values()
    : [found];
}
function connect(c: Catalog, graph: Graph, id: number, item: Point) {
  const symbol = item.symbol;
  if (symbol.owner !== "openapi")
    for (const issue of symbol.issues) graph.warnings.push(warning(id, item, issue));
  if (symbol.reason) graph.warnings.push(warning(id, item, symbol.reason, symbol.name));
  for (const [kind, ref] of symbol.refs) {
    const found = resolve(c, item, kind, ref);
    if (!found.length && ["input", "enum", "handler", "validator", "consumer"].includes(kind)) continue;
    for (const group of groups(c, kind, found)) {
      const candidate = group[0];
      if (candidate === undefined || group.length !== 1 || c.nodes[candidate]?.symbol.ambiguous)
        graph.warnings.push(
          warning(id, item, group.length ? "ambiguous reference" : "unresolved reference", ref, kind),
        );
      else if (id !== candidate) graph.edges.push([id, candidate, kind]);
    }
  }
}

function points(scans: Scan[]) {
  const nodes: Point[] = [];
  for (const scan of scans)
    for (const file of scan.files) {
      const seen = new Map<string, Point>();
      for (const symbol of file.symbols) {
        const key = JSON.stringify([symbol.kind, symbol.name]);
        const stored = seen.get(key);
        if (stored) {
          if (localEvidence.has(symbol.kind)) continue;
          stored.symbol.ambiguous = true;
          stored.symbol.issues.push("ambiguous declaration");
          continue;
        }
        const point = { repo: scan.repo.id, path: file.path, symbol, changes: file.changes };
        seen.set(key, point);
        nodes.push(point);
      }
    }
  return nodes;
}

export function link(scans: Scan[]) {
  const nodes = points(scans);
  const c = catalog(nodes, scans);
  const graph: Graph = { nodes, edges: [], seeds: new Map(), warnings: scans.flatMap((s) => s.warnings) };
  for (const [id, item] of nodes.entries()) {
    connect(c, graph, id, item);
    if (item.symbol.kind === "route") {
      const route = declaredPageRoute(item.symbol.name);
      graph.seeds.set(route, { frame: "", samples: new Set(), controls: new Map(), tests: [], churn: 0 });
    }
  }
  seedPages(
    graph,
    scans.flatMap((s) => s.files.flatMap((f) => f.summary.specs ?? [])),
  );
  return graph;
}
