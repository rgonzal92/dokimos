import { declaredPageRoute, urlPath } from "../core/endpoints.ts";
import type { Locator } from "../core/models.ts";
import type { Graph, Seeds, Spec } from "../store/codemap/types.ts";
import { linkTests, type Tests, type Visited } from "./_tests.ts";

type Links = Map<string, Set<string>>;
function record(links: Links, label: string, target: string) {
  const routes = links.get(label) ?? new Set();
  routes.add(target);
  links.set(label, routes);
}

function routeFor(graph: Graph, url: string) {
  const value = declaredPageRoute(urlPath(url));
  if (graph.seeds.has(value)) return value;
  const parts = value.split("/");
  let found: string | undefined;
  for (const route of graph.seeds.keys()) {
    const pattern = route.split("/");
    if (pattern.length !== parts.length || !pattern.every((p, i) => p === parts[i] || p === ":id")) continue;
    if (found) return;
    found = route;
  }
  return found;
}

function neighbors(graph: Graph) {
  const next = new Map<number, number[]>();
  for (const [source, target] of graph.edges) {
    const targets = next.get(source) ?? [];
    targets.push(target);
    next.set(source, targets);
  }
  return next;
}
function reached(next: Map<number, number[]>, start: number) {
  const seen = new Set([start]);
  let queue = [start];
  for (let hop = 0; hop < 6 && queue.length; hop++) {
    const fresh = [];
    for (const src of queue)
      for (const dst of next.get(src) ?? []) {
        if (seen.has(dst)) continue;
        if (seen.size >= 1024) return { seen, limited: true };
        seen.add(dst);
        fresh.push(dst);
      }
    queue = fresh;
  }
  return { seen, limited: queue.some((i) => next.get(i)?.some((id) => !seen.has(id))) };
}
function compatible(specific: Locator, partial: Locator) {
  return (["test_id", "aria_role", "aria_name", "stable_selector", "frame_chain"] as const).every(
    (k) => !specific[k] || !partial[k] || specific[k] === partial[k],
  );
}
type Control = { control: Locator; handler: string; owner?: number };
function addControl(seeds: Seeds, found: Control, rejected: Set<string>, spec = false) {
  const { control } = found;
  const intent = control.intent;
  const existing = seeds.controls.get(intent);
  if (existing && spec && compatible(existing.control, control)) return;
  if (existing) {
    seeds.controls.delete(intent);
    rejected.add(intent);
  } else if (!rejected.has(intent)) seeds.controls.set(intent, found);
}

function renders(graph: Graph) {
  const next = new Map<number, number[]>();
  for (const [from, to, kind] of graph.edges) {
    if (kind !== "render") continue;
    const group = next.get(from) ?? [];
    group.push(to);
    next.set(from, group);
  }
  return (start: number) => {
    const ids = [start],
      seen = new Set<number>(),
      repeated = new Set<number>();
    let pending = [start];
    for (let depth = 0; depth < 6; depth++) {
      const fresh: number[] = [];
      for (const id of pending)
        for (const child of next.get(id) ?? []) {
          if (repeated.has(child)) continue;
          if (seen.has(child)) repeated.add(child);
          seen.add(child);
          fresh.push(child);
          if (ids.length >= 1024) return [];
          ids.push(child);
        }
      pending = fresh;
    }
    return ids;
  };
}
function attach(graph: Graph, route: string, ids: number[], headings: Links, rejected: Set<string>) {
  const seeds = graph.seeds.get(route);
  if (!seeds) return;
  const frames: string[] = [];
  for (const id of ids) {
    const point = graph.nodes[id];
    if (!point) continue;
    const symbol = point.symbol;
    for (const title of symbol.headings) record(headings, title, route);
    for (const chain of symbol.frames) frames.push(chain);
    for (const [control, handler] of symbol.controls)
      addControl(seeds, { control, handler, owner: id }, rejected);
  }
  if (frames.length === 1) seeds.frame = frames[0] ?? "";
}
function churn(graph: Graph, ids: Set<number>) {
  const files = new Map<string, number>();
  for (const id of ids) {
    const point = graph.nodes[id];
    if (point) files.set(JSON.stringify([point.repo, point.path]), point.changes);
  }
  return [...files.values()].reduce((total, changes) => total + changes, 0);
}
function competing(graph: Graph) {
  const owners = new Set<string>();
  const ambiguous = new Set<string>();
  for (const { symbol } of graph.nodes) {
    if (symbol.kind !== "route") continue;
    const route = declaredPageRoute(symbol.name);
    if (owners.has(route) || symbol.ambiguous) ambiguous.add(route);
    owners.add(route);
  }
  return ambiguous;
}
function sourcePages(graph: Graph) {
  const ambiguous = competing(graph);
  const links: Links = new Map(),
    headings: Links = new Map();
  const rejected = new Map<string, Set<string>>();
  const next = neighbors(graph);
  const rendered = renders(graph);
  const pages = new Map<string, number[]>();
  const roots = new Map<string, number[]>();
  for (const [id, point] of graph.nodes.entries()) {
    for (const [label, href] of point.symbol.links) record(links, label, href);
    if (point.symbol.kind !== "route") continue;
    const route = declaredPageRoute(point.symbol.name);
    roots.set(route, [...(roots.get(route) ?? []), id]);
    const result = reached(next, id);
    const conflicts = rejected.get(route) ?? new Set<string>();
    rejected.set(route, conflicts);
    const seeds = graph.seeds.get(route);
    if (seeds) seeds.churn = Math.max(seeds.churn, churn(graph, result.seen));
    const {
      path,
      repo,
      symbol: { line },
    } = point;
    if (ambiguous.has(route))
      graph.warnings.push({ repo, path, line, node: id, reason: "Gap: ambiguous Page declaration" });
    else {
      const ids = rendered(id);
      pages.set(route, [...new Set(ids)]);
      attach(graph, route, ids, headings, conflicts);
    }
    if (conflicts.size) graph.warnings.push({ repo, path, line, node: id, reason: "Gap: ambiguous control" });
    if (result.limited)
      graph.warnings.push({ repo, path, line, node: id, reason: "Gap: component traversal limit" });
  }
  return { links, headings, rejected, pages, roots };
}

function addresses(links: Links, headings: Links, spec: Spec) {
  const urls: Links = new Map();
  for (const [url, name] of spec.visits) record(urls, url, name);
  for (const [label, name] of spec.clicks) {
    const targets = links.get(label) ?? headings.get(label);
    if (targets?.size === 1) for (const href of targets) record(urls, href, name);
  }
  return urls;
}
export function seedPages(graph: Graph, tests: Tests) {
  const { links, headings, rejected, pages, roots } = sourcePages(graph);
  const visited = new Map<Spec, Visited>();
  for (const spec of tests.keys()) {
    const seen: Visited = new Map();
    visited.set(spec, seen);
    for (const [url, names] of addresses(links, headings, spec)) {
      const route = routeFor(graph, url);
      const seeds = route && graph.seeds.get(route);
      if (!seeds) continue;
      const page = pages.get(route);
      seen.set(url, { route, ids: page ?? [] });
      names.delete("");
      if (names.size && page) {
        seeds.pageObjects ??= new Set();
        for (const name of names) seeds.pageObjects.add(name);
      }
      if (!url.includes(":")) seeds.samples.add(url);
      for (const [location, control] of spec.controls) {
        if (location === url)
          addControl(seeds, { control, handler: "" }, rejected.get(route) ?? new Set(), true);
      }
    }
  }
  linkTests(graph, tests, visited, roots);
}
