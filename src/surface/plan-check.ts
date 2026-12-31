import { citation, uniqueClaim } from "../core/jira-claims.ts";
import { compareInventory, type Plan } from "../core/plan/index.ts";
import { approvedClaim } from "../core/report/index.ts";
import { fence } from "../core/sanitize.ts";
import type { Ticket } from "../jira/client.ts";
import { citationStatus } from "../store/plans.ts";
import type { gather } from "./plan-input.ts";
import { ticketSnapshot } from "./report/index.ts";

function jiraStatus(plan: Plan, ticket: Ticket | undefined) {
  const normalize = (text: string) => text.replace(/\s+/g, " ").trim();
  const current = ticket && normalize([ticket.description, ticket.criteria, ticket.summary].join("\n"));
  const snapshot =
    ticket &&
    ticketSnapshot(
      plan.obligations.filter((o) => o.origin === "jira").map((o) => o.text),
      ticket,
    ).snapshot;
  return (o: Plan["obligations"][number]) => {
    if (!ticket || ticket.failed || plan.pasted || !snapshot) return "unchecked";
    const linked = plan.cases.filter(
      (c) => !c.clarification && c.expected === o.text && c.obligation_ids.includes(o.id),
    );
    const sources = [o.source, ...linked.map((c) => c.source)].filter((source) => citation.test(source));
    if (!sources.length) {
      if (ticket.partial) return "unchecked";
      return current?.includes(normalize(o.text)) ? "current" : "changed";
    }
    const claim = uniqueClaim(snapshot, o.text);
    if (claim?.status === "Approved")
      return sources.every((source) => approvedClaim(snapshot, plan.ticket, [o.text], o.text, source))
        ? "current"
        : "changed";
    if (claim || ticket.claims.some((c) => c.expected.includes(o.text))) return "unchecked";
    const sameField = ticket.claims.some(
      (c) =>
        c.status === "Approved" &&
        sources.some((source) => source.startsWith(c.source.slice(0, c.source.lastIndexOf(" ") + 1))),
    );
    return sameField ? "changed" : "unchecked";
  };
}
export function freshness(plan: Plan, { data, ticket, lookupFailed }: Awaited<ReturnType<typeof gather>>) {
  const incomplete = !ticket || ticket.failed || ticket.partial;
  const { changed, unchecked, affected, added, gaps } = compareInventory(
    plan,
    data,
    lookupFailed || (!!plan.ticket && incomplete),
  );
  const jira = jiraStatus(plan, ticket);
  const proof = citationStatus(process.cwd());
  for (const o of plan.obligations) {
    if (o.disposition === "automated") {
      const status = o.citation ? proof(o.citation) : "unchecked";
      if (status === "unchecked") unchecked.add(o.id);
      if (status === "changed") changed.add(o.id);
    }
    if (o.origin !== "jira") continue;
    const status = jira(o);
    if (status === "changed") changed.add(o.id);
    if (status === "unchecked") unchecked.add(o.id);
  }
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
