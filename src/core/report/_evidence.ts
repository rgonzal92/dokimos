import { isDeepStrictEqual } from "node:util";
import { applicationBase, knownId } from "../config.ts";
import { declaredPageRoute, supportedApi } from "../endpoints.ts";
import { uniqueClaim } from "../jira-claims.ts";
import { snapshotId } from "../operations.ts";
import { evidenceField, shown } from "../sanitize.ts";
import { type Batch, type Case, type Decision, requireAdmission, type Start, type Ticket } from "./_types.ts";

export function hasEvidence(d: Decision) {
  return [d.expected, d.source, d.conditions, d.checkpoint].every(evidenceField);
}

const revisionHint = "Use the same known application revision for the Suggestion and its batch.";

export function suggestionRevision(d: Decision, b: Batch, bound = true) {
  return (
    knownId(d.revision) &&
    d.revision === b.revision &&
    (!bound || (b.revision_source !== "unknown" && b.revision !== b.build))
  );
}

export function confirmedExpectation(c: Case, d: Decision, b: Batch, label: string) {
  return (
    d.rule === "Current" &&
    !d.general &&
    (c.expectation
      ? c.expectation.origin !== "pending" &&
        c.expectation.expected === d.expected &&
        c.expectation.source === d.source
      : ["User", "User this run"].includes(d.source) && d.expected.split("\n").includes(label)) &&
    (!d.revision || d.revision === b.revision)
  );
}
export function passiveBatch(d: Decision, b: Batch) {
  return (
    b.scan !== b.verify_api &&
    snapshotId.test(b.snapshot_id) &&
    !b.checks.length &&
    !b.visit &&
    !d.intermittent &&
    !b.navigation &&
    !b.stability
  );
}

export function checkCase({ blocked, api }: Case, d: Decision) {
  requireAdmission(!blocked || d.rule === "Prerequisite", "The case is blocked.");
  if (api)
    requireAdmission(
      supportedApi(api),
      "API Gap. Use a 2xx, 4xx or 5xx status. Body values and independent reads remain unverified.",
    );
}

export function checkDecision(start: Start, c: Case, d: Decision, b: Batch) {
  const hunt = start.command === "bug-hunt";
  if (hunt && c.intent === "UNCONFIRMED" && d.rule !== "Prerequisite")
    requireAdmission(d.confirmed_intent, "Ask the user to confirm Case Intent and record confirmed_intent.");
  if (d.rule === "Suggestion" || (hunt && d.rule === "Current"))
    requireAdmission(hasEvidence(d), "Provide specific expected text, source, conditions and checkpoint.");
  if (hunt && b.checks.length)
    requireAdmission(
      d.checkpoint === d.expected && b.checks.every((item) => evidenceField(item.expected)),
      "Use each specific expectation as its checkpoint or send separate checks.",
    );
  if (d.rule === "Suggestion") requireAdmission(suggestionRevision(d, b, false), revisionHint);
  requireAdmission(
    !["Gap", "Stale Case"].includes(d.rule) &&
      d.authorized &&
      (d.verified || d.rule === "Prerequisite") &&
      d.expected.trim() &&
      d.source.trim(),
    "Verify the expectation, source, prerequisites and authority before requesting a batch.",
  );
  checkCase(c, d);
  if (b.navigation)
    requireAdmission(
      d.rule === "Suggestion" && !c.protected && !d.live && !b.visit && !b.checks.length,
      "Only bind a fresh navigation to an unprotected read.",
    );
}

export function checkBoundRevision(d: Decision, b: Batch) {
  if (d.rule === "Suggestion") requireAdmission(suggestionRevision(d, b), revisionHint);
}

export function approvedClaim(
  ticket: Ticket,
  key: string,
  criteria: string[],
  expected: string,
  source: string,
) {
  if (
    !ticket.site ||
    criteria.length !== 1 ||
    criteria[0] !== expected ||
    !source.startsWith(`jira ${ticket.site} ${key} `)
  )
    return false;
  const claim = uniqueClaim(ticket, expected);
  return claim?.status === "Approved" && claim.source === source;
}
export function checkAuthority(
  s: { start: Start; jira: Start["jira"] },
  c: Case,
  d: Decision,
  general: boolean,
) {
  if (
    c.plan_digest &&
    !c.expectation &&
    !c.blocked &&
    ["Current", "Suggestion", "Ticket + Code"].includes(d.rule)
  )
    return false;
  if (c.expectation && (d.rule === "Current" || d.rule === "Ticket + Code" || d.rule === "Suggestion")) {
    const ref = c.expectation;
    if (d.rule !== "Current" || d.general || d.expected !== ref.expected || d.source !== ref.source)
      return false;
    if (ref.origin === "user") return true;
    if (ref.origin === "request")
      return (
        !!s.start.request &&
        c.criteria.includes(d.expected) &&
        (s.start.request_parts ?? [s.start.request]).includes(d.expected)
      );
    return (
      ref.origin === "jira" &&
      !!s.jira &&
      approvedClaim(s.jira, s.start.ticket, c.criteria, d.expected, d.source)
    );
  }
  return legacyAuthority(s, c, d, general);
}
function legacyAuthority(s: { start: Start; jira: Start["jira"] }, c: Case, d: Decision, general: boolean) {
  if (d.rule === "Ticket + Code" || d.source.startsWith("Ticket + Code")) {
    return (
      d.rule === "Ticket + Code" &&
      !d.general &&
      !d.live &&
      !c.protected &&
      c.criteria.length === 1 &&
      c.criteria[0] === d.expected &&
      isDeepStrictEqual(s.jira?.inferred?.[c.id], [d.expected, d.source])
    );
  }
  if (/\bjira\b/i.test(d.source)) {
    const ticket = s.jira;
    return (
      !!ticket?.site &&
      d.rule === "Current" &&
      !d.general &&
      (c.intent !== "UNCONFIRMED" || !!d.confirmed_intent) &&
      approvedClaim(ticket, s.start.ticket, c.criteria, d.expected, d.source)
    );
  }
  return !d.general || (general && historicalAuthority(c, d, d.general));
}
function historicalAuthority(c: Case, d: Decision, context: NonNullable<Decision["general"]>) {
  return (
    d.rule === "Current" &&
    (c.intent !== "UNCONFIRMED" || !!d.confirmed_intent) &&
    c.criteria.length === 1 &&
    c.criteria[0] === d.expected &&
    c.pages.length === 1 &&
    c.pages.every(
      (page) => shown(page) === page && !page.includes("#") && declaredPageRoute(page) === page,
    ) &&
    /^[a-f0-9]{64}$/.test(d.source) &&
    !!applicationBase(context.application) &&
    !!context.role.trim() &&
    !!context.build.trim() &&
    context.prerequisites.some((item) => item.trim()) &&
    ["Render", "Interact", "Persist", "Withhold"].includes(d.expected) &&
    (d.expected !== "Persist" || c.transition)
  );
}
