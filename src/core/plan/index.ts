import { isDeepStrictEqual } from "node:util";
import { scanExpectation, scanScope } from "../accessibility.ts";
import { apiExpectation, supportedApi } from "../endpoints.ts";
import { type Case, openingMatches, type Start } from "../report/index.ts";
import { fence, mask, shown, specText } from "../sanitize.ts";
import { digest, type Item, insist, type Plan, type Planned } from "./_model.ts";
import { blocked, publicProof } from "./_save.ts";

export { checkPlan, compareInventory, seed, trialId } from "./_inventory.ts";
export {
  activeFindings,
  type Citation,
  dossier,
  existingTests,
  inventory,
  type Plan,
  publicInventory,
} from "./_model.ts";
export { checked, confirm, type Merges, type PageDiff, update } from "./_save.ts";

type Choice = {
  mode?: "smoke" | "regression" | "comprehensive";
  size?: number;
  command?: "test" | "run";
  named?: string[];
  done?: Set<string>;
  link?: string;
};
function caseDigest(plan: Plan, c: Planned) {
  const { after_runs, edited, rule_confirmed, requested, ...content } = c;
  return digest([
    c.status === "UNCONFIRMED" && rule_confirmed ? { ...content, rule_confirmed } : content,
    plan.obligations
      .filter((o) => c.obligation_ids.includes(o.id))
      .map((o) => [o.id, o.digest, o.text, o.source]),
  ]);
}
function expectation(plan: Plan, c: Planned): NonNullable<Case["expectation"]> {
  const { expected, source, obligation_ids: obligations } = c;
  if (c.clarification) return { origin: "user", expected, source, obligations };
  const linked = plan.obligations.filter((o) => obligations.includes(o.id));
  if (expected === plan.request && linked.some((o) => o.origin === "user" && o.text === expected))
    return { origin: "request", expected, source, obligations };
  if (plan.ticket && !plan.pasted && linked.some((o) => o.origin === "jira" && o.text === expected))
    return { origin: "jira", expected, source, obligations };
  return { origin: "pending", expected, source, obligations };
}
function requirements(plan: Plan, c: Planned, active: boolean) {
  const claims = plan.obligations
    .filter((o) => (o.origin === "jira" || o.origin === "user") && c.obligation_ids.includes(o.id))
    .map((o) => o.text);
  const criteria = claims.length ? claims : c.status === "PLANNED" ? [c.expected] : [];
  return {
    criteria: [...new Set(criteria)],
    ...(active && !blocked(c) && (claims.length || c.clarification)
      ? { expectation: expectation(plan, c) }
      : {}),
  };
}
function forRun(plan: Plan, c: Planned, active = true) {
  return {
    id: c.id,
    intent: c.intent,
    ...requirements(plan, c, active),
    pages: c.pages,
    prerequisites: c.prerequisites,
    transition: c.transition,
    ...(c.retain_screen !== undefined ? { retain_screen: c.retain_screen } : {}),
    protected: c.protected,
    visual: c.visual,
    shared: c.shared,
    dependencies: c.dependencies,
    fix_components: c.fix_components,
    intent_basis: c.intent_basis,
    ...(c.persistence !== undefined ? { persistence: c.persistence } : {}),
    ...(c.persistence_target ? { persistence_target: c.persistence_target } : {}),
    ...(c.persistence_value ? { persistence_value: c.persistence_value } : {}),
    ...(c.expected_http !== undefined ? { expected_http: c.expected_http } : {}),
    ...(c.expected_http_method ? { expected_http_method: c.expected_http_method } : {}),
    ...(c.expected_http_path ? { expected_http_path: c.expected_http_path } : {}),
    ...publicProof(c),
    plan_digest: caseDigest(plan, c),
    blocked: !!blocked(c),
  };
}
export function priorCaseMatch(plan: Plan, run: string, start: Start) {
  const i = plan.run_ids.indexOf(run);
  insist(i >= 0 || start.ticket === plan.ticket, "A run named in --prior-runs tested another ticket.");
  if (start.ticket !== plan.ticket || start.started_ms < plan.created_ms) return;
  const link = i < 0 ? "" : plan.run_links[i];
  if ((i >= 0 && !link) || start.plan_link !== link) return;
  return (actual: Case) => {
    const c = plan.cases.find((c) => c.id === actual.id);
    if (!c || actual.blocked || (i < 0 ? c.edited : c.after_runs > i)) return false;
    return isDeepStrictEqual(JSON.parse(JSON.stringify(actual)), JSON.parse(JSON.stringify(forRun(plan, c))));
  };
}
const lowest = { smoke: "P1", regression: "P2", comprehensive: "P3" };
function choose(plan: Plan, { mode = "regression", size = 0, named, done, command }: Choice) {
  insist(Number.isSafeInteger(size) && size >= 0 && size <= 1000);
  const ticketCases = command === "test" ? scope(plan, done) : undefined;
  if (named) {
    const cases = new Map(plan.cases.map((c) => [c.id, c]));
    const requested = named.map((id) => cases.get(id));
    insist(
      !done &&
        named.length > 0 &&
        new Set(named).size === named.length &&
        requested.every((c) => c !== undefined),
      "Select named, unblocked cases once.",
    );
    for (const c of requested) {
      const reason = blocked(c);
      if (reason) {
        const note = `${shown(c.id)} is BLOCKED: ${specText(mask(reason))}`;
        throw new Error(
          `Resolve this blocker before using --cases. ${fence(note, { maxBytes: 320 }).replaceAll("\n", " ")}`,
        );
      }
    }
    return named;
  }
  if (ticketCases) return ticketCases;
  const eligible = plan.cases.filter((c) => !blocked(c));
  const linked = ticketLinks(plan);
  const required = (c: Planned) => Number(c.required || linked(c));
  const automated = new Set(plan.obligations.filter((o) => o.disposition === "automated").map((o) => o.id));
  const fullyAutomated = (c: Planned) =>
    Number(c.obligation_ids.length > 0 && c.obligation_ids.every((id) => automated.has(id)));
  const all = eligible
    .filter((c) => !done?.has(c.id) && (required(c) || c.priority <= lowest[mode]))
    .sort(
      (a, b) =>
        a.priority.localeCompare(b.priority) ||
        required(b) - required(a) ||
        fullyAutomated(a) - fullyAutomated(b),
    );
  const limit = size || all.length;
  insist(all.length, "No eligible case remains in this mode.");
  return all.slice(0, limit).map((c) => c.id);
}
function ticketClaim(o: Item) {
  return (
    (o.origin === "jira" || o.origin === "user") && !["excluded", "outside_browser"].includes(o.disposition)
  );
}
function ticketLinks(plan: Plan) {
  const claims = new Set(plan.obligations.filter(ticketClaim).map((o) => o.id));
  return (c: Planned) => c.obligation_ids.some((id) => claims.has(id));
}
export function select(plan: Plan, opts: Choice = {}) {
  return completeSelection(prepareSelection(plan, opts));
}
export function completeSelection(start: ReturnType<typeof prepareSelection>, resolved = new Set<string>()) {
  const questions = start.questions
    .filter((q) => q.kind !== "expected" || !resolved.has(q.id))
    .map((q) => q.prompt);
  const { caseNotices, ...rest } = start;
  const gaps = start.gaps.slice();
  const advisories = { ...start.advisories };
  const result = { ...rest, questions, gaps, advisories };
  if (!caseNotices.length) return result;
  const matches = openingMatches(result);
  let duplicate = 0;
  for (const position of caseNotices) {
    const text = gaps[position - 1];
    if (!text || matches(text) === 1) continue;
    delete advisories[`g${position}`];
    let note: string;
    do note = `${text} (duplicate notice ${++duplicate})`;
    while (matches(note));
    gaps[position - 1] = note;
  }
  return result;
}
export function prepareSelection(plan: Plan, opts: Choice) {
  insist(plan.final, "Finalize this plan before starting a run.");
  const selected = choose(plan, opts);
  const cases = plan.cases
    .filter((c) => opts.command !== "test" || selected.includes(c.id))
    .map((c) => forRun(plan, c, selected.includes(c.id)));
  const claims = opts.command === "test" ? plan.obligations.filter(ticketClaim) : [];
  return {
    kind: "start",
    command: opts.command ?? "run",
    ticket: plan.ticket,
    ...(plan.request ? { request: plan.request } : {}),
    selected,
    cases,
    plan_link: opts.link ?? "",
    ...notices(plan, selected, opts),
    criteria: [...new Set([...claims.map((o) => o.text), ...cases.flatMap((c) => c.criteria)])],
    pages: [
      ...new Set([
        ...claims.flatMap((o) => [o.page, ...o.also]).filter(Boolean),
        ...cases.flatMap((c) => c.pages),
      ]),
    ],
  };
}
export function render(plan: Plan) {
  const out = [
    `# Test Plan · ${plan.plan_id}`,
    "",
    `${plan.request ? `Request: ${plan.request}` : plan.target} · ${plan.final ? "Final" : "Draft"}`,
    "",
    "## Affected Views",
  ];
  for (const page of plan.pages)
    out.push(`- ${page.route} ${page.component} ${page.views.join(", ")} ${page.reason}`.trim());
  out.push("", "## Cases");
  for (const c of plan.cases) {
    out.push(
      "",
      `### ${c.id} · ${c.priority} · ${c.status} · ${c.intent}${c.required ? " · Required" : ""}`,
      `Pages ${c.pages.join(", ")}`,
    );
    for (const field of ["prerequisites", "steps", "expected", "source", "proof", "reason"] as const)
      if (c[field].length) out.push("", `**${field}** ${String(c[field])}`);
    for (const { kind, label, reason } of proofs(c))
      out.push("", `**${proofTitle[kind]}** \`${label}\`${reason ?? ""}`);
  }
  sections(plan, out);
  return `${mask(out.join("\n"))}\n`;
}
function sections(plan: Plan, out: string[]) {
  if (plan.obligations.some((o) => o.origin !== "map")) out.push("", "## Requirements");
  for (const o of plan.obligations.filter((o) => o.origin !== "map"))
    out.push(`- ${o.id} [${o.disposition}] ${o.text} ${o.source} ${o.reason}`.trim());

  out.push(
    "",
    "## Exclusions",
    ...plan.obligations
      .filter((o) => ["excluded", "outside_browser"].includes(o.disposition))
      .map((o) => `- ${o.id} ${o.reason}`),
    "",
    "## Gaps",
    ...plan.gaps.map((g) => `- ${g.text}`),
    "",
    "## Notes",
    ...plan.notes,
    "",
    "## Linked runs",
    ...plan.run_ids,
  );
}
export function describe(plan: Plan) {
  const totals = new Map<string, number>();
  for (const row of plan.obligations) totals.set(row.disposition, (totals.get(row.disposition) ?? 0) + 1);
  const rows = plan.obligations.map((o) => `${o.id} ${o.text} [${o.disposition}]`);
  return `${plan.obligations.length} Obligations: ${Array.from(totals, ([k, n]) => `${k} ${n}`).join(", ")}\n${fence(rows.join("\n"), { maxLines: 100 })}`;
}

function scope(plan: Plan, done?: Set<string>) {
  insist(!done && (plan.ticket || plan.request), "Use a ticket or request for verification.");
  const linked = ticketLinks(plan);
  insist(
    plan.cases.some(linked) ||
      (plan.ticket &&
        !plan.obligations.some(ticketClaim) &&
        plan.cases.some((c) => !c.obligation_ids.length && c.status === "PLANNED" && !blocked(c))),
    plan.request ? "Include at least one request claim." : "Include at least one ticket claim.",
  );
  const required = plan.cases.filter((c) => c.required || c.requested || linked(c));
  return (required.length ? required : plan.cases.filter((c) => c.status === "PLANNED")).map((c) => c.id);
}

function notices(plan: Plan, selected: string[], opts: Choice) {
  const gaps = plan.gaps.map((g) => g.text);
  const advisories: Record<string, string> = {};
  plan.gaps.forEach((g, i) => {
    if (g.advisory) advisories[`g${i + 1}`] = g.advisory;
  });
  const lead = (text: string) => {
    advisories[`g${gaps.push(text)}`] = "lead";
  };
  const exclusions = [],
    outside_browser = [];
  const linked = new Set(plan.cases.flatMap((c) => c.obligation_ids));
  let pending = 0;
  for (const o of plan.obligations) {
    const note = `${o.id} ${o.text} (${o.disposition}) ${o.reason}`.trim();
    if (o.disposition === "excluded") exclusions.push(note);
    else if (o.disposition === "outside_browser") {
      if (o.origin === "user" || o.origin === "jira") outside_browser.push(note);
      else lead(note);
    } else if (o.disposition === "partial") gaps.push(note);
    else if (!linked.has(o.id) && !["covered", "automated"].includes(o.disposition)) {
      if (o.origin === "map") pending++;
      else if (opts.command === "test" && o.origin === "ai" && o.disposition !== "blocked") lead(note);
      else gaps.push(note);
    }
  }
  if (pending) lead(`Source Map rules and suggested values without a case: ${pending}.`);
  const caseNotices: number[] = [];
  const questions = prompts(plan, selected, opts, lead, (text) => {
    const position = gaps.push(text);
    if (opts.named || opts.command === "test") caseNotices.push(position);
    if (opts.named && opts.command !== "test") advisories[`g${position}`] = "lead";
  });
  return { exclusions, outside_browser, questions, advisories, gaps, caseNotices };
}
const proofTitle = { required: "Required proof", advisory: "Advisory", blocked: "BLOCKED" };
function proofs(c: Planned) {
  const { api, accessibility } = publicProof(c);
  const checks: { kind: keyof typeof proofTitle; label: string; reason?: string }[] = [];
  if (c.api && !api) checks.push({ kind: "blocked", label: "API [withheld]" });
  else if (api) {
    const label = apiExpectation(api);
    if (supportedApi(api)) checks.push({ kind: "required", label });
    else
      checks.push({
        kind: "blocked",
        label,
        reason: ` requires ${api.requires}. Only 2xx status checks are supported.`,
      });
  }
  if (c.accessibility && !accessibility) checks.push({ kind: "blocked", label: "Accessibility [withheld]" });
  else if (accessibility) {
    if (accessibility.required) checks.push({ kind: "required", label: scanExpectation(accessibility) });
    else checks.push({ kind: "advisory", label: `Accessibility scan in ${scanScope(accessibility)}` });
  }
  return checks;
}
function prompts(
  plan: Plan,
  selected: string[],
  opts: Choice,
  lead: (s: string) => void,
  notice: (s: string) => void,
) {
  const result: { id: string; kind: "intent" | "expected" | "proof"; prompt: string }[] = [];
  const linked = ticketLinks(plan);
  for (const c of plan.cases) {
    if (!selected.includes(c.id)) {
      if (opts.command === "test" && (c.required || linked(c))) notice(`${c.id} verification outstanding`);
      else if (opts.command === "test") lead(`${c.id} Candidate Rule: ${c.expected} (basis: ${c.source})`);
      else if (!opts.done?.has(c.id))
        notice(`${c.id} deferred: ${blocked(c) || "outside the selected batch"}`);
      continue;
    }
    const reason = blocked(c);
    if (opts.command === "test" && reason) notice(`${c.id} is BLOCKED: ${reason}`);
    if (c.intent === "UNCONFIRMED")
      result.push({ id: c.id, kind: "intent", prompt: `Confirm the intent for ${c.id}` });
    if (!c.clarification && !reason && expectation(plan, c).origin !== "request")
      result.push({ id: c.id, kind: "expected", prompt: `Confirm the expected result for ${c.id}` });
  }
  return result;
}
