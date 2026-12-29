import { pageRoute } from "../endpoints.ts";
import { MAX_RUN } from "../files.ts";
import { fence, fenceJson } from "../sanitize.ts";
import { exceeded } from "../stability.ts";
import { huntPage } from "./_hunt.ts";
import type { Evaluation } from "./_outcomes.ts";
import { activity, sessionActivity } from "./_state.ts";
import type { Batch, Entry, Observation, Session } from "./_types.ts";

function coverage({ results, s: { start } }: Evaluation) {
  const page = start.command === "bug-hunt" ? huntPage : pageRoute;
  const checked = new Set(results.filter((r) => r.verdict !== "BLOCKED").map((r) => r.c.id));
  const missing: string[] = [];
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
      if (!ids.some((id) => checked.has(id))) missing.push(`${text} uncovered`);
    return Object.fromEntries(linked);
  }
  return { criteria: links("criteria"), pages: links("pages"), missing };
}
function status({ results, s: { start }, review }: Evaluation, uncovered: number) {
  const covered = results.filter((r) => r.verdict !== "BLOCKED");
  const gaps = review.pending.size + review.unresolved.length;
  const causes = gaps ? [`${gaps} open gap(s)`] : [];
  if (start.command === "test") {
    if (uncovered) causes.push(`${uncovered} uncovered`);
    if (!start.criteria.length) causes.push("no criteria");
  }
  const verdict = results.some((r) => r.verdict === "FAIL")
    ? "FAIL"
    : covered.length < results.length || causes.length
      ? "BLOCKED"
      : "PASS";
  const detail = verdict === "BLOCKED" && causes.length ? ` · ${causes.join(", ")}` : "";
  return { command: start.command, verdict, label: label(start, verdict, detail) };
}
function label(start: Evaluation["s"]["start"], verdict: "PASS" | "FAIL" | "BLOCKED", detail: string) {
  if (start.command === "bug-hunt") {
    const labels = {
      PASS: "No confirmed defects found",
      BLOCKED: "Exploration blocked",
      FAIL: "Confirmed defects found",
    };
    return `Hunt Result ${labels[verdict]}${detail}`;
  }
  if (start.command === "run") return `Execution Scope ${verdict} · Ticket Not reassessed${detail}`;
  const count = start.outside_browser.length;
  return (
    "Ticket verdict " +
    verdict +
    detail +
    (verdict === "PASS" && count ? ` · ${count} outside-browser checks remaining` : "")
  );
}
function application(b: Batch) {
  if (b.revision_source === "unknown") return "Application revision unrecorded";
  const label = {
    config: "from config",
    user: "user-confirmed",
    declared: "declared, unverified",
    history: "history",
    observed: "observed",
  };
  return (
    "Application " +
    b.revision +
    " (" +
    (b.revision_source ? label[b.revision_source] : "source unrecorded") +
    ")"
  );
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
      `Batch ${b.batch} · ${application(b)} · ${o.completed}/${o.began.ops.length} · ${o.duration_ms} ms`,
    ),
  ];
  if (b.stability) rows.push(...describeStability(o));
  rows.push(...describeComparison(o));
  if (o.error) rows.push(fence(`Batch stopped (${o.error}). See skills/run/recovery.md.`));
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
function caseLines({ c, attempts, verdict, confirmed, missingImage }: Evaluation["results"][number]) {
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
  if (!a) rows.push("No attempt recorded.");
  else if (verdict === "BLOCKED") {
    const claim = a.claims.at(-1);
    if (claim && claim.binding.batch !== a.proof.at(-1)?.began.binding.batch)
      rows.push("Interrupted record. Never replay.");
    else if (missingImage) rows.push("Gap. A recorded screenshot is unavailable or changed.");
    else if (c.transition && a.assessment?.conclusion === "match" && !a.proof.at(-1)?.diff_path)
      rows.push("Gap. No saved pixel comparison for this transition. Keep the original evidence.");
    else
      rows.push(
        "Verify the Page, screenshot, assessment, activity, Start Check and deployment before grading.",
      );
  }
  if (a?.decision.intermittent)
    rows.push(`${a.proof.length}/${a.decision.intermittent.threshold} independent observations`);
  return rows.join("\n");
}
export function render(run: string, report: Evaluation) {
  const { s, review, results } = report,
    { start } = s;
  const scope = coverage(report);
  const summary = status(report, scope.missing.length);
  const advisories = Object.fromEntries(
    Object.entries(start.advisories).map(([key, kind]) => [
      `${key} ${kind}`,
      start.gaps[Number(key.slice(1)) - 1],
    ]),
  );
  const lines = [
    `# Run Report ${run}`,
    summary.label,
    ...results.map(caseLines),
    "## Scope",
    fenceJson({
      ticket: start.ticket,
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
    }),
    "## Journal",
    ...s.events.map((e, i) => `### ${run}:${i + 1} · ${e.kind}\n${event(e)}`),
  ];
  return { text: `${lines.join("\n\n").slice(0, MAX_RUN * 3)}\n`, summary };
}
