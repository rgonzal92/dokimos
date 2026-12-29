import { checkAuthority } from "./_evidence.ts";
import { hasCounts, incomplete, type ReadImage } from "./_grade.ts";
import { activity, type State, same, sameTarget, selected, sessionActivity, sessionEntry } from "./_state.ts";
import type { Decision, Observation, Review } from "./_types.ts";

type Book = {
  items: Map<string, string>;
  answers: Map<string, number>;
  accepted: Map<string, number>;
  resets: Set<string>;
};

export type Authority = { read: ReadImage; rule: (d: Decision) => boolean };

export function authority(s: State, e: Review, id: string, i: number, auth?: Authority) {
  const prior = s.events.slice(0, i);
  const d = prior.findLast((x) => x.kind === "decision" && x.case === id);
  if (
    d?.kind !== "decision" ||
    d.rule !== "Current" ||
    !d.verified ||
    d.expected !== e.evidence ||
    d.source !== e.reference
  )
    return;
  if (auth) return auth.rule(d) ? d : undefined;
  if (e.item || !s.start.scoped) return d;
  const refresh = prior.findLast((entry) => entry.kind === "refresh-jira");
  const jira = refresh ? refresh.jira : s.start.jira;
  if (
    (d.general || /\bjira\b/i.test(d.source)) &&
    checkAuthority({ start: s.start, jira }, selected(s.start, id), d, !!d.general)
  )
    return d;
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
  if (e.source === "rule" && id) return !!authority(s, e, id, i);
  const bound = s.start.observations[e.item],
    a = approved(s, i, e.reference);
  return !!bound && e.source === "observation" && a?.case === bound && a.actual === e.evidence;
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
function explanation(s: State, e: Review, o: Observation, i: number, read?: ReadImage) {
  const check = s.observed.get(e.reference),
    b = o.began.binding;
  if (!check || check === o || !same(check.began.binding, b))
    return "Use a separate check from this attempt.";
  if (!sameTarget(check.began.binding, b)) return "Use the same record and deployment.";
  const prior = s.events.slice(0, i);
  const d = prior.findLast((row) => row.kind === "decision" && row.case === b.case);
  const final = prior.findLast((row) => row.kind === "observation" && same(row.began.binding, b));
  const a = prior.findLast((row) => row.kind === "assessment" && row.case === b.case);
  if (
    d?.kind !== "decision" ||
    !same(d, b) ||
    prior.indexOf(d) >= prior.indexOf(o) ||
    a?.kind !== "assessment" ||
    !same(a, b) ||
    final !== check ||
    a.batch !== e.reference ||
    !a.decisive ||
    a.conclusion !== "match" ||
    a.independent_evidence !== e.evidence ||
    !namesActivity(e) ||
    prior.indexOf(check) >= prior.indexOf(a) ||
    prior.indexOf(o) >= prior.indexOf(check)
  )
    return "Cite the exact independent evidence.";
  if (
    check.began.ops.join() !== "check" ||
    check.completed !== 1 ||
    check.error ||
    !hasCounts(check) ||
    activity(check).length ||
    !check.screenshot ||
    (read && !read(check.screenshot))
  )
    return "Use a decisive clean check.";
}
export function resolutionProblem(s: State, e: Review, i: number, auth?: Authority) {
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
    if (at >= i || batch !== `start-check.${at + 1}`) return invalid;
    if (!opening)
      return "Only the user can accept console activity or unfinished requests from a Start Check. Leave the rest open.";
    return;
  }
  const o = s.observed.get(batch);
  if (!o || s.events.indexOf(o) >= i || !activity(o).includes(kind)) return invalid;
  if (e.source === "user") {
    if (!opening || !acceptedOpening(s, o))
      return "A user can accept opening console activity only on prerequisite navigation.";
    return;
  }
  const b = o.began.binding;
  if (o.error || incomplete(kind) || kind.startsWith("incomplete_") || b.graphql_required)
    return "Leave incomplete and required activity open.";
  if (e.source === "observation") return explanation(s, e, o, i, auth?.read);
  return ruleProblem(s, e, o, kind, i, auth);
}
function ruleProblem(s: State, e: Review, o: Observation, kind: string, i: number, auth?: Authority) {
  const b = o.began.binding;
  const d = e.source === "rule" && authority(s, e, b.case, i, auth);
  if (!d) return "Require a verified approved rule with exact expected text and source.";
  if (
    !same(d, b) ||
    s.events.indexOf(d) >= s.events.indexOf(o) ||
    !d.expected.toLowerCase().split(/\W+/).includes(kind)
  )
    return "The rule must explicitly cover this activity.";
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
  return !book.accepted.has(e.resolved[0] ?? "") && !resolutionProblem(s, e, i);
}
