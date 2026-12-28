import * as v from "valibot";
import { codeSymbol, type Locator } from "../core/models.ts";
import { mask } from "../core/sanitize.ts";
import type { Graph, Point, Scan, Spec, Warning } from "../store/codemap/types.ts";

export type Tests = Map<Spec, Point>;
export function testPoints(scans: Scan[]) {
  const tests: Tests = new Map();
  for (const { repo, files } of scans)
    for (const { path, changes, summary } of files) {
      const titles = new Set<string>();
      for (const spec of summary.specs ?? []) {
        const title = mask(spec.title);
        const name = titles.has(title) ? `${title} (line ${spec.line})` : title;
        titles.add(title);
        const refs = spec.apis.map(([kind, ref]) => [`asserts_${kind}`, ref]);
        const checks = spec.assertions.map((text, i) => [spec.lines?.[i] ?? 0, text]);
        const symbol = v.parse(codeSymbol, { kind: "test", name, line: spec.line, refs, checks });
        tests.set(spec, { repo: repo.id, path, symbol, changes });
      }
    }
  return tests;
}

type Owners = Map<string, Set<number>>;
function identities({ test_id, aria_role, aria_name, stable_selector }: Locator) {
  const found: string[] = [];
  if (test_id) found.push(`test ${test_id}`);
  if (stable_selector) found.push(`css ${stable_selector}`);
  if (aria_role && aria_name) found.push(`role ${aria_role} ${aria_name}`);
  return found;
}
function owners(graph: Graph, ids: Iterable<number>) {
  const found: Owners = new Map();
  for (const id of ids)
    for (const [control] of graph.nodes[id]?.symbol.controls ?? [])
      for (const key of identities(control)) found.set(key, (found.get(key) ?? new Set()).add(id));
  return found;
}

export type Visited = Map<string, { route: string; ids: number[] }>;
class Linker {
  readonly #graph: Graph;
  readonly #everywhere: Owners;
  readonly #pages = new Map<number[], Owners>();
  constructor(graph: Graph) {
    this.#graph = graph;
    this.#everywhere = owners(graph, graph.nodes.keys());
  }

  #candidates(seen: Visited, location: string) {
    const page = seen.get(location);
    if (!page) return seen.size ? undefined : this.#everywhere;
    const known = this.#pages.get(page.ids) ?? owners(this.#graph, page.ids);
    this.#pages.set(page.ids, known);
    return known;
  }

  components(id: number, point: Point, spec: Spec, seen: Visited) {
    const linked = new Set<number>();
    for (const [location, control] of spec.controls) {
      const source = this.#candidates(seen, location);
      const [key] = identities(control);
      if (!source || !key) continue;
      const [found, ...others] = source.get(key) ?? [];
      if (found !== undefined && !others.length) linked.add(found);
      else if (found !== undefined || control.test_id)
        this.#graph.warnings.push(unmatched(point, id, control, others.length));
    }
    return linked;
  }
}

export function linkTests(
  graph: Graph,
  tests: Tests,
  visited: Map<Spec, Visited>,
  routes: Map<string, number[]>,
) {
  const ids = new Map(graph.nodes.map((point, id) => [point, id]));
  const linker = new Linker(graph);
  for (const [spec, point] of tests) {
    const id = ids.get(point);
    if (id === undefined) continue;
    const seen: Visited = visited.get(spec) ?? new Map();
    const opened = new Set([...seen.values()].flatMap(({ route }) => routes.get(route) ?? []));
    for (const target of opened) graph.edges.push([id, target, "visits"]);
    for (const target of linker.components(id, point, spec, seen))
      graph.edges.push([id, target, "interacts_with"]);
  }
}
function unmatched({ repo, path, symbol }: Point, node: number, control: Locator, count: number): Warning {
  const reason = count ? "ambiguous test selector" : "test selector matches no component";
  return { repo, path, line: symbol.line, node, reason, target: control.intent, kind: "component" };
}
