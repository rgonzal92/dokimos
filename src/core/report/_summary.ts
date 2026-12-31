import { capLines, evidenceText } from "../sanitize.ts";
import type { Evaluation } from "./_outcomes.ts";
import type { Batch, Start } from "./_types.ts";

export type ReportCounts = {
  total: number;
  passed: number;
  failed: number;
  blocked: number;
  attempts: number;
  open_gaps: number;
  uncovered: number;
  outside_browser: number;
};

export type ReportSummary = {
  command: Start["command"];
  verdict: "PASS" | "FAIL" | "BLOCKED";
  label: string;
  counts: ReportCounts;
};

export type CaseResult = Evaluation["results"][number];

export function safeSummaryText(text: string, limit = 240) {
  const collapsed = evidenceText(text).replace(/\s+/g, " ").trim();
  return collapsed ? capLines(collapsed, { maxLines: 1, maxChars: limit }) : "";
}

export function uniqueResults(results: CaseResult[]) {
  const seen = new Set<string>();
  const unique: CaseResult[] = [];
  for (const item of results) {
    if (seen.has(item.c.id)) continue;
    seen.add(item.c.id);
    unique.push(item);
  }
  return unique;
}

export function computeCounts(
  { results, s: { start }, review }: Evaluation,
  uncovered: number,
): ReportCounts {
  let passed = 0,
    failed = 0,
    blocked = 0,
    attempts = 0;
  for (const item of results) {
    attempts += item.attempts.length;
    if (item.verdict === "PASS") passed++;
    else if (item.verdict === "FAIL") failed++;
    else blocked++;
  }
  return {
    total: results.length,
    passed,
    failed,
    blocked,
    attempts,
    open_gaps: review.pending.size + review.unresolved.length,
    uncovered,
    outside_browser: start.outside_browser.length,
  };
}

export function isInconclusive({ results }: Evaluation, counts: ReportCounts) {
  if (counts.failed || !counts.blocked) return false;
  return results.some((r) => {
    if (r.verdict !== "BLOCKED") return false;
    const latest = r.attempts.at(-1);
    return latest?.assessment?.conclusion === "uncertain" || latest?.assessment?.decisive === false;
  });
}

export function formatCounts(c: ReportCounts) {
  const tries = `${c.attempts} attempt${c.attempts === 1 ? "" : "s"}`;
  return `Cases: ${c.total} total (${c.passed} PASS, ${c.failed} FAIL, ${c.blocked} BLOCKED; ${tries})`;
}

export function applicationRevision(b: Batch) {
  if (b.revision_source === "unknown") return "Application revision unrecorded";
  const source = {
    config: "from config",
    user: "user-confirmed",
    declared: "declared, unverified",
    history: "history",
    observed: "observed",
  };
  return `Application ${b.revision} (${b.revision_source ? source[b.revision_source] : "source unrecorded"})`;
}

export function blockerReason({ c, attempts, missingImage }: CaseResult) {
  const a = attempts.at(-1);
  if (!a) return "No attempt recorded.";
  if (a.fault?.category === "unknown")
    return (
      "Unknown fault. Reclassify case " +
      c.id +
      " attempt " +
      a.decision.attempt +
      " with independent evidence."
    );
  const claim = a.claims.at(-1);
  if (claim && claim.binding.batch !== a.proof.at(-1)?.began.binding.batch)
    return "Interrupted record. Never replay.";
  if (missingImage) return "Gap. A recorded screenshot is unavailable or changed.";
  if (c.transition && a.assessment?.conclusion === "match" && !a.proof.at(-1)?.diff_path)
    return "Gap. No saved pixel comparison for this transition. Keep the original evidence.";
  return "Verify the Page, screenshot, assessment, activity, Start Check and deployment before grading.";
}

export function priorFailures(attempts: CaseResult["attempts"]) {
  const notes: string[] = [];
  for (const a of attempts.slice(0, -1)) {
    const err = a.proof.find((o) => o.error)?.error ?? a.fault?.cause ?? "";
    const badAssess = a.assessment && a.assessment.conclusion !== "match" ? a.assessment.conclusion : "";
    if (!err && !badAssess) continue;
    const shot = a.proof.at(-1)?.screenshot ?? "";
    const reason = safeSummaryText(err || badAssess, 80);
    notes.push(
      `Attempt ${a.decision.attempt} (${reason}${shot ? `, evidence \`${safeSummaryText(shot, 140)}\`` : ""})`,
    );
  }
  return notes;
}

export function advisoryEntries(start: Start): [key: string, kind: string, text: string][] {
  return Object.entries(start.advisories).map(([key, kind]) => [
    key,
    kind,
    start.gaps[Number(key.slice(1)) - 1] ?? "",
  ]);
}
