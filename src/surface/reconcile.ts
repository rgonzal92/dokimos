import { isDeepStrictEqual } from "node:util";
import * as v from "valibot";
import { identityConflict, variant } from "../codemap/trace/inventory.ts";
import { activeFindings, existingTests, inventory, trialId } from "../core/plan/index.ts";
import { pageLimits } from "../store/codemap/types.ts";
import { requireOption } from "./map-cli.ts";

const part = v.object({
  ...inventory.entries,
  bases: v.optional(v.record(v.string(), v.string()), () => ({})),
});
type Part = v.InferOutput<typeof part>;
type Data = v.InferOutput<typeof inventory>;
type Fact = Data["general"][number];
type Owned = { row: Fact; route: string };
type Groups = Map<string, Map<string, Owned>>;

function consistent(a: Fact, b: Fact) {
  return (
    a.kind === b.kind && a.text === b.text && a.source === b.source && isDeepStrictEqual(a.seeds, b.seeds)
  );
}

function retain(groups: Groups, bases: Part["bases"], rows: Fact[], owner: Fact[], route = "") {
  for (const row of rows) {
    const base = Object.hasOwn(bases, row.id) ? bases[row.id] : row.id;
    requireOption(base, identityConflict);
    const versions = groups.get(base) ?? new Map<string, Owned>();
    groups.set(base, versions);
    let first = versions.get(row.digest);
    if (!first) {
      first = { row, route };
      versions.set(row.digest, first);
      owner.push(row);
    } else requireOption(consistent(first.row, row), identityConflict);
    const routes = new Set([...first.row.also, route, ...row.also]);
    routes.delete(first.route);
    routes.delete("");
    first.row.also = [...routes];
  }
}
type Page = Data["pages"][number];
type Reference = v.InferOutput<typeof activeFindings>[number] | v.InferOutput<typeof existingTests>[number];

function references(result: Data, route: string, key: keyof typeof pageLimits, rows: Reference[]) {
  const kept = new Map<string, Reference>();
  for (const row of rows) {
    const id = "id" in row ? row.id : JSON.stringify([row.file, row.line, row.title]);
    const prior = kept.get(id);
    if (!prior) kept.set(id, row);
    else if (!isDeepStrictEqual(prior, row)) {
      const label = key === "findings" ? "Finding history" : "Existing Test details";
      result.gaps.push(`Gap: ${label} conflict for ${route}. Verify the current evidence.`);
    }
  }
  const extra = kept.size - pageLimits[key];
  if (extra > 0) result.omitted[key] = Number(result.omitted[key] ?? 0) + extra;
  return [...kept.values()].slice(0, pageLimits[key]);
}

function pageFor(result: Data, page: Page) {
  const route = page.route;
  let saved = route === "[withheld]" ? undefined : result.pages.find((p) => p.route === route);
  if (!saved) {
    saved = { ...page, obligations: [], tests: [], findings: [] };
    result.pages.push(saved);
  } else {
    if (!isDeepStrictEqual(saved.findings, page.findings))
      result.gaps.push(`Gap: Finding history differs between reads of ${route}. Verify current findings.`);
    if (
      saved.component !== page.component ||
      saved.location !== page.location ||
      !isDeepStrictEqual(saved.views, page.views)
    ) {
      result.gaps.push(`Gap: Page details conflict for ${route}. Verify the affected views.`);
      saved.views = [...new Set([...saved.views, ...page.views])];
    }
  }
  const tests = [...saved.tests, ...page.tests],
    findings = [...saved.findings, ...page.findings];
  requireOption(
    v.is(existingTests, tests) && v.is(activeFindings, findings),
    "Page evidence unavailable. Repeat this lookup.",
  );
  saved.tests = references(result, route, "tests", tests);
  saved.findings = references(result, route, "findings", findings);
  return saved;
}

function merge(result: Data, groups: Groups, next: Part) {
  for (const page of next.pages) {
    const saved = pageFor(result, page);
    retain(groups, next.bases, page.obligations, saved.obligations, page.route);
  }
  result.gaps.push(...next.gaps);
  result.omitted_routes.push(...next.omitted_routes);
  for (const [k, n] of Object.entries(next.omitted)) {
    const count = typeof n === "number" ? n : Object.values(n).reduce((a, b) => a + b, 0);
    result.omitted[k] = Number(result.omitted[k] ?? 0) + count;
  }
}

export function reconcile(raw: unknown[], gaps: string[]) {
  const parts = raw.map((value) => {
    const parsed = v.safeParse(part, value);
    requireOption(parsed.success, identityConflict);
    return parsed.output;
  });
  const generation = parts[0]?.generation ?? "";
  requireOption(
    parts.every((p) => p.generation === generation),
    "Map changed. Repeat this lookup.",
  );
  const result = v.parse(inventory, { generation, gaps });
  const groups: Groups = new Map();
  for (const next of parts) merge(result, groups, next);
  for (const next of parts) retain(groups, next.bases, next.general, result.general);
  assign(groups, parts.length > 1);
  remainingRoutes(
    result,
    parts.flatMap((part) => part.shared_leads ?? []),
  );
  if (parts.length > 1 && Object.entries(result.omitted).some(([k, n]) => k !== "pages" && n))
    result.gaps.push(
      "Gap: Omitted facts, tests and findings count occurrences across targets. Unique count unknown.",
    );
  result.gaps = [...new Set(result.gaps)];
  return result;
}

function remainingRoutes(result: Data, leads: string[]) {
  const shown = result.pages.map((page) => page.route);
  const remaining = (routes: string[]) => {
    const seen = new Set(shown);
    return routes.filter((route) => {
      if (route === "[withheld]") return true;
      if (seen.has(route)) return false;
      seen.add(route);
      return true;
    });
  };
  if ([...shown, ...leads, ...result.omitted_routes].includes("[withheld]"))
    result.gaps.push("Gap: Withheld routes count as occurrences. Unique count unknown.");
  const shared = remaining(leads);
  if (shared.length) result.shared_leads = shared;
  result.omitted_routes = remaining(result.omitted_routes);
  if (result.omitted_routes.length || result.omitted.pages !== undefined)
    result.omitted.pages = result.omitted_routes.length;
}

function assign(groups: Groups, combined: boolean) {
  const used = new Set<string>();
  for (const [base, versions] of groups) {
    const sorted = [...versions.values()].sort((a, b) => (a.row.digest < b.row.digest ? -1 : 1));
    for (const [i, { row }] of sorted.entries()) {
      if (combined) row.id = variant(base, i);
      for (const id of [row.id, ...row.seeds.map((s) => trialId(row.id, s.case))]) {
        requireOption(!used.has(id), identityConflict);
        used.add(id);
      }
    }
  }
}
