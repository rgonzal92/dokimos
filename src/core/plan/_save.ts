import type * as v from "valibot";
import { publicScanScope } from "../accessibility.ts";
import { passiveApiPath, publicApi, supportedApi } from "../api.ts";
import { pageRoute } from "../endpoints.ts";
import {
  answers,
  clean,
  digest,
  edit,
  type Item,
  insist,
  type Plan,
  type Planned,
  type Proof,
  checked as parse,
} from "./_model.ts";

export function checked(value: unknown) {
  const plan = parse(value);
  let reconsider = false;
  for (const c of plan.cases) {
    if (c.required === false) c.required = undefined;
    if (c.status === "PLANNED" && (!c.rule_confirmed || c.intent === "UNCONFIRMED")) {
      c.requested = true;
      c.status = "UNCONFIRMED";
      reconsider = true;
    }
  }
  if (reconsider) settle(plan, clean(edit, {}));
  return plan;
}

type Edits = v.InferOutput<typeof edit>;
export function publicProof({ api, accessibility }: Planned) {
  return {
    api: api && (!publicApi(api) || !passiveApiPath(api.path)) ? undefined : api,
    accessibility: accessibility && !publicScanScope(accessibility) ? undefined : accessibility,
  };
}
export function blocked(c: Planned) {
  if (c.status === "BLOCKED") return c.reason || "Blocked";
  if (!c.steps.trim() || !c.source.trim() || !c.expected.trim())
    return "Add steps, source and expected result.";
  const { api, accessibility } = publicProof(c);
  if (c.api && (!api || !supportedApi(api))) return "Unsupported API proof.";
  if (c.accessibility && !accessibility) return "Unsupported accessibility scope.";
  return "";
}
function confirmed(item: Edits["cases"][number], known?: Planned) {
  const planned = item.status === "PLANNED";
  if (!known) return planned;
  const sameRule = known.expected === item.expected && known.source === item.source;
  insist(
    item.intent === "UNCONFIRMED" || known.intent === item.intent,
    "Save a changed intent as UNCONFIRMED and use plans confirm.",
  );
  if (planned)
    insist(
      known.status === "PLANNED" && sameRule && known.intent_basis === item.intent_basis,
      "Save a changed case as UNCONFIRMED and use plans confirm.",
    );
  return (
    planned ||
    (item.status === "UNCONFIRMED" && sameRule && known.rule_confirmed && item.intent === "UNCONFIRMED")
  );
}
function linkCases(plan: Plan, changes: Edits, rows: Map<string, Item>) {
  const cases = new Map(plan.cases.map((c) => [c.id, c]));
  insist(new Set(changes.cases.map((c) => c.id)).size === changes.cases.length);
  for (const item of changes.cases) {
    insist(
      item.obligation_ids.every((id) => rows.has(id)) &&
        item.fix_components.every((id) => item.dependencies.includes(id)),
    );
    insist(item.status !== "BLOCKED" || item.reason.trim(), "Give the reason this case is blocked.");
    const known = cases.get(item.id);
    if (known && item.intent === known.intent && !item.intent_basis) item.intent_basis = known.intent_basis;
    if (plan.default_goal && !item.intent_basis) {
      insist(
        item.intent === plan.default_goal[0] || item.intent === "UNCONFIRMED",
        "Give the reason for a different intent.",
      );
      item.intent_basis = plan.default_goal[1];
    }
    const c = {
      ...item,
      required: (item.required ?? known?.required) || undefined,
      rule_confirmed: confirmed(item, known),
      requested:
        item.status === "UNCONFIRMED" && !!known && (known.requested || known.status !== "UNCONFIRMED"),
      deferred: "",
      after_runs: plan.run_ids.length,
      edited: plan.final || !!known?.edited,
    };
    if (known && digest({ ...c, after_runs: known.after_runs, edited: known.edited }) === digest(known))
      continue;
    if (c.status === "PLANNED") checkPages(c, rows);
    if (c.status === "PLANNED")
      insist(!blocked(c) && c.intent !== "UNCONFIRMED", blocked(c) || "Confirm the case intent.");
    cases.set(c.id, c);
  }
  return cases.values();
}
export type Merges = { discarded: string; retained: string }[];
function merge(cases: Iterable<Planned>, merges?: Merges) {
  const unique = new Map<string, Planned>();
  for (const c of cases) {
    const { id, obligation_ids, after_runs, edited, ...key } = c;
    const match = digest(key);
    const prior = unique.get(match);
    if (!prior) unique.set(match, c);
    else {
      prior.obligation_ids = [...new Set([...prior.obligation_ids, ...obligation_ids])];
      prior.after_runs = Math.max(prior.after_runs, after_runs);
      prior.edited ||= edited;
      merges?.push({ discarded: id, retained: prior.id });
    }
  }
  return [...unique.values()];
}
const pageWarning = "Some Pages remain unchecked.";
function decide(row: Item, r: Edits["dispositions"][number], cases: Planned[]) {
  const { ids, ...fields } = r;
  const { disposition: d, citation } = fields;
  insist(
    d !== "unknown" && (d === "covered" || d === "automated" || r.reason.trim()),
    "Name the disposition and its reason.",
  );
  if (d !== "automated") {
    insist(!citation);
    insist(
      d === "partial" ? cases.length : d === "covered" ? row.disposition === "covered" : !cases.length,
      "A linked case decides coverage.",
    );
  }
  insist((d === "outside_browser") === !!r.outside);
  Object.assign(row, fields, { citation });
  row.manual_partial = d === "partial" && r.reason === pageWarning ? true : undefined;
}
function verify(row: Item, proof: Proof) {
  const { citation } = row;
  const page = citation && pageRoute(citation.page);
  insist(
    citation?.check.trim() &&
      [row.page, ...row.also].some((p) => p && pageRoute(p) === page) &&
      proof(citation),
    "Check the exact current test, assertion, Page and revision. Revise the decision before retrying.",
  );
}
function casesByObligation(cases: Planned[]) {
  const links = new Map<string, Planned[]>();
  for (const c of cases)
    for (const id of new Set(c.obligation_ids)) {
      const linked = links.get(id);
      if (linked) linked.push(c);
      else links.set(id, [c]);
    }
  return links;
}
function applyRest(rows: Item[], rest: Edits["rest"], links: Map<string, Planned[]>, prior?: Set<string>) {
  if (!rest.length) return;
  const swept = new Map<string, Pick<Item, "disposition" | "reason">>();
  for (const row of rows) {
    if (row.disposition !== "unknown" || row.origin !== "map") continue;
    const sweep = rest.find(
      (s) =>
        (!s.kinds.length || s.kinds.includes(row.kind ?? "")) &&
        (!s.pages.length || [row.page, ...row.also].some((p) => s.pages.includes(p))),
    );
    if (!sweep) continue;
    const decision = { disposition: sweep.disposition, reason: sweep.reason };
    Object.assign(row, decision);
    if (!row.parent && sweep.disposition !== "needs_confirmation") swept.set(row.id, decision);
  }
  for (const row of rows) {
    const decision = swept.get(row.parent);
    if (
      decision &&
      row.origin === "map" &&
      row.disposition === "needs_confirmation" &&
      !row.reason &&
      !links.has(row.id) &&
      !prior?.has(row.id)
    )
      Object.assign(row, decision);
  }
}

function defaultCandidates(rows: Item[], prior?: Set<string>) {
  for (const row of rows) {
    if (row.disposition !== "unknown" || row.origin !== "map" || prior?.has(row.id)) continue;
    row.disposition = "uncovered";
    row.reason = "Unreviewed map candidate";
  }
}

function settle(plan: Plan, changes: Edits, proof?: Proof, prior?: Set<string>) {
  const decisions = new Map<string, Edits["dispositions"][number]>();
  for (const d of changes.dispositions)
    for (const id of d.ids) {
      insist(!decisions.has(id));
      decisions.set(id, d);
    }
  const links = casesByObligation(plan.cases);
  for (const row of plan.obligations) {
    const linked = links.get(row.id) ?? [];
    const d = decisions.get(row.id);
    coverage(row, linked, d?.disposition === "covered", prior?.has(row.id));
    if (d) decide(row, d, linked);
    if (row.disposition !== "automated") row.citation = undefined;
    else if (proof && (d || plan.final)) verify(row, proof);
    decisions.delete(row.id);
  }
  applyRest(plan.obligations, changes.rest, links, prior);
  if (plan.final) defaultCandidates(plan.obligations, prior);
  insist(!decisions.size);
  const open = plan.obligations.filter((o) => o.disposition === "unknown");
  insist(
    !plan.final || !open.length,
    `Unknown obligations: ${open
      .slice(0, 10)
      .map((o) => o.id)
      .join(", ")}`,
  );
}
export function update(original: Plan, input: unknown, proof: Proof = () => false, merges?: Merges) {
  const changes = clean(edit, input),
    plan = structuredClone(original);
  const rows = new Map(plan.obligations.map((o) => [o.id, o]));
  for (const item of changes.obligations) {
    const prior = rows.get(item.id);
    insist(
      !prior || (prior.origin === item.origin && prior.text === item.text && prior.page === item.page),
      "Use a new ID for a different obligation.",
    );
    if (!prior)
      rows.set(item.id, {
        ...item,
        disposition: "unknown",
        digest: digest(item),
        also: [],
        parent: "",
        reason: "",
        outside: "",
        kept_for_confirmation: false,
      });
  }
  plan.obligations = [...rows.values()];
  plan.cases = merge(linkCases(plan, changes, rows), merges);
  plan.gaps.push(...changes.gaps);
  plan.notes = [...new Set([...plan.notes, ...changes.notes])];
  plan.final = changes.final;
  settle(plan, changes, proof, new Set(original.cases.flatMap((c) => c.obligation_ids)));
  return checked(plan);
}
export function confirm(original: Plan, input: unknown, merges?: Merges, proof: Proof = () => false) {
  const edits = clean(answers, input),
    plan = structuredClone(original);
  const rows = new Map(plan.obligations.map((o) => [o.id, o]));
  for (const answer of edits) {
    const c = plan.cases.find((c) => c.id === answer.id);
    insist(c?.status === "UNCONFIRMED", "Confirm an unconfirmed case once.");
    insist(
      answer.intent !== "UNCONFIRMED" && (answer.intent || answer.expected.trim()),
      "Supply an intent or an expected result.",
    );
    if (answer.intent) {
      c.intent = answer.intent;
      c.intent_basis = answer.source;
    }
    if (answer.expected.trim()) {
      c.expected = answer.expected;
      c.source = answer.source;
      c.rule_confirmed = true;
    }
    c.after_runs = plan.run_ids.length;
    c.edited = true;
    c.infer = false;
    if (c.intent === "UNCONFIRMED" || !c.rule_confirmed) continue;
    insist(!blocked(c), blocked(c));
    checkPages(c, rows);
    c.status = "PLANNED";
    c.requested = false;
  }
  plan.cases = merge(plan.cases, merges);
  settle(plan, clean(edit, {}), proof);
  return checked(plan);
}

function coverage(row: Item, linked: Planned[], release: boolean, wasLinked?: boolean) {
  if (linked.length && (release || row.disposition !== "automated")) {
    row.outside = "";
    if (!release && row.disposition === "partial" && (row.manual_partial || row.reason !== pageWarning))
      return;
    const ready = linked.filter((c) => c.status === "PLANNED" && !blocked(c));
    const pages = new Set(ready.flatMap((c) => c.pages.map(pageRoute)));
    const checked = ready.length > 0;
    const complete = [row.page, ...row.also].every((p) => !p || pages.has(pageRoute(p)));
    row.disposition = checked
      ? complete
        ? "covered"
        : "partial"
      : linked.some((c) => c.status === "UNCONFIRMED")
        ? "needs_confirmation"
        : "blocked";
    row.reason = !complete && checked ? pageWarning : "";
  } else if (
    !linked.length &&
    (["covered", "partial"].includes(row.disposition) ||
      (wasLinked && ["blocked", "needs_confirmation"].includes(row.disposition)))
  ) {
    row.disposition = "unknown";
    row.reason = "";
    row.outside = "";
    row.manual_partial = undefined;
  }
}

function checkPages(c: Planned, rows: Map<string, Item>) {
  for (const key of c.obligation_ids) {
    const row = rows.get(key);
    if (row?.page)
      insist(
        [row.page, ...row.also].some((route) => c.pages.map(pageRoute).includes(pageRoute(route))),
        "Use a Page linked to this obligation.",
      );
  }
}
