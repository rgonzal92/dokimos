import { checkAuthority } from "./_evidence.ts";
import { hasCounts, incomplete, type ReadImage, validImage } from "./_grade.ts";
import { activity, type State, same, sameTarget, selected, sessionActivity, sessionEntry } from "./_state.ts";
import type { Decision, Observation, Review } from "./_types.ts";

type Book = {
  items: Map<string, string>;
  answers: Map<string, number>;
  accepted: Map<string, number>;
  pending: Set<string>;
  incidental: Set<string>;
  resets: Set<string>;
  before: (i: number) => State;
  passing: (prior: State, id: string, e: Review) => boolean;
};

export type Authority = { read: ReadImage; rule: (d: Decision) => boolean };

export function authority(s: State, e: Review, id: string, auth?: Authority) {
  const d = s.attempts.get(id)?.at(-1)?.decision;
  if (d?.rule !== "Current" || !d.verified || d.expected !== e.evidence || d.source !== e.reference) return;
  if (!auth && !s.start.scoped) return d;
  if (
    (d.general || /\bjira\b/i.test(d.source)) &&
    checkAuthority(s, selected(s.start, id), d, !!d.general) &&
    (!auth || auth.rule(d))
  )
    return d;
}
function approved(s: State, reference: string) {
  const assessment = s.events.findLast((x) => x.kind === "assessment" && x.batch === reference);
  return assessment?.kind === "assessment" && assessment.decisive && assessment.conclusion === "match"
    ? assessment
    : undefined;
}
export function validPosition(e: Review, run: string, position: number, text: string) {
  if (e.source === "correction")
    return position > 0 && !e.after && !e.resolved.length && e.reference === `${run}:${position}`;
  return position <= 0 && e.after === -position && e.resolved.length === 1 && e.resolved[0] === text;
}
function answer(s: State, e: Review, i: number, book: Book) {
  const position = book.answers.get(e.item) ?? 0,
    text = book.items.get(e.item);
  if (!e.reference.trim() || !text || e.acknowledged.length) return false;
  if (!validPosition(e, s.run, position, text)) return false;
  if (e.source === "correction" || e.source === "user") return true;
  const id = s.start.requirements[e.item];
  if (e.source === "rule" && id) return !!authority(book.before(i), e, id);
  const bound = s.start.observations[e.item];
  if (!bound || e.source !== "observation") return false;
  if (s.start.scoped) return book.passing(book.before(i), bound, e);
  const a = approved(book.before(i), e.reference);
  return a?.case === bound && a.actual === e.evidence;
}
function acceptedOpening(s: State, o: Observation) {
  const b = o.began.binding;
  const d = s.attempts.get(b.case)?.find((a) => same(a.decision, b))?.decision;
  return (
    o.began.ops[0] === "goto" &&
    !b.visit &&
    d?.rule === "Prerequisite" &&
    s.events.indexOf(d) < s.events.indexOf(o) &&
    (!o.error || o.error === "wait_timeout")
  );
}
function namesActivity(e: Review) {
  const key = e.resolved[0];
  if (!key) return false;
  const parts = e.evidence.split(key);
  return parts.some((before, i) => {
    const after = parts[i + 1];
    return after !== undefined && !/\w$/.test(before) && !/^(?:[\w-]|\.\w)/.test(after);
  });
}
function checkImage(check: Observation | undefined, read?: ReadImage) {
  return check?.screenshot && validImage(check, read);
}
export function applyResolutions(s: State, { accepted, pending, incidental }: Book, read: ReadImage) {
  for (const [key, entry] of accepted) {
    const e = s.events[entry - 1];
    if (
      e?.kind === "review" &&
      e.source === "observation" &&
      !checkImage(s.observed.get(e.reference), read)
    ) {
      accepted.delete(key);
      continue;
    }
    pending.delete(key);
    incidental.delete(key);
  }
}
function explanation(s: State, e: Review, o: Observation, read?: ReadImage) {
  const check = s.observed.get(e.reference),
    b = o.began.binding;
  if (!check || check === o || !same(check.began.binding, b))
    return "Use a separate check from this attempt.";
  if (!sameTarget(check.began.binding, b)) return "Use the same record and deployment.";
  const attempt = s.attempts.get(b.case)?.at(-1);
  const a = attempt?.assessment;
  if (
    !attempt ||
    attempt.disordered ||
    !same(attempt.decision, b) ||
    !attempt.proof.includes(o) ||
    attempt.proof.at(-1) !== check ||
    !a ||
    !same(a, b) ||
    a.batch !== e.reference ||
    !a.decisive ||
    a.conclusion !== "match" ||
    !a.independent_evidence.trim() ||
    !(
      a.incidentals.includes(e.resolved[0] ?? "") ||
      (!read && a.independent_evidence === e.evidence && namesActivity(e))
    ) ||
    (!s.start.scoped && s.events.indexOf(check) >= s.events.indexOf(a))
  )
    return "Cite the exact independent evidence.";
  if (
    check.began.ops.join() !== "check" ||
    check.completed !== 1 ||
    check.error ||
    !hasCounts(check) ||
    activity(check).length ||
    !checkImage(check, read)
  )
    return "Use a decisive clean check.";
}
export function resolutionProblem(s: State, e: Review, auth?: Authority) {
  const [kind, batch, extra] = e.resolved[0]?.split(" in ") ?? [];
  const invalid = "Review one recorded activity at a time with evidence and a source.";
  if (
    !kind ||
    !batch ||
    extra !== undefined ||
    e.resolved.length !== 1 ||
    !e.reference.trim() ||
    e.acknowledged.length
  )
    return invalid;
  const session = sessionEntry(s, batch);
  const opening = e.source === "user" && ["console", "incomplete_requests"].includes(kind);
  if (session && sessionActivity(session).includes(kind)) {
    const at = s.events.indexOf(session);
    if (batch !== `start-check.${at + 1}`) return invalid;
    if (!opening)
      return "Only the user can accept console activity or unfinished requests from a Start Check. Leave the rest open.";
    return;
  }
  const o = s.observed.get(batch);
  if (!o || !activity(o).includes(kind)) return invalid;
  if (e.source === "user") {
    if (!opening || !acceptedOpening(s, o))
      return "A user can accept opening console activity only on prerequisite navigation.";
    return;
  }
  const b = o.began.binding;
  if (o.error || incomplete(kind) || kind.startsWith("incomplete_") || b.graphql_required)
    return "Leave incomplete and required activity open.";
  if (e.source === "observation") return explanation(s, e, o, auth?.read);
  return ruleProblem(s, e, o, auth);
}
function ruleProblem(s: State, e: Review, o: Observation, auth?: Authority) {
  const b = o.began.binding;
  const d = e.source === "rule" && authority(s, e, b.case, auth);
  if (!d) return "Require a verified approved rule with exact expected text and source.";
  if (!same(d, b) || s.events.indexOf(d) >= s.events.indexOf(o))
    return "The rule must precede this activity in the same attempt.";
}
export function activityProblem(e: Review, book: Pick<Book, "pending" | "incidental" | "accepted">) {
  const keys = [...e.resolved, ...e.acknowledged];
  if (
    !e.evidence.trim() ||
    keys.length !== new Set(keys).size ||
    (e.resolved.length && e.acknowledged.length)
  )
    return "Provide evidence separately for each activity review or acknowledgement.";
  for (const key of keys)
    if (book.accepted.has(key) || !(book.pending.has(key) || book.incidental.has(key)))
      return "Copy a pending activity from the report.";
}
function reset(e: Review, book: Book, counts: [string, number][]) {
  if (!counts.length || e.item || e.resolved.length || e.source || e.after || book.resets.has(e.reset_id))
    return false;
  if (e.reset_id) book.resets.add(e.reset_id);
  return validCounts(counts);
}
export function validCounts(counts: [string, number][]) {
  return counts.every(([kind, n]) => kind.startsWith("unassigned_") && n > 0);
}
export function supportedReview(s: State, e: Review, i: number, book: Book) {
  const counts = Object.entries(e.counts);
  if (s.start.scoped && e.acknowledged.length)
    return (
      !counts.length &&
      !e.reset_id &&
      !e.item &&
      !e.after &&
      !e.reference &&
      (!e.source || e.source === "user") &&
      !activityProblem(e, book)
    );
  if (counts.length || e.reset_id) return reset(e, book, counts);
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
  return !book.accepted.has(e.resolved[0] ?? "") && !resolutionProblem(book.before(i), e);
}
