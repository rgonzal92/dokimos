import { isDeepStrictEqual } from "node:util";
import { hasCounts, incomplete, type ReadImage } from "./_grade.ts";
import { outcome, reviews } from "./_outcomes.ts";
import { activity, type State, same, sessionActivity, sessionEntry } from "./_state.ts";
import { type Decision, ensure, type Observation, type Review } from "./_types.ts";

type Authority = { read: ReadImage; rule: (d: Decision) => boolean };
function rule(s: State, e: Review, id: string, auth: Authority, o?: Observation) {
  const d = s.attempts.get(id)?.at(-1)?.decision;
  ensure(
    d?.rule === "Current" &&
      d.verified &&
      d.source === e.reference &&
      d.expected === e.evidence &&
      auth.rule(d),
    "Require a verified approved rule with exact expected text and source.",
  );
  if (o)
    ensure(
      d.attempt === o.began.binding.attempt &&
        d.expected.toLowerCase().includes(e.resolved[0]?.split(" in ")[0] ?? ""),
      "The rule must explicitly cover this activity.",
    );
}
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
  ensure(
    position <= 0 && e.after === -position && e.resolved.length === 1 && e.resolved[0] === text,
    "Copy one unresolved item exactly, with review.after for a reopened item.",
  );
  if (e.source === "user") return;
  const key = s.start.requirements[e.item];
  if (e.source === "rule" && key) return rule(s, e, key, auth);
  const id = s.start.observations[e.item];
  ensure(
    e.source === "observation" && id && outcome(s, id, auth.read, status).verdict === "PASS",
    "Use a bound passing observation.",
  );
  const claim = s.attempts.get(id)?.at(-1)?.assessment;
  ensure(
    claim?.decisive && claim.batch === e.reference && claim.actual === e.evidence,
    "Copy the exact batch and actual result.",
  );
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
function explain(s: State, e: Review, auth: Authority, o: Observation) {
  const read = s.observed.get(e.reference),
    b = o.began.binding;
  ensure(read && o !== read && same(read.began.binding, b), "Use a separate check from this attempt.");
  const { record, revision, build, environment, components } = read.began.binding;
  ensure(
    record === b.record &&
      revision === b.revision &&
      build === b.build &&
      environment === b.environment &&
      isDeepStrictEqual(components, b.components),
    "Use the same record and deployment.",
  );
  const a = s.attempts.get(b.case)?.at(-1)?.assessment;
  ensure(
    a?.batch === e.reference &&
      a.decisive &&
      a.conclusion === "match" &&
      a.independent_evidence === e.evidence &&
      e.evidence.includes(e.resolved[0] ?? ""),
    "Cite the exact independent evidence.",
  );
  ensure(
    read.began.ops.join() === "check" &&
      read.completed === 1 &&
      !read.error &&
      hasCounts(read) &&
      !activity(read).length &&
      read.screenshot &&
      auth.read(read.screenshot),
    "Use a decisive clean check.",
  );
}
function accepted(e: Review, key: string) {
  ensure(
    e.source === "user" &&
      ["console", "incomplete_requests"].includes(key) &&
      e.resolved.length === 1 &&
      !e.acknowledged.length &&
      e.reference.trim(),
    "Only the user can accept console activity or unfinished requests from a Start Check. Leave the rest open.",
  );
}
function resolve(s: State, e: Review, auth: Authority) {
  const [key, batch] = e.resolved[0]?.split(" in ") ?? [],
    o = s.observed.get(batch ?? "");
  if (key && sessionActivity(sessionEntry(s, batch)).includes(key)) return accepted(e, key);
  ensure(
    !e.after &&
      e.resolved.length === 1 &&
      !e.acknowledged.length &&
      key &&
      o &&
      activity(o).includes(key) &&
      e.evidence.trim() &&
      e.reference.trim(),
    "Review one recorded activity at a time with evidence and a source.",
  );
  const b = o.began.binding;
  if (e.source === "user") {
    const d = s.attempts.get(b.case)?.find((a) => same(a.decision, b))?.decision;
    ensure(
      ["console", "incomplete_requests"].includes(key) &&
        o.began.ops[0] === "goto" &&
        !b.visit &&
        d?.rule === "Prerequisite" &&
        (!o.error || o.error === "wait_timeout"),
      "A user can accept opening console activity only on prerequisite navigation.",
    );
    return;
  }
  ensure(
    !o.error && !incomplete(key) && !key.startsWith("incomplete_") && !b.graphql_required,
    "Leave incomplete and required activity open.",
  );
  if (e.source === "rule") return rule(s, e, b.case, auth, o);
  explain(s, e, auth, o);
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
  const keys = [...e.resolved, ...e.acknowledged];
  ensure(
    e.evidence.trim() && keys.length === new Set(keys).size && !(e.resolved.length && e.acknowledged.length),
    "Provide evidence separately for each activity review or acknowledgement.",
  );
  for (const key of keys)
    ensure(status.pending.has(key) || status.incidental.has(key), "Copy a pending activity from the report.");
  if (e.source === "rule" || e.source === "observation" || (e.source === "user" && e.reference))
    return resolve(s, e, auth);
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
    ensure(n > 0, "A required condition reopened. Resolve it first.");
    ensure(
      e?.kind !== "review" || !e.after || s.events.indexOf(d) >= n,
      "Use a fresh decision after a correction.",
    );
  }
}
