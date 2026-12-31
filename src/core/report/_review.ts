import { observationProblem, reviews } from "./_outcomes.ts";
import { type Authority, activityProblem, authority, resolutionProblem } from "./_saved-review.ts";
import type { State } from "./_state.ts";
import { type Decision, ensure, type Review, requireAdmission } from "./_types.ts";

function item(s: State, e: Review, auth: Authority, run: string) {
  const status = reviews(s);
  const text = status.items.get(e.item);
  const position = status.answers.get(e.item) ?? 0;
  ensure(
    text !== undefined && e.evidence.trim() && e.reference.trim() && !e.acknowledged.length,
    "Identify one open gap with evidence and reference.",
  );
  if (e.source === "correction") {
    ensure(
      position > 0 && !e.after && !e.resolved.length && e.reference === `${run}:${position}`,
      "Use the current resolution in review.reference as RUN:ENTRY.",
    );
    return;
  }
  if (!e.resolved.length) e.resolved.push(text);
  ensure(
    position <= 0 && e.after === -position && e.resolved.length === 1 && e.resolved[0] === text,
    "Use the open item ID and review.after for a reopened item.",
  );
  if (e.source === "user") return;
  const key = s.start.requirements[e.item];
  if (e.source === "rule" && key)
    return ensure(
      authority(s, e, key, auth),
      "Require a verified approved rule with exact expected text and source.",
    );
  const id = s.start.observations[e.item];
  ensure(e.source === "observation" && id, "Use a bound passing observation.");
  const problem = observationProblem(s, id, e, auth.read, status);
  if (problem) throw new Error(problem);
}
function reset(s: State, e: Review) {
  ensure(
    !e.item &&
      !e.resolved.length &&
      !e.acknowledged.length &&
      !e.source &&
      /^[a-f0-9]{16}$/.test(e.reset_id) &&
      Object.keys(e.counts).length,
    "Copy the reset ID and unassigned counts separately.",
  );
  for (const [k, n] of Object.entries(e.counts))
    ensure(k.startsWith("unassigned_") && n > 0, "Copy only unassigned reset counts.");
  ensure(!s.events.some((x) => x.kind === "review" && x.reset_id === e.reset_id), "Reset already recorded.");
}
export function review(run: string, s: State, e: Review, auth: Authority) {
  if (e.reset_id || Object.keys(e.counts).length) return reset(s, e);
  if (e.item) return item(s, e, auth, run);
  const status = reviews(s);
  ensure(!e.after, "Use after only for a reopened item.");
  if (e.source === "correction") {
    const old = [...status.accepted.values()].find((n) => e.reference === `${run}:${n}`);
    ensure(
      old && e.evidence.trim() && !e.resolved.length && !e.acknowledged.length,
      "Use a current activity reference as RUN:ENTRY.",
    );
    e.after = old;
    return;
  }
  const invalid = activityProblem(e, status);
  if (invalid) throw new Error(invalid);
  if (e.source === "rule" || e.source === "observation" || (e.source === "user" && e.reference)) {
    const problem = resolutionProblem(s, e, auth);
    if (problem) throw new Error(problem);
    return;
  }
  ensure(
    !e.reference && (e.resolved.length || e.acknowledged.length),
    "Identify an activity for acknowledgement.",
  );
  e.acknowledged.push(...e.resolved);
  e.resolved = [];
}
export function dependent(s: State, d: Decision) {
  for (const [item, n] of reviews(s).answers) {
    if (s.start.observations[item] || (s.start.requirements[item] ?? d.case) !== d.case) continue;
    const e = s.events[n - 1];
    requireAdmission(n > 0, "A required condition reopened. Resolve it first.");
    requireAdmission(
      e?.kind !== "review" || !e.after || s.events.indexOf(d) >= n,
      "Use a fresh decision after a correction.",
    );
  }
}
