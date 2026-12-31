import { hash } from "node:crypto";
import { join } from "node:path";
import type { Database } from "better-sqlite3";
import { readPng } from "../core/png.ts";
import {
  type Attempt,
  type Case,
  type Evaluation,
  ensure,
  imageDigest,
  type Rollout,
  type Start,
  scope,
  uncertainFrame,
} from "../core/report/index.ts";
import { runImage } from "../core/visual.ts";
import type { CaseEvidence } from "./findings.ts";
import { evaluateRun, readRun } from "./report.ts";

type Verdict = CaseEvidence["verdict"];
type Result = Evaluation["results"][number];
function images(run: string, workspace: string, a: Attempt, read: typeof readPng) {
  let remaining = 64 * 1024 * 1024;
  const digests: string[] = [];
  for (const o of a.proof)
    for (const [path, expected] of [
      [o.screenshot, imageDigest(o)],
      [o.last_clean?.[1], undefined],
    ]) {
      if (!path) continue;
      ensure(runImage(run, path), "Use original report images.");
      const bytes = read(join(workspace, path), { private: true, limit: remaining });
      remaining -= bytes.length;
      const digest = hash("sha256", bytes);
      if (expected && digest !== expected) return;
      digests.push(digest);
    }
  return digests;
}
function deployed(a: Attempt, r?: Rollout): CaseEvidence["deployment"] {
  const d = a.decision,
    b = a.proof[0]?.began.binding;
  if (!b) return;
  if (r && Object.keys(b.components).length) {
    const parts = r.components.filter((p) => Object.hasOwn(b.components, p.component));
    return {
      build: r.build,
      observed_ms: Math.min(...parts.map((p) => p.observed_ms)),
      correction: d.deployment_fix,
      revisions: b.components,
      linked_components: parts
        .filter((p) => p.correction === d.deployment_fix || p.links.includes(d.deployment_fix))
        .map((p) => p.component),
    };
  }
  const p = d.deployment;
  if (p && b.revision_source !== "config")
    return { build: b.build, observed_ms: p.observed_ms, correction: p.correction };
}
function claimScope(c: Case, a: Attempt) {
  return {
    scope: scope(c, a),
    components: c.dependencies,
    fix_components: c.fix_components,
    api: c.api ? JSON.stringify(c.api) : undefined,
    accessibility: c.accessibility?.required ? JSON.stringify(c.accessibility) : undefined,
  };
}
function evidence(
  start: Start,
  c: Case,
  a: Attempt,
  verdict: Verdict,
  digest: string,
  r?: Rollout,
): CaseEvidence {
  const { decision: d, assessment: claim, proof } = a;
  const first = proof[0],
    last = proof.at(-1);
  ensure(first && last && claim, "Missing recorded attempt.");
  const b = last.began.binding;
  return {
    run: claim.batch.slice(15),
    batch: claim.batch,
    case: c.id,
    route: last.route ?? "",
    pages: c.pages,
    ticket: start.ticket,
    screenshot: last.screenshot ?? "",
    digest,
    started_ms: first.began.at,
    finished_ms: last.began.at + last.duration_ms,
    verdict,
    intent: d.confirmed_intent ?? c.intent,
    expected: d.expected,
    actual: claim.actual,
    source: d.source,
    conditions: d.conditions,
    checkpoint: d.checkpoint,
    trigger: d.intermittent?.trigger,
    record: b.record,
    environment: b.environment,
    revision: b.revision,
    revision_source: b.revision_source ?? undefined,
    run_started_ms: start.started_ms,
    configured_revision: start.configured_revision,
    build: b.build,
    unrecorded: Object.keys(start.unrecorded),
    finding: claim.finding,
    ...claimScope(c, a),
    insufficient: uncertainFrame(a) || (!!c.persistence && !start.evidence_version),
    samples: d.intermittent?.threshold,
    deployment: deployed(a, r),
  };
}
function original(
  data: Record<string, unknown>[],
  s: Evaluation["s"],
  item: Result,
  a: Attempt,
  verdict: Verdict,
  r?: Rollout,
) {
  const raw = (e: unknown) => data[s.events.indexOf(e as (typeof s.events)[number])];
  const cases = data[0]?.cases as Record<string, unknown>[];
  return {
    start: data[0],
    case: cases.find((x) => x.id === item.c.id),
    decision: raw(a.decision),
    proof: a.proof.map(raw),
    assessment: raw(a.assessment),
    verdict,
    deployment: r ? raw(r) : null,
  };
}
function load(db: Database, workspace: string, run: string, read: typeof readPng, batch?: string) {
  const { s, results } = evaluateRun(db, run, workspace);
  const data = readRun(db, run),
    rows: CaseEvidence[] = [];
  for (const result of results)
    for (const [a, verdict] of result.assessed) {
      if (batch && a.assessment?.batch !== batch) continue;
      const r = Object.keys(a.proof[0]?.began.binding.components ?? {}).length
        ? s.deployments[a.epoch - 1]
        : undefined;
      const item = original(data, s, result, a, verdict, r);
      const hashes = verdict === "BLOCKED" ? undefined : images(run, workspace, a, read);
      const digest = hashes ? hash("sha256", JSON.stringify([item, hashes])) : "";
      const valid = digest && (batch || (result.verdict === verdict && result.attempts.at(-1) === a));
      rows.push(evidence(s.start, result.c, a, valid ? verdict : "BLOCKED", digest, r));
    }
  return rows;
}
export function evidenceSource(db: Database, workspace: string, read = readPng) {
  return {
    read: (batch: string) => load(db, workspace, batch.slice(15), read, batch)[0],
    loadRun: (run: string) => load(db, workspace, run, read),
  };
}
