import type * as v from "valibot";
import { publicScanScope } from "../accessibility.ts";
import {
  canonicalPageRoute,
  pageRoute,
  passiveApiPath,
  publicApi,
  type RouteMapping,
  supportedApi,
} from "../endpoints.ts";
import { exactParts } from "../models.ts";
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
    const legacy = c.rule_confirmed === undefined;
    c.rule_confirmed = !!c.clarification;
    if (c.status === "PLANNED" && (legacy || c.intent === "UNCONFIRMED")) {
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
  if (c.persistence && (!c.persistence_target?.trim() || !c.persistence_value?.trim()))
    return "Supply the persistence field and expected value.";
  const { api, accessibility } = publicProof(c);
  if (c.api && (!api || !supportedApi(api))) return "Unsupported API proof.";
  if (c.accessibility && !accessibility) return "Unsupported accessibility scope.";
  return "";
}
function checkCaseLinks(item: Edits["cases"][number], rows: Map<string, Item>) {
  insist(
    item.obligation_ids.every((id) => rows.has(id)),
    "Unknown obligation ID in cases.obligation_ids.",
  );
  insist(
    item.fix_components.every((id) => item.dependencies.includes(id)),
    "Each cases.fix_components entry must be listed in dependencies.",
  );
  insist(item.status !== "BLOCKED" || item.reason.trim(), "Give the reason this case is blocked.");
}
export type PageDiff = { id: string; before: string[]; after: string[] };
export type SaveOptions = {
  frameRoutes?: readonly RouteMapping[];
  warnings?: string[];
  pageDiffs?: PageDiff[];
};
function normalizePages(pages: string[], frameRoutes: readonly RouteMapping[], warnings?: string[]) {
  const out: string[] = [];
  for (const raw of pages) {
    const { route, mapped, unmappedModule } = canonicalPageRoute(raw, frameRoutes);
    const chosen = mapped ? route : raw;
    if (unmappedModule && warnings) {
      const note = `Warning: Page ${raw} is a module route in map.frame_routes with no shell route mapping.`;
      if (!warnings.includes(note)) warnings.push(note);
    }
    if (chosen && !out.includes(chosen)) out.push(chosen);
  }
  return out;
}
function rebindObligationPages(rows: Map<string, Item>, c: Planned, before: string[], after: string[]) {
  const oldSet = new Set(before.map(pageRoute));
  const newSet = new Set(after.map(pageRoute));
  for (const key of c.obligation_ids) {
    const row = rows.get(key);
    if (!row?.page) continue;
    if (oldSet.has(pageRoute(row.page)) && !newSet.has(pageRoute(row.page))) row.page = after[0] ?? row.page;
    row.also = row.also
      .map((p) => (oldSet.has(pageRoute(p)) && !newSet.has(pageRoute(p)) ? (after[0] ?? p) : p))
      .filter((p, i, arr) => p && pageRoute(p) !== pageRoute(row.page) && arr.indexOf(p) === i);
  }
}
function requirementLinks(item: Edits["cases"][number], rows: Map<string, Item>, pages: string[]) {
  if (item.obligation_ids.length) return item.obligation_ids;
  return Array.from(rows.values())
    .filter(
      (row) =>
        (row.origin === "jira" || row.origin === "user") &&
        row.text === item.expected &&
        (!row.page || [row.page, ...row.also].some((page) => pages.includes(page))),
    )
    .map((row) => row.id);
}
function keepsAnswer(item: Edits["cases"][number], known?: Planned) {
  return (
    !!known?.clarification &&
    known.expected === item.expected &&
    known.source === item.source &&
    digest([known.obligation_ids, known.api, known.accessibility]) ===
      digest([item.obligation_ids, item.api, item.accessibility])
  );
}
function linkCases(plan: Plan, changes: Edits, rows: Map<string, Item>, opts?: SaveOptions) {
  const frameRoutes = opts?.frameRoutes ?? [];
  const cases = new Map(plan.cases.map((c) => [c.id, c]));
  insist(
    new Set(changes.cases.map((c) => c.id)).size === changes.cases.length,
    "Duplicate case ID in cases.",
  );
  for (const item of changes.cases) {
    checkCaseLinks(item, rows);
    const pages = normalizePages(item.pages, frameRoutes, opts?.warnings);
    const known = cases.get(item.id);
    const intent = item.intent ?? known?.intent ?? plan.default_goal?.[0] ?? "CHECK BEHAVIOR";
    if (!item.intent_basis) {
      if (known && intent === known.intent) item.intent_basis = known.intent_basis;
      else if (intent === plan.default_goal?.[0]) item.intent_basis = plan.default_goal[1];
    }
    const confirmed = keepsAnswer(item, known);
    const c = {
      ...item,
      intent,
      pages,
      obligation_ids: requirementLinks(item, rows, pages),
      required: (item.required ?? known?.required) || undefined,
      rule_confirmed: confirmed,
      ...(confirmed ? { clarification: true as const } : {}),
      requested:
        item.status === "UNCONFIRMED" && !!known && (known.requested || known.status !== "UNCONFIRMED"),
      after_runs: plan.run_ids.length,
      edited: plan.final || !!known?.edited,
    };
    if (known && digest({ ...c, after_runs: known.after_runs, edited: known.edited }) === digest(known))
      continue;
    if (c.status === "PLANNED") checkPages(c, rows, frameRoutes);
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
    const { id, obligation_ids, after_runs, edited, clarification, ...key } = c;
    const match = digest([key, clarification]);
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
  insist(d !== "unknown", "Invalid field dispositions.disposition: cannot set unknown.");
  insist(
    d === "covered" || d === "automated" || r.reason.trim(),
    `Missing dispositions.reason for ${d} disposition.`,
  );
  if (d !== "automated") {
    insist(!citation, "Invalid field dispositions.citation: only valid with automated disposition.");
    insist(
      d === "partial" ? cases.length : d === "covered" ? row.disposition === "covered" : !cases.length,
      "A linked case decides coverage.",
    );
  }
  insist(
    (d === "outside_browser") === !!r.outside,
    r.outside
      ? "Invalid field dispositions.outside: only valid with outside_browser."
      : "Missing dispositions.outside for outside_browser.",
  );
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
function defaultUncovered(rows: Item[]) {
  for (const row of rows) {
    if (row.disposition !== "unknown") continue;
    row.disposition = "uncovered";
    row.reason =
      row.origin === "map" ? "Unreviewed map candidate" : "No planned case covers this requirement";
  }
}

function settle(plan: Plan, changes: Edits, proof?: Proof, prior?: Set<string>) {
  const decisions = new Map<string, Edits["dispositions"][number]>();
  for (const d of changes.dispositions)
    for (const id of d.ids) {
      insist(!decisions.has(id), "Duplicate obligation ID in dispositions.ids.");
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
  if (plan.final) defaultUncovered(plan.obligations);
  insist(!decisions.size, "Unknown obligation ID in dispositions.ids.");
}
function splitRequest(plan: Plan, parts: string[]) {
  const row = plan.obligations.find((o) => o.id === "REQ1" && o.origin === "user");
  if (plan.request_parts && digest(plan.request_parts) === digest(parts)) return;
  insist(
    row &&
      row.text === plan.request &&
      !plan.cases.length &&
      !plan.run_ids.length &&
      !plan.request_parts &&
      exactParts(plan.request, parts),
    "Supply distinct, complete request excerpts in order before adding cases.",
  );
  plan.request_parts = parts;
  plan.obligations = plan.obligations.flatMap((o) =>
    o !== row
      ? [o]
      : parts.map((text, i) => ({ ...row, id: `REQ1.${i + 1}`, text, digest: digest(["user", text]) })),
  );
  insist(
    new Set(plan.obligations.map((o) => o.id)).size === plan.obligations.length,
    "Request ID already used.",
  );
}
export function update(
  original: Plan,
  input: unknown,
  proof: Proof = () => false,
  merges?: Merges,
  opts?: SaveOptions,
) {
  const changes = clean(edit, Array.isArray(input) ? { cases: input, final: true } : input),
    plan = structuredClone(original),
    frameRoutes = opts?.frameRoutes ?? [];
  if (changes.request_parts) splitRequest(plan, changes.request_parts);
  const rows = new Map(plan.obligations.map((o) => [o.id, o]));
  for (const item of changes.obligations) {
    const mapped = item.page ? canonicalPageRoute(item.page, frameRoutes) : undefined;
    const page = mapped?.mapped ? mapped.route : item.page;
    const normalized = { ...item, page };
    const prior = rows.get(item.id);
    insist(
      !prior || (prior.origin === item.origin && prior.text === item.text),
      "Use a new ID for a different obligation.",
    );
    if (prior) prior.page = page;
    else
      rows.set(item.id, {
        ...normalized,
        disposition: "unknown",
        digest: digest(normalized),
        also: [],
        parent: "",
        reason: "",
        outside: "",
      });
  }
  plan.obligations = [...rows.values()];
  plan.cases = merge(linkCases(plan, changes, rows, opts), merges);
  if (Array.isArray(input)) {
    const linked = new Set(plan.cases.flatMap((c) => c.obligation_ids));
    plan.obligations = plan.obligations.filter((o) => o.origin !== "map" || linked.has(o.id));
  }
  plan.gaps.push(...changes.gaps);
  plan.notes = [...new Set([...plan.notes, ...changes.notes])];
  plan.final = changes.final;
  settle(plan, changes, proof, new Set(original.cases.flatMap((c) => c.obligation_ids)));
  return checked(plan);
}
function applyPageEdit(plan: Plan, rows: Map<string, Item>, c: Planned, pages: string[], opts?: SaveOptions) {
  const frameRoutes = opts?.frameRoutes ?? [];
  const before = [...c.pages];
  const after = normalizePages(pages, frameRoutes, opts?.warnings);
  c.pages = after;
  rebindObligationPages(rows, c, before, after);
  c.after_runs = plan.run_ids.length;
  c.edited = true;
  opts?.pageDiffs?.push({ id: c.id, before, after });
}
function applyAnswer(c: Planned, answer: v.InferOutput<typeof answers>[number]) {
  if (answer.intent) {
    c.intent = answer.intent;
    c.intent_basis = answer.source;
  }
  if (answer.expected.trim()) {
    c.expected = answer.expected;
    c.source = answer.source;
    c.rule_confirmed = true;
    c.clarification = true;
  }
}
export function confirm(
  original: Plan,
  input: unknown,
  merges?: Merges,
  proof: Proof = () => false,
  opts?: SaveOptions,
) {
  const edits = clean(answers, input),
    plan = structuredClone(original),
    frameRoutes = opts?.frameRoutes ?? [];
  const rows = new Map(plan.obligations.map((o) => [o.id, o]));
  for (const answer of edits) {
    const c = plan.cases.find((c) => c.id === answer.id);
    if (plan.final && c?.status === "PLANNED" && answer.pages && !answer.intent && !answer.expected.trim()) {
      applyPageEdit(plan, rows, c, answer.pages, opts);
      checkPages(c, rows, frameRoutes);
      continue;
    }
    insist(
      c &&
        (c.status === "UNCONFIRMED" ||
          (c.status === "PLANNED" && !c.rule_confirmed && answer.expected.trim())),
      "Confirm an unconfirmed case once.",
    );
    insist(
      answer.intent !== "UNCONFIRMED" && (answer.intent || answer.expected.trim() || answer.pages),
      "Supply an intent, expected result or pages.",
    );
    if (answer.pages) applyPageEdit(plan, rows, c, answer.pages, opts);
    applyAnswer(c, answer);
    c.after_runs = plan.run_ids.length;
    c.edited = true;
    if (c.intent === "UNCONFIRMED" || !c.rule_confirmed) continue;
    insist(!blocked(c), blocked(c));
    checkPages(c, rows, frameRoutes);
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
    const complete =
      row.origin === "map" || [row.page, ...row.also].every((p) => !p || pages.has(pageRoute(p)));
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

function checkPages(c: Planned, rows: Map<string, Item>, frameRoutes: readonly RouteMapping[] = []) {
  const listed = c.pages.map((p) => canonicalPageRoute(p, frameRoutes).route);
  for (const key of c.obligation_ids) {
    const row = rows.get(key);
    if (row?.page && row.origin !== "map")
      insist(
        [row.page, ...row.also].some((route) =>
          listed.includes(canonicalPageRoute(route, frameRoutes).route),
        ),
        "Use a Page linked to this obligation.",
      );
  }
}
