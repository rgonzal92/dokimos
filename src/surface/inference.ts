import { currentSourceLine, loadConfig } from "../core/config.ts";
import { emptyTicket } from "../core/jira-notice.ts";
import { checkPlan, type Plan } from "../core/plan/index.ts";
import type { Ticket } from "../core/report/index.ts";
import { criteriaConfigured, readTicket } from "../jira/client.ts";
import { citations } from "../store/plans.ts";
import { type Discovery, savedTicket } from "./plan-input.ts";
import { ticketSnapshot } from "./report/index.ts";

type Case = Plan["cases"][number];
type Fresh = NonNullable<ReturnType<typeof savedTicket>>;
function mapped(c: Case, rows: Plan["obligations"], data: Fresh["data"]) {
  const row = rows.find((r) => r.origin === "map");
  if (
    !row ||
    rows.length !== 2 ||
    !row.source ||
    !["rule", "display", "condition", "prerequisite"].includes(row.kind ?? "")
  )
    return;
  const current = data.pages
    .filter((p) => p.route === row.page || row.also.includes(p.route))
    .flatMap((p) => p.obligations)
    .find((r) => r.id === row.id);
  if (
    !current?.source ||
    !row.digest ||
    row.text !== current.text ||
    ![row.page, ...row.also].includes(c.pages[0] ?? "")
  )
    return;
  const claim = c.expected.toLowerCase().replace(/\.$/, "");
  const rule = row.text.toLowerCase(),
    limit = /^(.+) (max|min) (\d+)$/.exec(rule);
  if (limit) {
    if (!current.seeds.some((s) => s.case === limit[2] && s.measure === "value")) return;
    const wording = `at ${limit[2] === "max" ? "most" : "least"} ${limit[3]} ${limit[1]}`;
    if (claim !== rule && claim.replace(/^(choose|select|allow|show) /, "") !== wording) return;
  } else if (rule !== claim) return;
  return `${current.source} · ${row.text} (${row.digest})`;
}
async function line(c: Case, fresh: Fresh) {
  const code = c.code;
  const label = /^(?:display|show) (?:the )?([\w -]+)\.?$/i.exec(c.expected);
  if (
    !code ||
    !label ||
    /\b(no|not|never|hide|hidden|disabled|without|least|most|minimum|maximum)\b/i.test(c.expected)
  )
    return;
  const literal = /^(?:return )?(?:<main>)?<(h[1-6]|p|span|div|label)>([\w -]+)<\/\1>(?:<\/main>)?$/.exec(
    code.text,
  );
  if (literal?.[2]?.toLowerCase() !== label[1]?.toLowerCase()) return;
  const page = fresh.data.pages.find((p) => p.route === c.pages[0]);
  if (!page?.location.startsWith(`${code.file}:`)) return;
  const { ownsLabel } = await import("../codemap/label.ts");
  if (
    currentSourceLine(code, fresh.cfg.repos, (source) =>
      ownsLabel(source, Number(page.location.split(":").at(-1)), code.line),
    )
  )
    return `${code.file}:${code.line} · ${code.text}`;
}
function eligible(c: Case) {
  return (
    c.status === "UNCONFIRMED" &&
    c.infer &&
    !c.protected &&
    !c.api &&
    !c.accessibility &&
    c.pages.length === 1 &&
    c.intent !== "UNCONFIRMED"
  );
}
export async function infer(
  plan: Plan,
  start: { criteria: string[]; gaps: string[] },
  services: Discovery = {},
) {
  if (plan.pasted || !plan.ticket) return emptyTicket(plan.pasted ? "pasted" : "skipped");
  const cfg = loadConfig(undefined, { safe: true });
  const supported = !cfg.jira.strict_confirmation && plan.cases.some(eligible);
  if (!supported && !criteriaConfigured(plan.ticket, cfg.jira)) return emptyTicket("skipped");
  const t = readTicket(plan.ticket, cfg.jira, undefined, { run: services.jira });
  const evidence = ticketSnapshot(start.criteria, t);
  const { snapshot } = evidence;
  if (!snapshot.site) return evidence;
  if (!supported || !plan.cases.some((c) => eligible(c) && Object.hasOwn(t.prose, c.expected)))
    return evidence;
  const fresh = savedTicket(cfg, t, services.run);
  if (!fresh) return evidence;
  await corroborate(plan, start.gaps, fresh, t.prose, snapshot.inferred);
  return evidence;
}
async function corroborate(
  plan: Plan,
  gaps: string[],
  fresh: Fresh,
  prose: Record<string, string>,
  inferred: Ticket["inferred"],
) {
  const review = checkPlan(plan, fresh.data, citations(process.cwd()));
  if (review.changed.length || review.added.length) return;
  let read = 0;
  for (const c of plan.cases.filter(eligible)) {
    if (!Object.hasOwn(prose, c.expected)) continue;
    const rows = plan.obligations.filter((o) => c.obligation_ids.includes(o.id));
    const claims = rows.filter((o) => o.origin === "jira");
    if (claims.length !== 1 || claims[0]?.text !== c.expected) continue;
    const citation = c.code
      ? rows.length === 1 && ++read <= 20 && (await line(c, fresh))
      : mapped(c, rows, fresh.data);
    if (citation) inferred[c.id] = [c.expected, `Ticket + Code · ${prose[c.expected]} · ${citation}`];
  }
  if (read > 20) gaps.push("Gap: checked 20 source lines. Confirm further cases.");
}
