import * as v from "valibot";
import { checked, digest, type Item, inventory, type Plan, type Proof } from "./_model.ts";

type Inventory = v.InferOutput<typeof inventory>;
type Options = {
  build: string;
  now: number;
  ticket?: string;
  request?: string;
  requestPages?: string[];
  base?: string;
  pasted?: boolean;
  missingTicket?: boolean;
  goal?: Plan["default_goal"];
  explicit?: boolean;
};
export function trialId(parent: string, label: string) {
  return `${parent}:${label.length <= 80 ? label : digest(label).slice(0, 12)}`;
}

function entries(data: Inventory, enumIds: Set<string>) {
  const result = [];
  for (const page of [...data.pages, { route: "", obligations: data.general }]) {
    for (const fact of page.obligations) {
      const { seeds, ...item } = fact;
      const row = { ...item, page: page.route, origin: "map" };
      result.push(row);
      for (const seed of seeds) {
        const { value, measure } = seed;
        const comparison = fact.text.replace(/-?\d+(?:\.\d+)?/g, "~");
        const id = trialId(fact.id, seed.case);
        const option = seed.case === `valid:${value}`;
        if (option) enumIds.add(id);
        const meaning = option ? [value] : measure ? [value, measure, comparison] : [fact.digest, value];
        result.push({
          ...row,
          id,
          parent: fact.id,
          digest: digest(meaning),
          text: `${fact.text} → try ${[seed.case, value, measure].filter(Boolean).join(" ")}`,
          disposition: "needs_confirmation",
        });
      }
    }
  }
  return result;
}
export function seed(name: string, target: string, input: unknown, opts: Options) {
  return fromInventory(name, target, input, opts).plan;
}
function requestObligation(opts: Options) {
  if (!opts.request) return [];
  return [
    {
      id: "REQ1",
      text: opts.request,
      origin: "user",
      page: opts.requestPages?.[0] ?? "",
      also: opts.requestPages?.slice(1) ?? [],
      source: `User request (${new Date(opts.now).toISOString().slice(0, 10)})`,
      disposition: "unknown",
      digest: digest(["user", opts.request]),
    },
  ];
}
function fromInventory(name: string, target: string, input: unknown, opts: Options) {
  const enumIds = new Set<string>();
  const data = v.parse(inventory, input);
  const gaps = data.gaps.map((text) => ({ text }));
  for (const [key, value] of Object.entries(data.omitted)) {
    const count = typeof value === "number" ? value : Object.values(value).reduce((n, m) => n + m, 0);
    if (count)
      gaps.push({
        text:
          key === "pages" && !data.omitted_routes.includes("[withheld]")
            ? `${count} Pages omitted from the inventory.`
            : `Inventory omitted ${count} occurrences (${key}).`,
      });
  }
  const plan = checked({
    schema_version: 1,
    plan_id: name,
    target,
    ticket: opts.ticket ?? "",
    request: opts.request ?? "",
    base: opts.base ?? "",
    pasted: opts.pasted ?? false,
    default_goal: opts.goal,
    explicit_goal: opts.explicit ?? false,
    created_ms: opts.now,
    dokimos_build: opts.build,
    generation: data.generation,
    pages: data.pages,
    obligations: [...requestObligation(opts), ...entries(data, enumIds)],
    gaps: [
      ...gaps.map((gap) => ({ ...gap, advisory: "mapping" })),
      ...(opts.missingTicket ? [{ text: "Required ticket unavailable." }] : []),
      ...(data.shared_leads ?? []).map((route) => ({
        text: `Advisory lead from a shared dependency on ${route}.`,
        advisory: "lead",
      })),
    ],
  });
  return { plan, enumIds };
}
function routes(item: Item) {
  return new Set([item.page, ...item.also].filter(Boolean));
}
export function compareInventory(plan: Plan, input: unknown, incomplete: boolean) {
  const { plan: current, enumIds } = fromInventory(plan.plan_id, plan.target, input, {
    build: plan.dokimos_build,
    now: plan.created_ms,
  });
  const remaining = new Map(current.obligations.map((row) => [row.id, row]));
  const unchecked = new Set<string>();
  const changed = new Set<string>();
  for (const row of plan.obligations) {
    if (row.origin !== "map") continue;
    const found = remaining.get(row.id);
    remaining.delete(row.id);
    const before = routes(row);
    const after = found ? [...routes(found)] : [];
    if (found && (found.digest !== row.digest || after.some((route) => !before.has(route))))
      changed.add(row.id);
    else if (!found || before.size !== after.length) (incomplete ? unchecked : changed).add(row.id);
  }
  for (const row of plan.obligations)
    if (row.parent && changed.has(row.parent) && !enumIds.has(row.id)) changed.add(row.id);
  const affected = (ids: Set<string>) =>
    plan.cases.filter((c) => c.obligation_ids.some((k) => ids.has(k))).map((c) => c.id);
  return { changed, unchecked, affected, added: [...remaining.keys()], gaps: current.gaps };
}
export function checkPlan(plan: Plan, input: unknown, proof: Proof = () => false) {
  const { changed, affected, added, gaps } = compareInventory(plan, input, false);
  for (const row of plan.obligations)
    if (row.disposition === "automated" && (!row.citation || !proof(row.citation))) changed.add(row.id);
  return { changed: [...changed], stale: affected(changed), added, gaps };
}
