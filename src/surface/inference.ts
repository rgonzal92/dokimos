import { currentSourceLine, loadConfig } from "../core/config.ts";
import { type Plan, seed } from "../core/plan/index.ts";
import type { Ticket } from "../core/report/index.ts";
import { criteriaConfigured, readTicket } from "../jira/client.ts";
import { savedTicket } from "./plan-input.ts";

type Case = Plan["cases"][number];
type Fresh = NonNullable<ReturnType<typeof savedTicket>>;
function mapped(c: Case, rows: Plan["obligations"], now: Plan, data: Fresh["data"]) {
  const row = rows.find((r) => r.origin === "map");
  if (
    !row ||
    rows.length !== 2 ||
    !row.source ||
    !["rule", "display", "condition", "prerequisite"].includes(row.kind ?? "")
  )
    return;
  const current = now.obligations.find((r) => r.id === row.id);
  if (
    !current ||
    !row.digest ||
    row.digest !== current.digest ||
    row.text !== current.text ||
    c.pages[0] !== current.page
  )
    return;
  const claim = c.expected.toLowerCase().replace(/\.$/, "");
  const rule = row.text.toLowerCase(),
    limit = /^(.+) (max|min) (\d+)$/.exec(rule);
  if (limit) {
    const seeds = data.pages.flatMap((p) => p.obligations).find((o) => o.id === row.id)?.seeds;
    if (!seeds?.some((s) => s.case === limit[2] && s.measure === "value")) return;
    const wording = `at ${limit[2] === "max" ? "most" : "least"} ${limit[3]} ${limit[1]}`;
    if (claim !== rule && claim.replace(/^(choose|select|allow|show) /, "") !== wording) return;
  } else if (rule !== claim) return;
  return `${row.source} · ${row.text} (${row.digest})`;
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
export async function infer(plan: Plan, start: { criteria: string[]; gaps: string[]; questions: string[] }) {
  const inferred: Ticket["inferred"] = {};
  const empty: Ticket = { site: "", inferred, claims: [] };
  if (plan.pasted || !plan.ticket) return { inferred, snapshot: empty };
  const cfg = loadConfig(undefined, { safe: true });
  const supported = !cfg.jira.strict_confirmation && plan.cases.some(eligible);
  if (!supported && !criteriaConfigured(plan.ticket, cfg.jira)) return { inferred, snapshot: empty };
  const t = readTicket(plan.ticket, cfg.jira);
  if (t.partial || t.failed || !t.site) return { inferred, snapshot: empty };
  const snapshot = {
    site: t.site,
    inferred,
    claims: t.claims.filter((c) => c.status !== "Lead" && start.criteria.includes(c.expected)),
  };
  if (!supported || !plan.cases.some((c) => eligible(c) && Object.hasOwn(t.prose, c.expected)))
    return { inferred, snapshot };
  const fresh = savedTicket(cfg, t);
  if (!fresh) return { inferred, snapshot };
  await corroborate(plan, start.gaps, fresh, t.prose, inferred);
  start.questions = start.questions.filter((q) => !Object.hasOwn(inferred, q.split(" ").at(-1) ?? ""));
  return { inferred, snapshot };
}
async function corroborate(
  plan: Plan,
  gaps: string[],
  fresh: Fresh,
  prose: Record<string, string>,
  inferred: Ticket["inferred"],
) {
  const today = seed(plan.plan_id, plan.target, fresh.data, { now: Date.now(), build: plan.dokimos_build });
  let read = 0;
  for (const c of plan.cases.filter(eligible)) {
    if (!Object.hasOwn(prose, c.expected)) continue;
    const rows = plan.obligations.filter((o) => c.obligation_ids.includes(o.id));
    const claims = rows.filter((o) => o.origin === "jira");
    if (claims.length !== 1 || claims[0]?.text !== c.expected) continue;
    const citation = c.code
      ? rows.length === 1 && ++read <= 20 && (await line(c, fresh))
      : mapped(c, rows, today, fresh.data);
    if (citation) inferred[c.id] = [c.expected, `Ticket + Code · ${prose[c.expected]} · ${citation}`];
  }
  if (read > 20) gaps.push("Gap: checked 20 source lines. Confirm further cases.");
}
