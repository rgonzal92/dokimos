import { activity, type State, same, sessionActivity, sessionEntry } from "./_state.ts";
import type { Review } from "./_types.ts";

type Book = {
  items: Map<string, string>;
  answers: Map<string, number>;
  accepted: Map<string, number>;
  resets: Set<string>;
};

function authority(s: State, e: Review, id: string, i: number) {
  const decision = s.events.slice(0, i).findLast((x) => x.kind === "decision" && x.case === id);
  return (
    decision?.kind === "decision" &&
    decision.verified &&
    decision.rule === "Current" &&
    decision.expected === e.evidence &&
    decision.source === e.reference
  );
}
function approved(s: State, i: number, reference: string) {
  const assessment = s.events.slice(0, i).findLast((x) => x.kind === "assessment" && x.batch === reference);
  return assessment?.kind === "assessment" && assessment.decisive && assessment.conclusion === "match"
    ? assessment
    : undefined;
}
function answer(s: State, e: Review, i: number, book: Book) {
  const position = book.answers.get(e.item) ?? 0,
    text = book.items.get(e.item);
  if (!e.reference.trim() || !text || e.acknowledged.length) return false;
  if (e.source === "correction")
    return position > 0 && e.reference === `${s.run}:${position}` && !e.after && !e.resolved.length;
  if (position > 0 || e.after !== -position || e.resolved.length !== 1 || e.resolved[0] !== text)
    return false;
  if (e.source === "user") return true;
  const id = s.start.requirements[e.item];
  if (e.source === "rule" && id) return authority(s, e, id, i);
  const bound = s.start.observations[e.item],
    a = approved(s, i, e.reference);
  return !!bound && e.source === "observation" && a?.case === bound && a.actual === e.evidence;
}
function resolved(s: State, e: Review, i: number) {
  const [kind, batch] = e.resolved[0]?.split(" in ") ?? [];
  const o = s.observed.get(batch ?? "");
  const session = sessionEntry(s, batch);
  if (kind && session && sessionActivity(session).includes(kind))
    return (
      s.events.indexOf(session) < i &&
      e.source === "user" &&
      ["console", "incomplete_requests"].includes(kind) &&
      e.resolved.length === 1 &&
      !!e.reference.trim()
    );
  if (
    !kind ||
    !o ||
    s.events.indexOf(o) >= i ||
    !activity(o).includes(kind) ||
    e.resolved.length !== 1 ||
    !e.reference.trim()
  )
    return false;
  const b = o.began.binding;
  if (e.source === "user")
    return (
      ["console", "incomplete_requests"].includes(kind) &&
      o.began.ops[0] === "goto" &&
      !b.visit &&
      s.attempts.get(b.case)?.some((a) => same(a.decision, b) && a.decision.rule === "Prerequisite")
    );
  if (e.source === "rule") return authority(s, e, b.case, i);
  if (e.source !== "observation") return false;
  const read = s.observed.get(e.reference);
  return (
    read &&
    same(read.began.binding, b) &&
    read.began.ops.join() === "check" &&
    !read.error &&
    approved(s, i, e.reference)?.independent_evidence === e.evidence
  );
}
export function supportedReview(s: State, e: Review, i: number, book: Book) {
  const counts = Object.entries(e.counts);
  if (counts.length || e.reset_id) {
    if (!counts.length || e.item || e.resolved.length || e.source || e.after || book.resets.has(e.reset_id))
      return false;
    if (e.reset_id) book.resets.add(e.reset_id);
    return counts.every(([kind, n]) => kind.startsWith("unassigned_") && n > 0);
  }
  if (!e.evidence.trim()) return false;
  if (e.item) return answer(s, e, i, book);
  if (e.source === "correction")
    return (
      e.after > 0 &&
      e.after <= i &&
      e.reference === `${s.run}:${e.after}` &&
      [...book.accepted.values()].includes(e.after) &&
      !e.resolved.length
    );
  if (e.after) return false;
  if (e.acknowledged.length) return !e.resolved.length;
  if (!e.source) return !s.start.scoped && e.resolved.length > 0;
  return resolved(s, e, i);
}
