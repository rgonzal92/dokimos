import { settingKey } from "../../core/models.ts";
import { describeEffect } from "../../core/rules.ts";
import { evidenceText, shown, shownPattern } from "../../core/sanitize.ts";
import type { Lookup, Node } from "../../store/codemap/lookup.ts";
import { chain, concerns, type Fact, lines } from "./facts.ts";
import { key, linkedPages, site, targets, upstream, walk } from "./paths.ts";

type Question = {
  mode: string;
  target: string | null;
  setting: string | null;
  focus: string | null;
  cite: string | null;
  page: number | null;
};

function words(text: string) {
  return (
    text
      .replace(/([a-z])([A-Z])/g, "$1 $2")
      .toLowerCase()
      .match(/[\p{L}\p{N}]+/gu) ?? []
  );
}

function search(map: Lookup, target: string) {
  const exact = targets(map, target);
  if (exact.length) return { found: exact, unique: exact.length === 1 };
  const terms = words(target).filter((word) => word.length > 1);
  const token = terms.join("");
  const scored = map.search([...terms, token]).map((n) => {
    const name = words(n.name);
    const score = name.filter((w) => terms.includes(w)).length * 2 + Number(name.join("") === token);
    return { n, score };
  });
  scored.sort((a, b) => b.score - a.score);
  return { found: scored.map((row) => row.n), unique: scored[0]?.score !== scored[1]?.score };
}

function related(map: Lookup, starts: Node[]) {
  const reached = upstream(map, starts);
  const hits = linkedPages(map, reached);
  const notes = hits
    .slice(0, 10)
    .map((h) => `Related Page ${shownPattern(h.route)} (${h.root ? site(h.root) : "unknown"})`);
  if (hits.length > 10) map.gaps.add(`Additional related Pages omitted (${hits.length - 10}).`);
  return { notes, parents: hits.slice(0, 10).flatMap((h) => h.path.slice(1)) };
}

function setting(map: Lookup, name: string) {
  const short = name.replace(/^(?:localStorage|sessionStorage):/, "");
  const matches = map.search([short]);
  const hits = matches.filter(
    (n) =>
      n.item.effects.some((e) => e.action === "reads" && (settingKey(e) === name || e.subject === name)) ||
      n.item.refs.some(([k, v]) => ["flag", "query_param"].includes(k) && v === name) ||
      n.item.effects.some((e) => e.guards.includes(name)),
  );
  const changes = matches.flatMap((n) =>
    writer(map, n, new Set([name, `localStorage:${name}`, `sessionStorage:${name}`]), hits.length > 0),
  );
  if (!hits.length)
    return changes.length
      ? changes.map((f) => `${f.text} (${f.source})`)
      : [
          "No matching setting. A display field or column may have no setting. Try a dotted name or component.",
        ];
  const { notes, parents } = related(map, hits);
  return explain(map, hits, [...notes, `Setting ${shown(name)}`], parents);
}

function writer(map: Lookup, n: Node, keys: Set<string>, skip = false): Fact[] {
  if (skip) return [];
  const matched = n.item.effects.filter((e) => e.action === "writes" && keys.has(settingKey(e)));
  if (!matched.length) return [];
  const pages = linkedPages(map, upstream(map, [n])).filter((h) => h.root?.repo === n.repo);
  if (pages.length > 10) map.gaps.add("Additional setting editor Pages omitted.");
  const editor =
    pages
      .slice(0, 10)
      .map((h) => shownPattern(h.route))
      .join(", ") || "unmapped";
  return matched.map((e) => ({
    owner: n,
    kind: "prerequisite",
    source: site(n, e.line),
    text: `Possible editor ${editor} ${describeEffect(e)[0]}`,
    meaning: [settingKey(e), e.value, e.when, e.hidden],
  }));
}

export function editors(map: Lookup, nodes: Node[]) {
  const names = new Set<string>();
  const keys = new Map<string, Set<string>>();
  for (const n of nodes) {
    const area = keys.get(n.repo) ?? new Set<string>();
    for (const e of n.item.effects) {
      if (e.action !== "reads" || !settingKey(e)) continue;
      names.add(e.subject);
      area.add(settingKey(e));
    }
    keys.set(n.repo, area);
  }
  if (!names.size) return [];
  if (names.size > 24) map.gaps.add("Additional setting editors omitted.");
  return map.search([...names]).flatMap((n) => writer(map, n, keys.get(n.repo) ?? new Set()));
}

function explain(map: Lookup, starts: Node[], notes: string[], parents: Node[] = []) {
  const found = walk(map, starts);
  const nodes = [...new Set([...parents, ...found.nodes])];
  const writers = editors(map, nodes);
  const anchor = starts[0];
  if (anchor && key(anchor) !== "[withheld]")
    notes.push(`Proof --cite ${map.generation.slice(0, 12)}.${shown(anchor.kind)}:${key(anchor)}`);
  notes.push(...writers.map((f) => `${f.text} (${f.source})`));
  concerns(map, nodes);
  notes.push(`Indexed evidence, ${nodes.length} definitions. No reviewed expectation.`);
  const facts = lines(nodes);
  const links = nodes.filter(
    (n) => !["ui_text", "flag", "guard", "storage_key", "query_param"].includes(n.kind),
  );
  return [...new Set([...notes, ...facts, ...links.map((n) => `Candidate ${chain(n)}`)])];
}

function focusOn(map: Lookup, root: Node, focus: string, notes: string[]) {
  const possible = map.named(focus);
  const reverse = upstream(map, possible, { only: root.id });
  const path = reverse.paths.get(root.id);
  if (!path?.length) return ["No matching definition on this Page. Check the name or trace without focus."];
  const hit = path[0];
  if (!hit) return [];
  notes.push(`Focus ${key(hit)}`);
  return explain(map, [hit], notes, path.slice(1).reverse());
}

function choices(map: Lookup, nodes: Node[], category: "roots" | "matches", page: number) {
  const start = (page - 1) * 5;
  if (nodes.length > start + 5)
    map.gaps.add(
      `partial: additional ${category} omitted (${nodes.length - start - 5}). Continue with --page ${page + 1}.`,
    );
  if (start >= nodes.length) map.gaps.add("No candidates on this page.");
  return nodes.slice(start, start + 5);
}

function route(map: Lookup, target: string, focus: string | null, number: number) {
  if (!target.startsWith("/"))
    return ["Trace expects a route beginning with /. For a symbol use find -- NAME or impact -- NAME."];
  const page = map.page(target);
  const roots = page ? map.roots(page) : [];
  const root = roots[0];
  if (!root || !page) {
    if (page) map.gaps.add("Saved Page has no source declaration.");
    const actions = map.endpoints(target);
    if (actions.length)
      return explain(map, actions, [
        "Saved HTTP actions and possible callers. Runtime routing unverified.",
        ...related(map, actions).notes,
      ]);
    return ["No source root. Check nested routes or refresh.", ...(page ? map.memories(page.route) : [])];
  }
  if (roots.length > 1)
    return [
      "Competing roots. Check the definition.",
      ...choices(map, roots, "roots", number).map((n) => site(n)),
    ];
  const notes = [`Saved ${shownPattern(page.route)} (${site(root)})`, ...map.memories(page.route)];
  return focus ? focusOn(map, root, focus, notes) : explain(map, roots, notes);
}

function proof(map: Lookup, cite: string, page: number) {
  const [_, gen, kind, name] = /^([\da-f]+)\.(\w+):(.+)$/.exec(cite) ?? [];
  if (!name || gen !== map.generation.slice(0, 12)) return ["Gap: Expired proof. Repeat the original trace."];
  const found = map.named(name).filter((n) => n.kind === kind);
  const n = found[0];
  if (!n || found.length !== 1) return ["Gap: Invalid citation. Repeat the original trace."];
  const expanded = walk(map, found).nodes;
  const pages: string[][] = [[]];
  let room = 1800;
  for (const text of [...lines(expanded), ...expanded.map(chain)]) {
    const size = Buffer.byteLength(evidenceText(text)) + 1;
    if (size > room || pages.at(-1)?.length === 10) {
      pages.push([]);
      room = 1800;
    }
    pages.at(-1)?.push(size > 1800 ? "Gap: proof excerpt clipped. Check the cited source." : text);
    room -= Math.min(1800, size);
  }
  const rows = pages[page - 1];
  if (!rows) return ["Gap: Invalid proof page."];
  const next = page < pages.length ? ` · Repeat with --page ${page + 1}` : "";
  return [
    `Proof ${page}/${pages.length}${next} · cited source digest ${map.digest(n.repo, n.path) ?? "unknown"}`,
    ...rows,
  ];
}

export function trace(map: Lookup, q: Question) {
  const target = q.target?.trim() ?? "";
  if (q.cite) return proof(map, q.cite, q.page ?? 1);
  if (q.setting) return setting(map, q.setting);
  if (q.mode === "trace") return route(map, target, q.focus, q.page ?? 1);
  const { found, unique } = search(map, target);
  const focus = found[0];
  if (!focus) return ["No match in indexed vocabulary. Check a name or route."];
  const visible = choices(map, found, "matches", q.page ?? 1);
  if (!visible.length) return ["No candidates on this page."];
  const { notes, parents } = related(map, visible);
  if (!unique || visible[0] !== focus) return ["Choose a Page or definition.", ...notes, ...visible.map(key)];
  return explain(map, [focus], [`Focus ${key(focus)}`, ...visible.slice(1).map(key), ...notes], parents);
}
