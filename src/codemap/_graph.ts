import { declaredPageRoute } from "../core/endpoints.ts";
import type { Graph, Point, Scan, Warning } from "../store/codemap/types.ts";
import { bindContracts } from "./_contracts.ts";
import { seedPages } from "./_pages.ts";
import { testPoints } from "./_tests.ts";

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
function catalog(nodes: Point[]) {
  const byFile: Index = new Map(),
    byName: Index = new Map();
  for (const [id, { repo, path, symbol: s }] of nodes.entries())
    for (const name of [s.name, ...s.aliases]) {
      add(byFile, `${repo}:${path}#${name}`, id);
      add(byName, `${s.kind}:${name.toLowerCase()}`, id);
    }
  return { byFile, byName, nodes };
}
type Catalog = ReturnType<typeof catalog>;
const localEvidence = new Set(["flag", "guard", "ui_text", "query_param", "storage_key"]);
const callable = new Set(
  "component function store symbol ts_enum value reader writer service resolver api".split(" "),
);
function candidates(c: Catalog, item: Point, kind: string, name: string) {
  const binding = name.includes("#") ? name : `${item.path}#${name}`;
  const candidates = c.byFile.get(`${item.repo}:${binding}`);
  if (localEvidence.has(kind) || (name.includes("#") && !localKinds.has(kind)))
    return Array.from(candidates ?? []).filter((i) => c.nodes[i]?.symbol.kind === kind);
  const typed = kind === "operation" || kind === "fragment";
  if (localKinds.has(kind) || typed) {
    const found = Array.from(candidates ?? []).filter((i) => {
      const t = c.nodes[i]?.symbol.kind;
      return typed ? t === kind : t && callable.has(t);
    });
    if (found.length || !typed || name.includes("#")) return found;
  }
  return Array.from(c.byName.get(`${kind}:${name.toLowerCase()}`) ?? []);
}

function resolve(c: Catalog, item: Point, kind: string, name: string) {
  return candidates(c, item, kind, name).filter((id) => c.nodes[id]?.repo === item.repo);
}

function warning(id: number, node: Point, reason: string, target?: string, kind?: string): Warning {
  return { repo: node.repo, path: node.path, line: node.symbol.line, reason, target, kind, node: id };
}
const network = new Set(["api", "resolver", "asserts_api", "asserts_operation"]);
const optional = new Set(["input", "enum", "handler", "validator", "consumer"]);
function follow(c: Catalog, graph: Graph, id: number, item: Point, [kind, ref]: [string, string]) {
  if (kind === "ambiguous_service")
    return graph.warnings.push(warning(id, item, "ambiguous service implementation", ref, "service"));
  const found = resolve(c, item, kind, ref);
  if (!found.length && optional.has(kind)) return;
  const candidate = found.length === 1 ? found[0] : undefined;
  if (candidate === undefined || c.nodes[candidate]?.symbol.ambiguous)
    graph.warnings.push(
      warning(id, item, found.length ? "ambiguous reference" : "unresolved reference", ref, kind),
    );
  else if (id !== candidate) graph.edges.push([id, candidate, kind]);
}
function connect(c: Catalog, graph: Graph, id: number, item: Point) {
  const symbol = item.symbol;
  const issues = symbol.owner === "openapi" ? [] : symbol.issues;
  for (const issue of issues) graph.warnings.push(warning(id, item, issue));
  if (symbol.reason) graph.warnings.push(warning(id, item, symbol.reason, symbol.name));
  for (const ref of symbol.refs) if (!network.has(ref[0])) follow(c, graph, id, item, ref);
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
  const tests = testPoints(scans);
  const { nodes, edges, warnings } = bindContracts([...points(scans), ...tests.values()]);
  const c = catalog(nodes);
  const graph: Graph = { nodes, edges: [], seeds: new Map(), warnings: scans.flatMap((s) => s.warnings) };
  const ids = new Map(nodes.map((point, id) => [point, id]));
  for (const [from, to, kind] of edges) graph.edges.push([ids.get(from) ?? 0, ids.get(to) ?? 0, kind]);
  for (const { at, ...found } of warnings) graph.warnings.push({ ...found, node: ids.get(at) });
  for (const [id, item] of nodes.entries()) {
    connect(c, graph, id, item);
    if (item.symbol.kind === "route") {
      const route = declaredPageRoute(item.symbol.name);
      graph.seeds.set(route, { frame: "", samples: new Set(), controls: new Map(), churn: 0 });
    }
  }
  seedPages(graph, tests);
  return graph;
}
