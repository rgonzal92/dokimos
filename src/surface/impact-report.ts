import { type Fact, facts } from "../codemap/trace/facts.ts";
import { type Hit, impact, label, site } from "../codemap/trace/paths.ts";
import { fenceJson, isPrivate, mask, shown, shownPattern } from "../core/sanitize.ts";
import type { Control, Lookup, Node } from "../store/codemap/lookup.ts";

const limits = { components: 25, contracts: 20, rules: 60, files: 40, gaps: 40 };

function plain(text: string) {
  return isPrivate(text) || mask(text) !== text || text.length > 180 ? "[withheld]" : text;
}
function locator({ strategy, value, name, role, source }: Control) {
  return {
    strategy,
    value: plain(value),
    ...(name ? { name: plain(name) } : {}),
    ...(role ? { role: plain(role) } : {}),
    ...(source ? {} : { origin: "browser" }),
  };
}

function components(map: Lookup, nodes: Node[]) {
  const all = nodes.filter((n) => n.kind === "component");
  const owned = Map.groupBy(map.controls(all), (control) => control.owner);
  const tested = map.tested(
    all.map((n) => n.id),
    "interacts_with",
  );
  const ranked = [...all.filter((n) => owned.has(n.id)), ...all.filter((n) => !owned.has(n.id))];
  const list = ranked.slice(0, limits.components).map((n) => ({
    id: n.id,
    name: label(n),
    location: site(n),
    tested: tested.has(n.id),
    controls: (owned.get(n.id) ?? []).slice(0, 20).map(locator),
  }));
  return { total: all.length, untested: all.length - tested.size, list };
}

function ruleText({ text, source }: Fact) {
  return { text, source };
}
function contracts(nodes: Node[]) {
  const all = nodes.filter((n) => n.kind === "contract");
  const list = all.slice(0, limits.contracts).map((n) => ({ id: n.id, name: label(n), location: site(n) }));
  return { total: all.length, list };
}
function rules(nodes: Node[], near: Node[]) {
  const server = new Set(
    "contract api resolver service handler validator consumer worker input enum".split(" "),
  );
  const found = [...new Set([...nodes.filter((n) => server.has(n.kind)), ...near])]
    .flatMap(facts)
    .filter((fact) => fact.kind === "rule" || fact.subject === "access authorize");
  const unique = [...new Map(found.map((fact) => [`${fact.text} ${fact.source}`, ruleText(fact)])).values()];
  return { total: unique.length, list: unique.slice(0, limits.rules) };
}

function tests(nodes: Node[]) {
  const all = nodes.filter((n) => n.kind === "test");
  const files = [...Map.groupBy(all, (n) => shown(`${n.repo}:${n.path}`))];
  const list = files.slice(0, limits.files).map(([file, items]) => ({
    file,
    count: items.length,
    tests: items
      .sort((a, b) => a.line - b.line)
      .slice(0, 10)
      .map((n) => ({ line: n.line, title: plain(n.name) })),
  }));
  return { total: all.length, files: files.length, list };
}

function gaps(map: Lookup, nodes: Node[]) {
  const groups = new Map<string, { reason: string; target: string; count: number; at: string }>();
  for (const { repo, path, line, reason, target } of map.unresolved(nodes)) {
    if (reason.startsWith("Note: ")) continue;
    const text = plain(reason.replace(/^Gap: /, ""));
    const key = `${text} ${target}`;
    const known = groups.get(key);
    if (known) known.count++;
    else
      groups.set(key, {
        reason: text,
        target: target ? shown(target) : "",
        count: 1,
        at: shown(`${repo}:${path}:${line}`),
      });
  }
  const all = [...groups.values()];
  return { total: all.length, list: all.slice(0, limits.gaps) };
}

function coverage(map: Lookup, hits: Hit[], nodes: Node[]) {
  const roots = hits.flatMap((hit) => hit.root?.id ?? []);
  const visited = map.tested(roots, "visits");
  const component = nodes.some((n) => n.kind === "test");
  const state = (hit: Hit) =>
    visited.has(hit.root?.id ?? 0) ? "linked" : component ? "no visit found" : "none found";
  return { state, untested: hits.filter((hit) => !visited.has(hit.root?.id ?? 0)) };
}

export function impactData(map: Lookup, target: string) {
  const { roots, hits, forward, reverse } = impact(map, target);
  const nodes = [...new Set([...reverse.nodes, ...forward.nodes])];
  const cover = coverage(map, hits, reverse.nodes);
  return {
    hits,
    cover,
    starts: roots.slice(0, 20).map((n) => ({ id: n.id, kind: n.kind, name: label(n), location: site(n) })),
    components: components(map, reverse.nodes),
    contracts: contracts(nodes),
    rules: rules(nodes, forward.nodes),
    tests: tests(reverse.nodes),
    paths: gaps(map, reverse.nodes),
  };
}
export type Impact = ReturnType<typeof impactData>;

function controlText({
  strategy,
  value,
  name,
  role,
  origin,
}: Impact["components"]["list"][number]["controls"][number]) {
  const extra = [
    role && strategy !== "role" ? `role=${role}` : "",
    name ? `name="${name}"` : "",
    origin ?? "",
  ];
  return [`${strategy}=${value}`, ...extra].filter(Boolean).join(" ");
}
function section(title: string, total: number, lines: string[], shownCount = lines.length) {
  if (!total) return [];
  const more = total - shownCount;
  return ["", `## ${title} (${total})`, ...lines, ...(more > 0 ? [`Gap: ${more} more not listed.`] : [])];
}

function examples(map: Lookup, selected: Hit[]) {
  const samples = Map.groupBy(map.samples(selected), (row) => row.page);
  return new Map(
    selected.map((hit) => [
      hit.id,
      (samples.get(hit.id) ?? []).flatMap(({ path }) => (shown(path) === path ? [path] : [])).slice(0, 2),
    ]),
  );
}

function interfaceSections(map: Lookup, data: Impact, selected: Hit[]) {
  const samples = examples(map, selected);
  const addresses = selected.flatMap((hit) => {
    const paths = samples.get(hit.id) ?? [];
    return paths.length ? [`Open ${paths.join(", ")} for ${shownPattern(hit.route)}`] : [];
  });
  const ui = data.components.list.map((c) =>
    [`${c.name} (${c.location})`, ...c.controls.map(controlText), c.tested ? "" : "no linked test"]
      .filter(Boolean)
      .join(" · "),
  );
  return [
    ...section("Example addresses", addresses.length, addresses),
    ...section("Affected components and controls", data.components.total, ui),
  ];
}
function testSections({ tests: specs, cover }: Impact) {
  const files = specs.list.map(({ file, count, tests: items }) => {
    const titles = items.slice(0, 3).map((t) => `${t.line} ${t.title}`);
    return `${file} · ${count} · ${titles.join(" | ")}${count > titles.length ? " | …" : ""}`;
  });
  const listed = specs.list.reduce((sum, file) => sum + file.count, 0);
  const missing = cover.untested.slice(0, 20).map((hit) => shownPattern(hit.route));
  const check = missing.length ? [`Check ${missing.join(", ")}`] : [];
  return [
    ...section("Existing Tests to run", specs.total, files, listed),
    ...section("Pages with no test found in source", cover.untested.length, check, missing.length),
  ];
}

export function sections(map: Lookup, data: Impact, selected: Hit[]) {
  const apis = data.contracts.list.map((c) => `${c.name} (${c.location})`);
  const checks = data.rules.list.map((r) => `${r.text} (${r.source})`);
  const unresolved = data.paths.list.map(({ reason, target, at, count }) => {
    const more = count > 1 ? ` (+${count - 1} more)` : "";
    return `Gap: ${reason}${target ? ` → ${target}` : ""} at ${at}${more}`;
  });
  return [
    ...interfaceSections(map, data, selected),
    ...section("API Contracts", data.contracts.total, apis),
    ...section("Input rules and access", data.rules.total, checks),
    ...testSections(data),
    ...section("Unresolved on these paths", data.paths.total, unresolved),
  ];
}

export function pageRow(hit: Hit) {
  return `${shownPattern(hit.route)} (30-day File Changes ${hit.churn}) ${hit.reason}`;
}

export function impactJson(
  map: Lookup,
  data: Impact,
  selected: Hit[],
  next: (count: number) => string | null,
) {
  const samples = examples(map, selected);
  const { starts, components: ui, contracts: apis, rules: checks, tests: specs, paths, hits, cover } = data;
  const report = {
    schema_version: 1,
    generation: map.generation,
    starts,
    pages: {
      total: hits.length,
      untested: cover.untested.length,
      list: selected.map((hit) => ({
        route: shownPattern(hit.route),
        reason: hit.reason,
        changes: hit.churn,
        samples: samples.get(hit.id) ?? [],
        tests: cover.state(hit),
      })),
      next: next(selected.length),
    },
    components: ui,
    contracts: apis,
    rules: checks,
    tests: specs,
    unresolved: paths,
    gaps: [...map.gaps],
  };
  const lists = [paths.list, ui.list, checks.list, specs.list, apis.list, report.pages.list];
  while (Buffer.byteLength(fenceJson(report)) > 28_000) {
    const longest = lists
      .filter((list) => list !== report.pages.list || list.length > 1)
      .reduce((a, b) => (JSON.stringify(b).length > JSON.stringify(a).length ? b : a));
    if (!longest.length) break;
    longest.length = Math.floor(longest.length / 2);
    if (longest === report.pages.list) report.pages.next = next(longest.length);
  }
  return report;
}
