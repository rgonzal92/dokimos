import { concerns, declarations, facts } from "../codemap/trace/facts.ts";
import { editors } from "../codemap/trace/index.ts";
import { impact, label, moduleHint } from "../codemap/trace/paths.ts";
import { shownPattern } from "../core/sanitize.ts";
import type { Lookup, Node } from "../store/codemap/lookup.ts";

function dossier(map: Lookup, nodes: Node[], route: string) {
  return [...declarations(map, nodes, route), ...nodes.flatMap(facts), ...editors(map, nodes)];
}

export function packetPages(map: Lookup, target: string, details: boolean) {
  const { hits, forward, linked } = impact(map, target);
  const limit = details ? 1 : 10;
  const selected = hits.slice(0, limit);
  const fragment = target.startsWith("/") ? (target.match(/#.+$/)?.[0] ?? "") : "";
  const reached = new Set<Node>();
  const pages = selected.map((hit) => {
    const nodes = linked(hit.root);
    for (const n of nodes) reached.add(n);
    const views = nodes.filter((n) => n.kind === "component").map(label);
    return {
      route: shownPattern(hit.route),
      shared: hit.shared,
      reason: hit.reason,
      component: views[0] ?? "",
      views,
      nodes,
      details: map.details(hit, hit.route + fragment, nodes),
      facts: dossier(map, nodes, hit.route),
      frame: hit.frame,
    };
  });
  const rest = forward.nodes.filter((n) => !reached.has(n));
  const general = dossier(map, rest, "");
  concerns(map, [...reached, ...rest]);
  const more = hits.slice(limit).map((h) => shownPattern(h.route));
  if (more.length)
    map.gaps.add(
      `Affected Pages not shown (${more.length}: ${more.slice(0, 5).join(", ")}${more.length > 5 ? ", ..." : ""}). Run impact ${shownPattern(target)} to inspect all Pages.`,
    );
  if (!pages.length)
    map.gaps.add(
      target.startsWith("/")
        ? `No matching Page for this address. ${moduleHint}`
        : "No matching Page. Try Find or Trace.",
    );
  return { generation: map.generation, pages, general, more, gaps: [...map.gaps].map((g) => `Gap: ${g}`) };
}

export type Dossier = ReturnType<typeof packetPages>;
