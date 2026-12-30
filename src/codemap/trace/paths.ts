import { contractPath, declaredPageRoute } from "../../core/endpoints.ts";
import { shown, shownPattern } from "../../core/sanitize.ts";
import type { Edge, Lookup, Node, Page, Upstream } from "../../store/codemap/lookup.ts";

export function site(n: Node, line = n.line) {
  return shown(`${n.repo}:${n.path}:${line}`);
}

export function key(n: Node) {
  return shown(`${n.repo}:${n.path}#${n.name}`);
}

export function label(n: Node) {
  if (n.kind === "route") return shownPattern(declaredPageRoute(n.name));
  const path = n.kind === "contract" ? contractPath(n.name) : "";
  if (path) return `${n.name.slice(0, -path.length)}${shownPattern(path)}`;
  if (n.kind === "api") return shownPattern(n.name.split(" ")[0] ?? "");
  return shown(n.name);
}

type Reach = { nodes: Node[]; paths: Map<number, Node[]>; edges: Edge[] };
export type Hit = Page & { root?: Node; reason: string; path: Node[]; shared?: boolean };

export function walk(map: Lookup, roots: Node[], depth = 128): Reach {
  const seen: Reach = { nodes: roots.slice(), paths: new Map(roots.map((n) => [n.id, [n]])), edges: [] };
  let front = roots;
  for (let step = 0; front.length; step++) {
    const next = new Map<number, Node[]>();
    for (const edge of map.edges(front)) {
      if (["tentative", "import", "unresolved", "alias"].includes(edge.kind)) continue;
      const path = seen.paths.get(edge.src);
      if (path && !seen.paths.has(edge.dst) && !next.has(edge.dst)) next.set(edge.dst, path);
      seen.edges.push(edge);
    }
    if (!next.size) break;
    if (step === depth) {
      map.gaps.add(`partial: paths deeper than ${depth} links not checked. Paths remaining unknown.`);
      break;
    }
    front = map.load(new Set(next.keys()));
    for (const n of front) seen.paths.set(n.id, [...(next.get(n.id) ?? []), n]);
    seen.nodes.push(...front);
  }
  return seen;
}

function parents({ ids, edges }: Upstream) {
  const order = new Map(ids.map((id, i) => [id, i]));
  const found = new Map<number, number>();
  for (const { src, dst } of edges) {
    const at = order.get(dst) ?? Infinity;
    const current = order.get(found.get(src) ?? -1) ?? Infinity;
    if (at < (order.get(src) ?? -1) && at < current) found.set(src, dst);
  }
  return found;
}

export function upstream(map: Lookup, starts: Node[], { narrow = false, only = 0, stop = true } = {}): Reach {
  const found = map.upstream(
    starts.map((n) => n.id),
    { narrow, stop },
  );
  const back = parents(found);
  const nodes = map.load(new Set(found.ids));
  const byId = new Map(nodes.map((n) => [n.id, n]));
  for (const { id, callers } of found.stopped) {
    const helper = byId.get(id);
    if (helper)
      map.gaps.add(
        `${label(helper)} has ${callers} callers (>10 cutoff). Run impact ${label(helper)} to retrieve callers in bounded pages.`,
      );
  }
  const paths = new Map<number, Node[]>();
  const wanted = new Set([only, ...starts.map((n) => n.id)]);
  for (const { id, kind } of nodes) {
    if (kind !== "route" && !wanted.has(id)) continue;
    const path: Node[] = [];
    for (let at: number | undefined = id; at !== undefined; at = back.get(at)) {
      const node = byId.get(at);
      if (node) path.unshift(node);
    }
    paths.set(id, path);
  }
  return { nodes, paths, edges: found.edges };
}

export function linkedPages(map: Lookup, seen: Reach) {
  const roots = seen.nodes.filter((n) => n.kind === "route");
  const hits = new Map<number, Hit>();
  for (const page of map.pages(roots)) {
    const path = seen.paths.get(page.root) ?? [],
      root = path.at(-1);
    if (!root) continue;
    const reason =
      path.length === 1
        ? `exact route (${site(root)})`
        : inputPath(path, root) || path.slice(0, -1).map(label).join(" → ");
    const existing = hits.get(page.id);
    if (!existing || existing.path.length > path.length) hits.set(page.id, { ...page, root, path, reason });
  }
  return [...hits.values()].sort(
    (a, b) => a.path.length - b.path.length || b.churn - a.churn || a.route.localeCompare(b.route),
  );
}

export function targets(map: Lookup, target: string) {
  if (!target.startsWith("/")) return map.named(target);
  const page = map.page(target);
  const roots = page ? map.roots(page) : [];
  return roots.length ? roots : map.endpoints(target);
}

export const moduleHint = "For an embedded app, look up its module route separately.";
export function impact(map: Lookup, target: string) {
  const roots = targets(map, target);
  const reverse = upstream(map, roots);
  const hits = linkedPages(map, reverse);
  const forward = walk(map, roots, 6);
  if (target.startsWith("/") && !hits.length) {
    const saved = map.page(target);
    if (saved) {
      map.gaps.add(`Saved Page has no source declaration. ${moduleHint}`);
      hits.unshift({ ...saved, reason: "saved Page", path: [] });
    }
  }
  const shared = roots.length === 1 && roots[0]?.kind === "route" ? siblings(map, hits, forward) : [];
  hits.sort(
    (a, b) =>
      Number(!!a.shared) - Number(!!b.shared) ||
      a.path.length - b.path.length ||
      b.churn - a.churn ||
      a.route.localeCompare(b.route),
  );
  return { roots, hits, forward, reverse, linked: subgraph([forward, reverse, ...shared]) };
}

function inputPath(path: Node[], root: Node) {
  const fn = path.at(-2);
  if (!fn) return "";
  const links = root.item.inputs.filter((i) => !i.uncertain && i.producer.split("#").at(-1) === fn.name);
  const rows = links.slice(0, 3).map((i) => {
    const initial = i.state && !i.binding.startsWith("postMessage ") ? "initial state " : "";
    const binding = i.binding.split(" ").map(shown).join(" ");
    const component = shown(i.target.split("#").at(-1) ?? "");
    return `${initial}${binding} (${site(root, i.call_line)}) → ${component}.${shown(i.prop)} (${site(root, i.line)})`;
  });
  return rows.length ? `${label(fn)} → ${rows.join(" · ")}` : "";
}

function subgraph(groups: Reach[]) {
  const nodes = new Map(groups.flatMap((g) => g.nodes).map((n) => [n.id, n]));
  const outgoing = Map.groupBy(
    groups.flatMap((g) => g.edges),
    (e) => e.src,
  );
  return function linked(start: Node | undefined) {
    const selected = new Set<Node>();
    if (start) selected.add(start);
    for (const n of selected) {
      for (const edge of outgoing.get(n.id) ?? []) {
        const target = nodes.get(edge.dst);
        if (target) selected.add(target);
      }
    }
    return [...selected];
  };
}

function siblings(map: Lookup, hits: Hit[], forward: Reach) {
  const leads = forward.nodes.filter(
    (n) =>
      n.kind !== "route" &&
      ["component", "function", "store", "operation", "contract", "symbol"].includes(n.kind),
  );
  if (!leads.length) return [];
  const reverse = upstream(map, leads, { narrow: true });
  const candidates = linkedPages(map, reverse).filter((hit) => hit.path.length <= 7);
  const names = new Set(hits.map((h) => h.id));
  const byNode = Map.groupBy(
    candidates.filter((h) => !names.has(h.id)),
    (h) => h.path[0],
  );
  for (const candidate of candidates) {
    const first = candidate.path[0];
    if (!first || names.has(candidate.id)) continue;
    const omitted = byNode.get(first)?.length ?? 0;
    if (omitted + 1 >= 5) {
      map.gaps.add(
        `shared dependency ${label(first)} has ${omitted + 1} consumers (${omitted} Pages omitted; run impact ${label(first)}).`,
      );
      continue;
    }
    const depth = forward.paths.get(first.id)?.length ?? 0;
    if (depth + candidate.path.length > 8) continue;
    hits.push({ ...candidate, shared: true, reason: `shared dependency candidate ${candidate.reason}` });
  }
  return [reverse];
}
