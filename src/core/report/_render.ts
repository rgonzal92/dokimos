import { declaredPageRoute, pageRoute } from "../endpoints.ts";
import { MAX_RUN } from "../files.ts";
import { fence, fenceJson } from "../sanitize.ts";
import { exceeded } from "../stability.ts";
import { renderJiraComment } from "./_jira-comment.ts";
import type { Evaluation } from "./_outcomes.ts";
import { activity, sessionActivity } from "./_state.ts";
import {
  advisoryEntries,
  applicationRevision,
  blockerReason,
  computeCounts,
  formatCounts,
  isInconclusive,
  priorFailures,
  type ReportCounts,
  type ReportSummary,
  uniqueResults,
} from "./_summary.ts";
import type { Entry, Observation, Session } from "./_types.ts";

function huntPage(page: string) {
  const [, qualifier = "", route] = /^([^:/]+:)?(\/(?!\/).*)$/s.exec(page) ?? [];
  return route ? qualifier + declaredPageRoute(route) : page;
}

function coverage({ results, s: { start } }: Evaluation) {
  const page = start.command === "bug-hunt" ? huntPage : pageRoute;
  const checked = new Map(results.filter((r) => r.verdict !== "BLOCKED").map((r) => [r.c.id, r]));
  const missing: string[] = [];
  function credited(id: string, field: "criteria" | "pages", text: string) {
    const result = checked.get(id);
    if (!result) return false;
    const attempt = result.confirmed ?? result.attempts.at(-1);
    if (field === "criteria")
      return (
        (!start.evidence_version && result.c.criteria.length === 1) || attempt?.decision.expected === text
      );
    const route = attempt?.proof.at(-1)?.route;
    return !!route && page(route) === page(text);
  }
  function links(field: "criteria" | "pages") {
    const key = (text: string) => (field === "pages" ? page(text) : text);
    const rows = new Map<string, [label: string, ids: string[]]>();
    for (const text of start[field]) {
      const name = key(text);
      if (!rows.has(name)) rows.set(name, [text, []]);
    }
    for (const { c } of results)
      for (const name of new Set(c[field].map(key))) rows.get(name)?.[1].push(c.id);
    const linked = [...rows.values()].filter(([, ids]) => ids.length || start.command !== "run");
    for (const [text, ids] of linked)
      if (!ids.some((id) => credited(id, field, text))) missing.push(`${text} uncovered`);
    return Object.fromEntries(linked);
  }
  return { criteria: links("criteria"), pages: links("pages"), missing };
}
function status(report: Evaluation, counts: ReportCounts): ReportSummary {
  const { start } = report.s;
  const causes = counts.open_gaps ? [`${counts.open_gaps} open gap(s)`] : [];
  if (start.command === "test") {
    if (counts.uncovered) causes.push(`${counts.uncovered} uncovered`);
    if (counts.outside_browser) causes.push(`${counts.outside_browser} outside-browser checks remaining`);
    if (!start.criteria.length) causes.push("no criteria");
  }
  const verdict = counts.failed ? "FAIL" : counts.blocked || causes.length ? "BLOCKED" : "PASS";
  const detail = verdict === "BLOCKED" && causes.length ? ` · ${causes.join(", ")}` : "";
  const inconclusive = verdict === "BLOCKED" && isInconclusive(report, counts);
  return { command: start.command, verdict, label: label(start, verdict, detail, inconclusive), counts };
}
function label(
  start: Evaluation["s"]["start"],
  verdict: "PASS" | "FAIL" | "BLOCKED",
  detail: string,
  inconclusive = false,
) {
  if (start.command === "bug-hunt") {
    const labels = {
      PASS: "No confirmed defects found",
      BLOCKED: "Exploration blocked",
      FAIL: "Failed checks",
    };
    return `Hunt Result ${labels[verdict]}${detail}`;
  }
  if (start.command === "run") return `Execution Scope ${verdict} · Ticket Not reassessed${detail}`;
  const displayed = inconclusive ? "INCONCLUSIVE (stored: BLOCKED)" : verdict;
  const heading = !start.ticket && start.request ? "Request verdict " : "Ticket verdict ";
  return heading + displayed + detail;
}
function describeStability(o: Observation) {
  const result = o.stability;
  const lines = [];
  if (!result || result.gap) lines.push(`Stability Gap — ${result?.gap ?? "missing measurement"}.`);
  if (result && exceeded(result)) lines.push("Stability limit exceeded. Review the measured action.");
  return lines;
}
function describeComparison(o: Observation) {
  const rows = [];
  if (o.image_gap) rows.push("Gap. The screenshot could not be verified when recorded.");
  if (o.dimension_mismatch) rows.push("Gap. Transition screenshots have different dimensions.");
  if (o.visual_gap) rows.push("Gap. The transition screenshots could not be compared safely.");
  if (o.diff_path) {
    rows.push(`Visual comparison changed ${o.changed_pixels} of ${o.total_pixels} pixels.`);
    if (!o.changed_pixels)
      rows.push("Checkpoint result — no visual change observed between transition checkpoints.");
  }
  return rows;
}
function beside(e: Observation | Session) {
  const rows = [
    ...(e.dialogs ?? []).map((text) => `Dialog ${text}`),
    ...(e.tabs ?? []).map((text) => `Opened ${text}`),
  ];
  if (e.stop_screenshot) rows.push(fence(`Stop picture for the user only: ${e.stop_screenshot}`));
  if (e.raw_console) rows.push("Private console evidence saved separately in console-raw.jsonl.");
  return rows;
}
function observed(o: Observation) {
  const b = o.began.binding;
  const rows = [
    fence(
      `Batch ${b.batch} · ${applicationRevision(b)} · ${o.completed}/${o.began.ops.length} · ${o.duration_ms} ms`,
    ),
  ];
  if (b.stability) rows.push(...describeStability(o));
  rows.push(...describeComparison(o));
  if (o.error) rows.push(fence(`Batch stopped (${o.error}). See skills/run/SKILL.md.`));
  if (o.covered === "frame") rows.push("A frame that could not be checked is covered in the screenshot.");
  if (o.covered === "proof") rows.push("The checked control is covered in the screenshot.");
  rows.push(...beside(o));
  if (o.generation) rows.push(`Independent generation ${o.generation}`);
  rows.push(
    fenceJson({
      route: o.route,
      ops: o.began.ops,
      counts: o.counts,
      screenshot: o.screenshot,
      diff_path: o.diff_path,
      changed_pixels: o.changed_pixels,
      total_pixels: o.total_pixels,
      changed_bbox: o.changed_bbox,
      dimension_mismatch: o.dimension_mismatch,
      last_clean: o.last_clean,
      api: o.api,
      scan: o.scan ?? (b.scan ? { gap: "unavailable" } : undefined),
      stability: o.stability,
      activity: activity(o),
      diagnostics: o.diagnostics,
      dropped: o.dropped,
      errors_observed: o.errors_observed,
    }),
  );
  return rows.join("\n");
}
function opened(e: Session) {
  const rows = [
    `Start Check at ${e.route ?? "unknown Page"}`,
    `matched ${e.matched.join(", ") || "nothing"}`,
  ];
  if (e.missing.length) rows.push(`differs ${e.missing.join(", ")}`);
  for (const [name, label] of Object.entries(e.labels)) rows.push(`${name} ${label}`);
  if (e.error) rows.push(e.error);
  const { counts, diagnostics, dropped, errors_observed } = e;
  return [
    fence(rows.join(" · ")),
    ...beside(e),
    fenceJson({ counts, activity: sessionActivity(e), diagnostics, dropped, errors_observed }),
  ].join("\n");
}
function event(e: Entry) {
  switch (e.kind) {
    case "observation":
      return observed(e);
    case "start":
      return `Started ${e.started_ms}`;
    case "finish":
      return e.active
        ? "Imported unfinished history"
        : "Run finished. Journal and replay restrictions preserved.";
    case "batch":
      return fenceJson({
        batch: e.batch,
        case: e.case,
        attempt: e.attempt,
        record: e.record,
        revision: e.revision,
        stability: e.stability,
        components: e.components,
      });
    case "began":
      return `Began ${e.binding.batch}`;
    case "session":
      return opened(e);
    case "refresh-jira":
      return "Refreshed Jira criteria";
    default:
      return fence(JSON.stringify(e), { maxChars: 65536 });
  }
}
function caseLines(item: Evaluation["results"][number]) {
  const { c, attempts, verdict, confirmed } = item;
  const rows = [
    `## ${c.id} · ${verdict}`,
    fenceJson({ intent: c.intent, criteria: c.criteria, pages: c.pages, prerequisites: c.prerequisites }),
  ];
  if (confirmed) rows.push(`Finding ${confirmed.assessment?.finding || `for ${c.id}`}`);
  const a = attempts.at(-1);
  if (a) {
    const { decision, assessment } = confirmed ?? a;
    rows.push(
      fenceJson({
        attempt: decision.attempt,
        rule: decision.rule,
        source: decision.source,
        expected: decision.expected,
        actual: assessment?.actual,
        explanation: assessment?.explanation,
        batch: assessment?.batch,
        picture_opened: assessment?.viewed,
        resume: decision.resume,
      }),
    );
  }
  if (!a || verdict === "BLOCKED") rows.push(blockerReason(item));
  const prior = priorFailures(attempts);
  if (prior.length) rows.push(`Prior failure evidence preserved: ${prior.join("; ")}`);
  if (a?.decision.intermittent)
    rows.push(`${a.proof.length}/${a.decision.intermittent.threshold} independent observations`);
  return rows.join("\n");
}
function scopeBlock(report: Evaluation, scope: ReturnType<typeof coverage>, counts: ReportCounts) {
  const {
    s: { start },
    review,
  } = report;
  const advisories = Object.fromEntries(
    advisoryEntries(start).map(([key, kind, gap]) => [`${key} ${kind}`, gap || undefined]),
  );
  return fenceJson({
    ticket: start.ticket || (start.request ? "Request (no ticket)" : ""),
    ...(start.request ? { request: start.request } : {}),
    totals: counts,
    criteria: scope.criteria,
    pages: scope.pages,
    Uncovered: scope.missing,
    selected: start.selected,
    Exclusions: start.exclusions,
    "Outside-Browser Checks": start.outside_browser,
    Advisories: advisories,
    "Questions and Gaps": Object.fromEntries(review.unresolved),
    "Unresolved activity": [...review.pending],
    "Incidental activity": [...review.incidental],
    "Deployment Gaps": start.unrecorded,
    "Next actions": start.actions,
  });
}
export function render(run: string, report: Evaluation) {
  const { s, results } = report;
  const scope = coverage(report);
  const normalized = { ...report, results: uniqueResults(results) };
  const counts = computeCounts(normalized, scope.missing.length);
  const summary = status(normalized, counts);
  const lines = [
    `# Run Report ${run}`,
    summary.label,
    formatCounts(counts),
    ...results.map(caseLines),
    "## Scope",
    scopeBlock(report, scope, counts),
    "## Journal",
    ...s.events.map((e, i) => `### ${run}:${i + 1} · ${e.kind}\n${event(e)}`),
  ];
  return {
    text: `${lines.join("\n\n").slice(0, MAX_RUN * 3)}\n`,
    summary,
    jiraComment: renderJiraComment(run, normalized, summary, scope.missing),
  };
}
