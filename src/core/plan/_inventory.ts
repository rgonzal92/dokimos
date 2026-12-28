import * as v from "valibot";
import { checked, digest, type Item, inventory, type Plan, type Proof } from "./_model.ts";

type Inventory = v.InferOutput<typeof inventory>;
type Options = {
  build: string;
  now: number;
  ticket?: string;
  base?: string;
  pasted?: boolean;
  goal?: Plan["default_goal"];
  explicit?: boolean;
};
function entries(data: Inventory) {
  const result = [];
  for (const page of [...data.pages, { route: "", obligations: data.general }]) {
    for (const fact of page.obligations) {
      const { seeds, ...item } = fact;
      const row = { ...item, page: page.route, origin: "map" };
      result.push(row);
      for (const seed of seeds) {
        const { value, measure } = seed;
        const name = seed.case.length <= 80 ? seed.case : digest(seed.case).slice(0, 12);
        const comparison = fact.text.replace(/-?\d+(?:\.\d+)?/g, "~");
        const meaning =
          seed.case === `valid:${value}`
            ? [value]
            : measure
              ? [value, measure, comparison]
              : [fact.digest, value];
        result.push({
          ...row,
          id: `${fact.id}:${name}`,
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
  const data = v.parse(inventory, input);
  const gaps = data.gaps.map((text) => ({ text }));
  for (const [key, value] of Object.entries(data.omitted)) {
    const count = typeof value === "number" ? value : Object.values(value).reduce((n, m) => n + m, 0);
    if (count) gaps.push({ text: `Not in this plan: ${count} ${key} omitted from the inventory.` });
  }
  return checked({
    schema_version: 1,
    plan_id: name,
    target,
    ticket: opts.ticket ?? "",
    base: opts.base ?? "",
    pasted: opts.pasted ?? false,
    default_goal: opts.goal,
    explicit_goal: opts.explicit ?? false,
    created_ms: opts.now,
    dokimos_build: opts.build,
    generation: data.generation,
    pages: data.pages,
    obligations: entries(data),
    gaps,
  });
}
function routes(item: Item) {
  return [...new Set([item.page, ...item.also].filter(Boolean))].sort();
}
export function checkPlan(plan: Plan, input: unknown, proof: Proof = () => false) {
  const current = seed(plan.plan_id, plan.target, input, { build: plan.dokimos_build, now: plan.created_ms });
  const remaining = new Map(current.obligations.map((row) => [row.id, row]));
  const changed = new Set<string>();
  for (const row of plan.obligations) {
    if (row.citation && !proof(row.citation)) changed.add(row.id);
    if (row.origin !== "map") continue;
    const found = remaining.get(row.id);
    remaining.delete(row.id);
    if (!found || found.digest !== row.digest || digest(routes(row)) !== digest(routes(found)))
      changed.add(row.id);
  }
  const stale = plan.cases.filter((c) => c.obligation_ids.some((k) => changed.has(k))).map((c) => c.id);
  return { changed: [...changed], stale, added: [...remaining.keys()], gaps: current.gaps };
}
