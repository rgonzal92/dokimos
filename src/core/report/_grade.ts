import { isDeepStrictEqual } from "node:util";
import { scanExpectation, scanScope } from "../accessibility.ts";
import { applicationBase, knownId } from "../config.ts";
import { pageRoute } from "../endpoints.ts";
import { interaction } from "../operations.ts";
import { confirmedExpectation, hasEvidence, passiveBatch, suggestionRevision } from "./_evidence.ts";
import { isIdentifier } from "./_scope.ts";
import { type Attempt, activity, isPassive, mismatched, type State, same, sameTarget } from "./_state.ts";
import type { Assessment, Batch, Case, Decision, Observation, Start } from "./_types.ts";
import { sampleId } from "./_types.ts";

export type Verdict = "PASS" | "FAIL" | "BLOCKED";
export type ReadImage = (path: string, expected?: string) => boolean;
export const background = (key: string) =>
  ["unassigned_graphql", "unassigned_http", "unassigned_console", "unassigned_page"].includes(key);
export const incomplete = (key: string) => ["graphql_incomplete", "frame_load_incomplete"].includes(key);
export function hasCounts(o: Observation) {
  return ["console", "page", "http", "graphql_checked", "graphql_errors", "graphql_incomplete"].every((k) =>
    Object.hasOwn(o.counts ?? {}, k),
  );
}
function complete(o: Observation, a: Assessment, final: boolean) {
  const kinds = activity(o);
  if (!hasCounts(o) || kinds.some(incomplete)) return false;
  if (
    !a.explanation.trim() &&
    kinds.some((k) => !(k === "console" || k === "page" || k.startsWith("unassigned_")))
  )
    return false;
  if (o.error === "check_failed" && a.conclusion === "contradiction")
    return o.completed + 1 === o.began.ops.length && o.began.ops.at(-1) === "check";
  if (o.error === "halted") return !final;
  return !o.error && o.completed === o.began.ops.length;
}
function independent(d: Decision, proof: Observation[], a: Assessment) {
  const plan = d.intermittent;
  if (!plan) return true;
  if (proof.length !== d.offset + 1 || !d.live) return false;
  for (const [i, o] of proof.entries()) {
    const b = o.began.binding;
    if (
      !o.live_checked ||
      (o.sample_id ?? String(o.generation)) !== sampleId(plan, i) ||
      o.route !== d.live.route ||
      o.began.ops.join() !== "check" ||
      b.attempt !== d.attempt - d.offset + i ||
      b.revision !== d.revision ||
      activity(o).length ||
      o.errors_observed.length ||
      (plan.visual && !o.screenshot)
    )
      return false;
  }
  const last = proof.at(-1),
    before = proof.at(-2);
  if (a.conclusion === "contradiction")
    return (
      last?.error === "check_failed" &&
      (!before || !!before.screenshot || last.last_clean?.[0] === before.began.binding.batch)
    );
  return proof.length === plan.threshold && !last?.error;
}
const read = (o: Observation) => o.began.ops.every((op) => op === "wait" || op === "check");
function general(c: Case, d: Decision, a: Assessment, proof: Observation[]) {
  if (!isDeepStrictEqual(a.general, d.general) || proof.some((o) => o.error || o.route !== c.pages[0]))
    return false;
  const failed = a.conclusion === "contradiction";
  const reads = proof.slice(failed ? -2 : -1);
  if (!reads.every(read)) return false;
  if (d.expected === "Interact" && !proof.some((o) => o.began.ops.some(interaction))) return false;
  if (d.expected === "Persist") {
    const save = proof.findIndex((o) => o.began.ops.join() === "click"),
      after = proof[save + 1];
    if (
      save < 0 ||
      !after?.screenshot ||
      !read(after) ||
      !proof.slice(save + 2).some((o) => o.began.ops.join() === "goto")
    )
      return false;
  }
  return (
    !failed || (new Set(reads.map((o) => o.screenshot).filter(Boolean)).size === 2 && !!a.explanation.trim())
  );
}
function supported(c: Case, d: Decision, a: Assessment, proof: Observation[]) {
  if (
    !a.decisive ||
    !a.actual.trim() ||
    a.conclusion === "uncertain" ||
    a.relevance === "unknown" ||
    (a.relevance === "unrelated" && a.conclusion === "contradiction")
  )
    return false;
  if (d.general) return general(c, d, a, proof);
  const routes = new Set(c.pages.map(pageRoute));
  return !routes.size || routes.has(pageRoute(proof.at(-1)?.route ?? ""));
}
function passive(c: Case, attempt: Attempt): Verdict {
  let gap = false;
  const inside = (o: Observation) => c.pages.map(pageRoute).includes(pageRoute(o.route ?? ""));
  if (c.api) {
    const results = attempt.proof.filter((o) => o.began.binding.verify_api && o.error !== "halted");
    const r = results[0];
    if (results.length !== 1 || !r?.api?.status || r.api.gap || !inside(r)) gap = true;
    else if (c.api.status !== r.api.status) return "FAIL";
  }
  return accessible(c, attempt, gap, inside);
}
function eligibleScan(c: Case, o: Observation, decision: Decision, label: string) {
  const { binding: b, ops } = o.began;
  const { live } = decision;
  return (
    same(b, decision) &&
    passiveBatch(decision, b) &&
    confirmedExpectation(c, decision, b, label) &&
    !!b.build.trim() &&
    isIdentifier(b.record) &&
    !!applicationBase(b.environment) &&
    (!b.turn || b.turn === b.snapshot_id) &&
    !b.row &&
    !b.frame &&
    (!live || (o.route === live.route && !live.frame_origin && !live.identity && !live.state)) &&
    ops.length === 1 &&
    ops[0] === "check" &&
    !o.error &&
    !!o.screenshot
  );
}
function accessible(
  c: Case,
  { decision, proof, assessment }: Attempt,
  gap: boolean,
  inside: (o: Observation) => boolean,
): Verdict {
  const check = c.accessibility;
  if (check?.required) {
    const scans = proof.filter((o) => o.began.binding.scan);
    if (!scans.length || !assessment || !same(assessment, decision)) return "BLOCKED";
    const label = scanExpectation(check),
      scope = scanScope(check);
    for (const o of scans) {
      if (!eligibleScan(c, o, decision, label) || !inside(o) || o.scan?.scope !== scope || o.scan.gap) {
        gap = true;
        continue;
      }
      const outcomes = new Set(o.scan.rules.filter((r) => r.rule === check.required).map((r) => r.outcome));
      if (outcomes.has("violation")) return "FAIL";
      if (outcomes.size !== 1 || !outcomes.has("passed")) gap = true;
    }
  }
  return gap ? "BLOCKED" : "PASS";
}
function revision(start: Start, c: Case, d: Decision, b: Batch) {
  if (d.rule === "Suggestion") return suggestionRevision(d, b);
  if (knownId(b.revision) && b.revision_source !== "unknown") return true;
  return (
    !!(Object.keys(start.unrecorded).length || b.revision_unconfigured) &&
    b.revision_source === "unknown" &&
    ["Current", "Ticket + Code"].includes(d.rule) &&
    !d.general &&
    (d.confirmed_intent ?? c.intent) !== "VERIFY FIX" &&
    !d.deployment_fix
  );
}
function consistent(s: State, c: Case, attempt: Attempt, a: Assessment, last: Batch) {
  const { decision: d, proof } = attempt;
  for (const o of proof) {
    const b = o.began.binding;
    if (!complete(o, a, o === proof.at(-1)) || !sameTarget(b, last) || !revision(s.start, c, d, b))
      return false;
    if (d.live && (!o.live_checked || !b.snapshot_id)) return false;
  }
  return true;
}
function transition(first: Observation, last: Observation) {
  return !!first.screenshot && first.screenshot !== last.screenshot && read(first);
}
function checked({ began, completed }: Observation) {
  const tried = began.ops.slice(0, completed + 1),
    at = tried.lastIndexOf("check");
  return at >= 0 && isPassive(tried.slice(at));
}
function examined(c: Case, d: Decision, proof: Observation[], a: Assessment) {
  if (a.viewed === undefined) return true;
  const series = d.intermittent?.visual;
  const needed = proof.filter((o, i) =>
    series ? o.screenshot : i === proof.length - 1 || (c.transition && i === 0),
  );
  return needed.every((o) => (a.viewed && o.covered !== "proof") || (!c.visual && !series && checked(o)));
}
function persistenceMatched(c: Case, last: Observation) {
  const target = c.persistence_target;
  const expected = c.persistence_value;
  return (
    !!target &&
    expected !== undefined &&
    last.journey?.some(
      (step) =>
        step.op === "check" &&
        step.route === last.route &&
        step.intent === target &&
        step.value === `text=${expected}`,
    )
  );
}
function modified(c: Case, o: Observation) {
  return (
    !o.error &&
    o.journey?.some(
      (step) =>
        step.intent === c.persistence_target &&
        step.route === o.route &&
        (["fill", "select"].includes(step.op) ||
          (step.op === "click" && Object.keys(o.began.binding.grants).length > 0)) &&
        o.began.ops.includes(step.op),
    )
  );
}
function verifiedField(c: Case, proof: Observation[], a: Assessment) {
  const last = proof.at(-1);
  const i = proof.findLastIndex((o) => o.began.ops.some((op) => op === "fill" || op === "select"));
  const edit = proof[i];
  if (
    !edit ||
    !last ||
    !edit.route ||
    edit.error ||
    edit.field?.phase !== "changed" ||
    edit.began.ops.length !== 1 ||
    last.field?.key !== edit.field.key ||
    last.route !== edit.route ||
    last.began.ops.length !== 1 ||
    last.began.ops[0] !== "check" ||
    !sameTarget(edit.began.binding, last.began.binding)
  )
    return false;
  if (c.pages.length && !c.pages.some((p) => pageRoute(p) === pageRoute(edit.route ?? ""))) return false;
  if (edit.route.split("/").includes(":id") && (!edit.record_match || !last.record_match)) return false;
  if ((edit.began.binding.frame && !edit.frame_key) || edit.frame_key !== last.frame_key) return false;
  const reopened = proof.slice(i + 1, -1).findLast((o) => !read(o));
  if (
    !reopened ||
    reopened.error ||
    reopened.route !== edit.route ||
    !["goto", "reload"].includes(reopened.began.ops.join())
  )
    return false;
  return a.conclusion === "contradiction"
    ? last.error === "check_failed" && last.field.phase === "different"
    : !last.error && last.field.phase === "match";
}
function persisted(c: Case, proof: Observation[], a: Assessment, strict: boolean) {
  if (!c.persistence) return true;
  if (strict) return verifiedField(c, proof, a);
  const changed = proof.findIndex((o) => modified(c, o));
  const last = proof.at(-1);
  if (changed < 0 || !last || !read(last) || !checked(last)) return false;
  const reloaded = proof
    .slice(changed + 1)
    .find((o) => o.began.ops.some((op) => op === "goto" || op === "reload"));
  if (!reloaded) return false;
  const pages = c.pages.map(pageRoute);
  if (pages.length && !pages.includes(pageRoute(last.route ?? ""))) return false;
  const first = proof[changed];
  if (!first || !sameTarget(first.began.binding, last.began.binding)) return false;
  if ([first, last].some((o) => o.route?.split("/").includes(":id") && !o.record_match)) return false;
  return a.conclusion === "contradiction"
    ? last.error === "check_failed" && persistenceMatched(c, last)
    : persistenceMatched(c, last);
}
function expectedHttpVerified(c: Case, proof: Observation[], a: Assessment) {
  if (!c.expected_http || a.conclusion !== "match") return true;
  const pages = c.pages.map(pageRoute);
  const hits = proof.filter((o) => o.counts?.http_expected);
  const [hit] = hits;
  return (
    hits.length === 1 &&
    hit?.counts?.http_expected === 1 &&
    hit.began.ops.length === 1 &&
    !isPassive(hit.began.ops) &&
    (!pages.length || pages.includes(pageRoute(hit.route ?? "")))
  );
}
function decisive(c: Case, d: Decision, proof: Observation[], a: Assessment) {
  const first = proof[0],
    last = proof.at(-1);
  if (
    !first ||
    !last ||
    c.blocked ||
    (c.intent === "UNCONFIRMED" && !d.confirmed_intent) ||
    (c.protected && !d.live) ||
    !d.verified ||
    !d.authorized
  )
    return false;
  if (!examined(c, d, proof, a) || (c.transition && !transition(first, last))) return false;
  if (d.rule === "Suggestion") {
    const { revision, build } = last.began.binding;
    return (
      hasEvidence(d) &&
      isDeepStrictEqual(a.confirmation, {
        revision,
        build,
        checkpoint: d.checkpoint,
        conditions: d.conditions,
        expected: d.expected,
      })
    );
  }
  return d.rule === "Current" || d.rule === "Ticket + Code";
}
export function grade(s: State, c: Case, attempt: Attempt, read: ReadImage) {
  const valid = images(attempt.proof, read);
  return { valid, verdict: valid ? assess(s, c, attempt) : ("BLOCKED" as const) };
}
function assess(s: State, c: Case, attempt: Attempt): Verdict {
  if (
    attempt.issued !== attempt.proof.length ||
    attempt.proof.some((o) => mismatched(s.events.slice(0, s.events.indexOf(o))))
  )
    return "BLOCKED";
  const { decision: d, proof, assessment: a } = attempt;
  const last = proof.at(-1);
  if (
    !a ||
    !last?.screenshot ||
    !imageDigest(last) ||
    a.batch !== last.began.binding.batch ||
    !decisive(c, d, proof, a) ||
    !persisted(c, proof, a, !!s.start.evidence_version) ||
    !expectedHttpVerified(c, proof, a) ||
    !supported(c, d, a, proof) ||
    !independent(d, proof, a) ||
    !consistent(s, c, attempt, a, last.began.binding)
  )
    return "BLOCKED";
  return a.conclusion === "contradiction" ? "FAIL" : passive(c, attempt);
}
export function imageDigest(o: Observation) {
  return o.screenshot_sha256 ?? o.after_sha256 ?? o.before_sha256;
}
export function validImage(o: Observation, read?: ReadImage) {
  if (o.image_gap || o.visual_gap || o.dimension_mismatch) return false;
  const digest = imageDigest(o);
  return !o.screenshot || (!!digest && (!read || read(o.screenshot, digest)));
}
function images(proof: Observation[], readImage: ReadImage) {
  const before = proof[0]?.screenshot;
  return proof.every((o) => {
    if (!validImage(o, readImage)) return false;
    if (o.last_clean && !readImage(o.last_clean[1])) return false;
    if (!o.diff_path) return true;
    return !!(
      before &&
      o.before_sha256 &&
      o.after_sha256 &&
      o.diff_sha256 &&
      readImage(before, o.before_sha256) &&
      readImage(o.diff_path, o.diff_sha256)
    );
  });
}
