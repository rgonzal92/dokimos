import { knownId } from "../config.ts";
import { evidenceField } from "../sanitize.ts";
import { type Batch, type Case, type Decision, requireAdmission, type Start } from "./_types.ts";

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

export function checkCase({ blocked, api }: Case, d: Decision) {
  requireAdmission(!blocked || d.rule === "Prerequisite", "The case is blocked.");
  if (api)
    requireAdmission(
      api.requires === "status" && api.status >= 200 && api.status < 300,
      "API Gap. Only a 2xx status can be checked. Body values and independent reads remain unverified.",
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
      ["Ticket + Code", "Suggestion"].includes(d.rule) &&
        !c.protected &&
        !d.live &&
        !b.visit &&
        !b.checks.length,
      "Only bind a fresh navigation to an unprotected read.",
    );
}

export function checkBoundRevision(d: Decision, b: Batch) {
  if (d.rule === "Suggestion") requireAdmission(suggestionRevision(d, b), revisionHint);
}
