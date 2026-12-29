import { isDeepStrictEqual } from "node:util";
import { knownId } from "../config.ts";
import { background, grade, images, type ReadImage, type Verdict } from "./_grade.ts";
import { supportedReview } from "./_saved-review.ts";
import { opening } from "./_scope.ts";
import {
  type Attempt,
  activity,
  isRead,
  isSetup,
  type State,
  same,
  sameTarget,
  selected,
  sessionActivity,
  settings,
} from "./_state.ts";
import type { Batch, Case, Review, Rollout } from "./_types.ts";

function legacyAnswer(
  items: Map<string, string>,
  answers: Map<string, number>,
  resolved: string[],
  entry: number,
) {
  for (const [id, text] of items) if (resolved.includes(text)) answers.set(id, entry);
}
function accept(accepted: Map<string, number>, e: Review, entry: number) {
  if (e.source === "correction") {
    for (const [key, pos] of accepted) if (pos === e.after) accepted.delete(key);
  } else if (e.source) for (const key of e.resolved) accepted.set(key, entry);
}
export function reviews(s: State) {
  const items = opening(s.start),
    answers = new Map<string, number>();
  const accepted = new Map<string, number>();
  const pending = new Set<string>(),
    incidental = new Set<string>();
  for (const o of s.observed.values()) {
    const b = o.began.binding;
    for (const k of activity(o))
      (s.start.scoped && background(k) ? incidental : pending).add(`${k} in ${b.batch}`);
  }
  const book = { items, answers, accepted, resets: new Set<string>() };
  s.events.forEach((e, i) => {
    for (const k of sessionActivity(e))
      (background(k) || (e.kind === "session" && e.auth_expired) ? incidental : pending).add(
        `${k} in start-check.${i + 1}`,
      );
    if (e.kind !== "review") return;
    if (!supportedReview(s, e, i, book)) {
      pending.add(`Invalid saved review at entry ${i + 1}`);
      return;
    }
    if (e.item) {
      answers.set(e.item, e.source === "correction" ? -i - 1 : i + 1);
      return;
    }
    if (Object.keys(e.counts).length && !e.evidence.trim())
      pending.add(`Unexplained reset activity at entry ${i + 1}`);
    legacyAnswer(items, answers, e.resolved, i + 1);
    accept(accepted, e, i + 1);
  });
  for (const key of accepted.keys()) {
    pending.delete(key);
    incidental.delete(key);
  }
  const unresolved = Array.from(items).filter(([k]) => (answers.get(k) ?? 0) <= 0);
  return { items, answers, accepted, pending, incidental, unresolved };
}
function corrected(s: State, id: string, answers: ReadonlyMap<string, number>) {
  let last = 0;
  for (const [item, n] of answers) {
    if (s.start.observations[item] || (s.start.requirements[item] ?? id) !== id) continue;
    const e = s.events[n - 1];
    if (n < 0 || (e?.kind === "review" && e.after)) last = Math.max(last, Math.abs(n));
  }
  return last;
}
function versions(c: Case, r: Rollout) {
  const result: Record<string, string> = {};
  for (const name of c.dependencies) {
    const parts = r.components.filter((p) => p.component === name),
      part = parts[0];
    if (
      parts.length !== 1 ||
      !part ||
      part.environment !== r.environment ||
      !knownId(part.revision) ||
      part.revision === r.build ||
      part.observed_ms < r.since ||
      part.observed_ms > r.at
    )
      return;
    result[name] = part.revision;
  }
  if (c.dependencies.length) return result;
}
function onCurrent(s: State, c: Case, a: Attempt, b: Batch) {
  const current = s.deployments.at(-1);
  if (current && (current.reason !== "start" || Object.keys(b.components).length))
    return isDeepStrictEqual(versions(c, current), b.components);
  const latest = s.events.findLast((e) => {
    if (e.kind !== "began") return false;
    const issued = e.binding;
    if (Object.keys(s.start.unrecorded).length && issued.case !== c.id) return false;
    if (knownId(issued.revision)) return true;
    const decision = s.attempts
      .get(issued.case)
      ?.find((a) => a.decision.attempt === issued.attempt)?.decision;
    return !decision || !isSetup(decision);
  });
  return (
    latest?.kind === "began" && latest.binding.revision === b.revision && a.epoch === s.deployments.length
  );
}
function retained(s: State, c: Case, a: Attempt, b: Batch) {
  const d = a.decision;
  return s.deployments.slice(a.epoch).every((r) => {
    const check = r.checked[c.id];
    return (
      check &&
      check.observed_ms >= r.since &&
      check.observed_ms <= r.at &&
      check.conditions === d.conditions &&
      isDeepStrictEqual(check.live, d.live) &&
      r.environment === b.environment &&
      isDeepStrictEqual(versions(c, r), b.components) &&
      (!d.deployment_fix || linked(r, c, d.deployment_fix))
    );
  });
}
function linked(r: Rollout, c: Case, fix: string) {
  return (c.fix_components.length ? c.fix_components : c.dependencies).every((name) =>
    r.components.some((p) => p.component === name && (p.correction === fix || p.links.includes(fix))),
  );
}
export function scope(c: Case, { decision: d, proof }: Attempt) {
  const measured = proof.filter((o) => o.began.binding.stability).map((o) => o.began.ops);
  const { general: g, live: l } = d;
  return [
    c.transition,
    c.protected,
    c.shared.toSorted(),
    c.prerequisites.toSorted(),
    g && [g.application, g.role, g.prerequisites],
    l && [l.account, l.agency, l.role, l.identity, l.state, l.flags, l.settings, l.comparison],
    ...(measured.length ? [{ stability: measured }] : []),
  ];
}
function identity(c: Case, a: Attempt) {
  const { expected, source, conditions, checkpoint } = a.decision;
  return [expected, source, conditions, checkpoint, scope(c, a)];
}
function fixed(s: State, c: Case, old: Attempt, now: Attempt) {
  const failed = old.proof.at(-1)?.began,
    checked = now.proof[0]?.began.binding,
    d = now.decision;
  if (!failed || !checked || !knownId(d.deployment_fix) || !d.conditions.trim() || !d.checkpoint.trim())
    return false;
  const before = failed.binding;
  if (
    before.record !== checked.record ||
    before.environment !== checked.environment ||
    !knownId(before.revision) ||
    before.revision_source === "unknown"
  )
    return false;
  if (!isDeepStrictEqual(identity(c, old), identity(c, now))) return false;
  const release = s.deployments[now.epoch - 1];
  if (release)
    return (
      release.since >= failed.at &&
      linked(release, c, d.deployment_fix) &&
      (c.fix_components.length ? c.fix_components : c.dependencies).some(
        (key) => before.components[key] !== checked.components[key],
      )
    );
  return (
    d.deployment?.correction === d.deployment_fix &&
    d.deployment.observed_ms >= failed.at &&
    before.revision !== checked.revision
  );
}
function clear(s: State, c: Case, a: Attempt, { answers }: ReturnType<typeof reviews>) {
  const b = a.proof.at(-1)?.began.binding;
  if (!b || !settings(s, c, a.decision, b)) return false;
  if (corrected(s, c.id, answers) > s.events.indexOf(a.decision)) return false;
  return true;
}
function ordinaryRead(c: Case, a: Attempt) {
  const { decision: d, assessment, claims, proof } = a;
  if (
    c.protected ||
    d.live ||
    isSetup(d) ||
    d.intermittent ||
    d.offset ||
    a.fault ||
    !assessment ||
    !same(d, assessment) ||
    claims.length !== proof.length
  )
    return false;
  return claims.every((claim, i) => {
    const { binding: b, ops } = claim,
      o = proof[i];
    return (
      o &&
      isDeepStrictEqual(claim, o.began) &&
      same(b, d) &&
      ops.length &&
      isRead(ops) &&
      !o.error &&
      !b.graphql_required &&
      !b.verify_api &&
      !b.scan &&
      !b.stability &&
      !b.navigation &&
      !b.visit &&
      knownId(b.revision) &&
      b.revision !== b.build &&
      b.revision_source !== "unknown"
    );
  });
}
function matching(c: Case, old: Attempt, later: Attempt) {
  const before = old.proof[0]?.began.binding,
    after = later.proof[0]?.began.binding;
  return (
    before &&
    after &&
    sameTarget(before, after) &&
    old.epoch === later.epoch &&
    old.decision.attempt < later.decision.attempt &&
    old.decision.rule === later.decision.rule &&
    isDeepStrictEqual(identity(c, old), identity(c, later))
  );
}
function history(s: State, c: Case, { pending }: ReturnType<typeof reviews>) {
  const warnings: string[] = [],
    superseded: string[] = [];
  let blocked = false,
    prior: Attempt | undefined;
  function check(a: Attempt, passed: boolean) {
    if (!s.start.scoped || blocked) return blocked;
    const earlier = warnings.length;
    for (const o of a.proof)
      for (const kind of activity(o)) {
        const key = `${kind} in ${o.began.binding.batch}`;
        if (!pending.has(key)) continue;
        if (kind !== "console") blocked = true;
        else warnings.push(key);
      }
    if (blocked || !warnings.length) return blocked;
    const eligible = passed && ordinaryRead(c, a) && (!prior || matching(c, prior, a));
    if (warnings.length > earlier) {
      blocked = !eligible;
      prior = a;
    } else if (eligible) {
      superseded.push(...warnings.splice(0));
      prior = undefined;
    }
    return warnings.length > 0;
  }
  return { check, superseded };
}
export function outcome(s: State, id: string, read: ReadImage, review = reviews(s)) {
  const c = selected(s.start, id),
    attempts = s.attempts.get(id) ?? [];
  const failures: Attempt[] = [];
  const assessed = new Map<Attempt, Verdict>();
  let verdict: Verdict = "BLOCKED",
    confirmed: Attempt | undefined;
  const prior = history(s, c, review);
  for (const a of attempts) {
    const b = a.proof.at(-1)?.began.binding;
    verdict = "BLOCKED";
    if (!a.assessment || !b) {
      prior.check(a, false);
      continue;
    }
    const result = grade(s, c, a),
      valid = images(a.proof, read);
    verdict = valid ? result : "BLOCKED";
    const current = onCurrent(s, c, a, b);
    if (result === "FAIL") {
      failures.push(a);
      if (valid && current) confirmed ??= a;
    } else if (
      verdict === "PASS" &&
      (!clear(s, c, a, review) || failures.some((f) => assessed.get(f) !== "FAIL" || !fixed(s, c, f, a)))
    )
      verdict = "BLOCKED";
    const eligible = current && retained(s, c, a, b);
    if (prior.check(a, eligible && verdict === "PASS") && verdict === "PASS") verdict = "BLOCKED";
    assessed.set(a, verdict);
    if (!eligible) verdict = "BLOCKED";
  }
  if (confirmed) verdict = "FAIL";
  return { verdict, confirmed, assessed, c, attempts, superseded: prior.superseded };
}
export function evaluate(s: State, read: ReadImage) {
  const review = reviews(s);
  const results = s.start.selected.map((id) => {
    const { superseded, ...result } = outcome(s, id, read, review);
    for (const key of superseded) {
      review.pending.delete(key);
      review.incidental.add(key);
    }
    return result;
  });
  return { s, results, review };
}
export type Evaluation = ReturnType<typeof evaluate>;
