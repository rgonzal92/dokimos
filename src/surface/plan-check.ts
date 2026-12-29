import { compareInventory, type Plan } from "../core/plan/index.ts";
import { fence } from "../core/sanitize.ts";
import { citationStatus } from "../store/plans.ts";
import type { gather } from "./plan-input.ts";

export function freshness(plan: Plan, { data, ticket }: Awaited<ReturnType<typeof gather>>) {
  const incomplete = !ticket || ticket.failed || ticket.partial;
  const { changed, unchecked, added, gaps } = compareInventory(plan, data, !!plan.ticket && incomplete);
  const normalize = (text: string) => text.replace(/\s+/g, " ").trim();
  const current =
    ticket && normalize([ticket.description, ticket.criteria, ticket.comments, ticket.summary].join("\n"));
  const proof = citationStatus(process.cwd());
  for (const o of plan.obligations) {
    if (o.disposition === "automated") {
      const status = o.citation ? proof(o.citation) : "unchecked";
      if (status === "unchecked") unchecked.add(o.id);
      if (status === "changed") changed.add(o.id);
    }
    if (o.origin !== "jira") continue;
    if (incomplete) unchecked.add(o.id);
    else if (!current?.includes(normalize(o.text))) changed.add(o.id);
  }
  const affected = (ids: Set<string>) =>
    plan.cases.filter((c) => c.obligation_ids.some((k) => ids.has(k))).map((c) => c.id);
  return report(plan.plan_id, {
    "Stale Cases": affected(changed),
    Changed: [...changed],
    New: added,
    Unchecked: [...unchecked],
    "Unchecked Cases": affected(unchecked),
    Gaps: gaps.map((g) => g.text),
  });
}
function report(plan: string, groups: Record<string, string[]>) {
  const entries = Object.entries(groups);
  const counts = entries.map(([label, rows]) => `${label} (${rows.length})`).join(" · ");
  const lines = [counts];
  let omitted = false;
  for (const [label, rows] of entries) {
    if (!rows.length) continue;
    const title = label === "Stale Cases" ? `${label} (${rows.length})` : label;
    let line = "";
    for (const row of rows) {
      const next = line ? `${line}, ${row}` : row;
      if (next.length > 850) {
        line += " … (more omitted)";
        omitted = true;
        break;
      }
      line = next;
    }
    lines.push(`${title}: ${line}`);
  }
  if (omitted)
    lines.splice(
      1,
      0,
      `For omitted details compare plans ${plan} --inventory and the saved cases with the current ticket and context --inventory.`,
    );
  if (groups.Unchecked?.length)
    lines.splice(1, 0, "Review unchecked evidence before relying on these cases.");
  return fence(lines.join("\n"));
}
