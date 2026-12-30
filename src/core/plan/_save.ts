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
      known.status === "PLANNED" && known.intent_basis === item.intent_basis,
      "Save a changed case as UNCONFIRMED and use plans confirm.",
    );
  return (
    planned ||
    (item.status === "UNCONFIRMED" && sameRule && known.rule_confirmed && item.intent === "UNCONFIRMED")
  );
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
      pages,
      obligation_ids: requirementLinks(item, rows, pages),
      required: (item.required ?? known?.required) || undefined,
      rule_confirmed: confirmed(item, known),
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
  applyRest(plan.obligations, changes.rest, links, prior);
  if (plan.final) defaultUncovered(plan.obligations);
  insist(!decisions.size, "Unknown obligation ID in dispositions.ids.");
}
export function update(
  original: Plan,
  input: unknown,
  proof: Proof = () => false,
  merges?: Merges,
  opts?: SaveOptions,
) {
  const changes = clean(edit, input),
    plan = structuredClone(original),
    frameRoutes = opts?.frameRoutes ?? [];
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
    insist(c?.status === "UNCONFIRMED", "Confirm an unconfirmed case once.");
    insist(
      answer.intent !== "UNCONFIRMED" && (answer.intent || answer.expected.trim() || answer.pages),
      "Supply an intent, expected result or pages.",
    );
    if (answer.pages) applyPageEdit(plan, rows, c, answer.pages, opts);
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

function checkPages(c: Planned, rows: Map<string, Item>, frameRoutes: readonly RouteMapping[] = []) {
  const listed = c.pages.map((p) => canonicalPageRoute(p, frameRoutes).route);
  for (const key of c.obligation_ids) {
    const row = rows.get(key);
    if (row?.page)
      insist(
        [row.page, ...row.also].some((route) =>
          listed.includes(canonicalPageRoute(route, frameRoutes).route),
        ),
        "Use a Page linked to this obligation.",
      );
  }
}
