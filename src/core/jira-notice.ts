import type { Plan } from "./plan/index.ts";
import type { Start, Ticket } from "./report/index.ts";

type Failure = "skipped" | "pasted" | "unavailable" | "partial" | "unverifiable";
type Reason = Failure | "no_match" | "conflict" | "citation_changed";
export type Evidence = { snapshot: Ticket; reason?: Failure };
export type JiraNotice = Partial<Record<Reason, string[]>> & { retired?: number };

function unique(ticket: Ticket, expected: string) {
  const claims = ticket.claims.filter((c) => c.expected === expected);
  return claims.length === 1 ? claims[0] : undefined;
}
const citation =
  /^jira https:\/\/[a-z0-9.-]+ [A-Z0-9_-]+ (?:section|customfield_\d+(?:\+section)?) [a-f0-9]{16}$/;
function issue(
  evidence: Evidence,
  criteria: string[],
  id: string,
  prior?: Plan | Ticket | null,
): Reason | undefined {
  const c = prior && "cases" in prior ? prior.cases.find((row) => row.id === id) : undefined;
  if (c && (c.status !== "UNCONFIRMED" || c.rule_confirmed)) return;
  if (evidence.reason) return evidence.reason;
  const [expected] = criteria;
  if (!expected || criteria.length !== 1 || (c && c.expected !== expected)) return "no_match";
  const claim = unique(evidence.snapshot, expected);
  if (!claim) return "no_match";
  if (claim.status === "Conflict") return "conflict";
  const source = prior && "claims" in prior ? unique(prior, expected)?.source : c?.source;
  if (source && citation.test(source) && source !== claim.source) return "citation_changed";
}
export function jiraNotice(
  evidence: Evidence,
  start: Pick<Start, "cases" | "selected" | "ticket">,
  prior?: Plan | Ticket | null,
) {
  if (!start.ticket) return;
  const notice: JiraNotice = {};
  for (const { id, criteria } of start.cases) {
    if (!start.selected.includes(id) || !criteria.length || Object.hasOwn(evidence.snapshot.inferred, id))
      continue;
    const reason = issue(evidence, criteria, id, prior);
    if (reason) {
      notice[reason] ??= [];
      notice[reason].push(id);
    }
  }
  return Object.keys(notice).length ? notice : undefined;
}
