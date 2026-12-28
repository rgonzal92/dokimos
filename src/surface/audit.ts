import { readdirSync } from "node:fs";
import { join, resolve } from "node:path";
import { buildHash, shippedFiles } from "../core/build.ts";
import { loadConfig } from "../core/config.ts";
import { readAllowlist, readRegular } from "../core/files.ts";
import {
  active,
  decode,
  type Evaluation,
  evaluate,
  identifier,
  type Observation,
  validateSaved,
} from "../core/report/index.ts";
import { mask } from "../core/sanitize.ts";
import { ledgerAudit, mapAudit } from "../store/audit.ts";
import { proofReader } from "../store/report.ts";
import { readUsage } from "../store/usage.ts";
import { VERSION } from "../version.ts";

type Counts = Record<string, number>;
function count(out: Counts, key: string, amount = 1) {
  out[key] = (out[key] ?? 0) + amount;
}
function words(names: string) {
  return new Set(names.trim().split(/\s+/));
}
const errors = words(
  "ok preflight wait_timeout check_failed read_interrupted execution safety prerequisite cropped",
);
const metrics =
  words(`console page http http_failed graphql_checked graphql_errors graphql_incomplete graphql_during_load
approved_notice frame_load_incomplete incomplete_requests incomplete_failed incomplete_pending
incomplete_unsupported_content incomplete_unreadable_json incomplete_unexpected_shape incomplete_reading
incomplete_unknown unassigned_console unassigned_page unassigned_http unassigned_graphql popup popup_blob_seen
dialog download external_navigation`);
const kinds = words(
  "console notice page http graphql unassigned_console unassigned_page unassigned_http unassigned_graphql",
);
const reasons = new Set([
  "none",
  "transport failure",
  "HTTP failure",
  "unsupported_content",
  "unreadable_json",
  "unexpected_shape",
  "errors",
  "response",
  "reading at cutoff",
  "pending at cutoff",
]);
const phases = new Set([
  "background",
  "page load",
  "batch before actions",
  "snapshot",
  "snapshot, no action",
  "idle",
]);
function bucket(set: Set<string>, key: unknown) {
  return typeof key === "string" && set.has(key) ? key : "other";
}

function diagnostic({ kind, phase, reason = "none" }: Record<string, string | number>) {
  let when = bucket(phases, phase);
  if (/^step (?:[1-9]|1\d|20)$/.test(String(phase))) when = "step";
  if (/^evidence after (?:[0-9]|1\d|20) completed steps$/.test(String(phase))) when = "evidence";
  return [bucket(kinds, kind), bucket(reasons, reason), when].join("/");
}

function checks(out: Counts, event: Observation, report: Evaluation, outcome: string) {
  const attempted = event.completed + Number(event.error && event.error !== "preflight" ? 1 : 0);
  const batch = event.began.binding;
  if (event.began.ops.slice(0, attempted).includes("check")) count(out, `ui/${outcome}`);
  const c = report.s.start.cases.find((c) => c.id === batch.case);
  if (c?.api && batch.verify_api) {
    const status = event.api?.status;
    const api = !status || event.api?.gap ? "gap" : c.api.status === status ? "match" : "mismatch";
    count(out, `api/${api}`);
  }
  if (c?.accessibility && batch.scan) {
    if (!event.scan || event.scan.gap) count(out, "accessibility/gap");
    else for (const rule of event.scan.rules) count(out, `accessibility/${rule.outcome}`);
  }
}

function observed(report: Evaluation) {
  const observations: Counts = {},
    diagnostics: Counts = {},
    counts: Counts = {},
    results: Counts = {};
  let steps_sent = 0,
    steps_completed = 0,
    diagnostics_dropped = 0;
  for (const claim of report.s.claims.values()) steps_sent += claim.ops.length;
  for (const e of report.s.observed.values()) {
    const outcome = bucket(errors, e.error || "ok");
    count(observations, outcome);
    checks(results, e, report, outcome);
    steps_completed += e.completed;
    diagnostics_dropped += e.dropped;
    for (const row of e.diagnostics) count(diagnostics, diagnostic(row));
    for (const [key, value] of Object.entries(e.counts ?? {})) count(counts, bucket(metrics, key), value);
  }
  return {
    observations,
    steps_completed,
    steps_sent,
    diagnostics_dropped,
    diagnostics,
    counts,
    ...(Object.keys(results).length ? { checks: results } : {}),
  };
}

function summary(report: Evaluation) {
  const decisions: Counts = {},
    batches: Counts = {},
    faults: Counts = {},
    assessments: Counts = {};
  let reviews = 0;
  for (const event of report.s.events) {
    if (event.kind === "decision") count(decisions, event.rule);
    if (event.kind === "batch") count(batches, event.revision_source ?? "unknown");
    if (event.kind === "fault") count(faults, event.category);
    if (event.kind === "review") reviews++;
  }
  for (const result of report.results) {
    for (const attempt of result.attempts)
      if (attempt.assessment) count(assessments, result.assessed.get(attempt) ?? "BLOCKED");
  }
  return {
    status: "readable",
    decisions,
    batches,
    assessments,
    faults,
    reviews,
    rollouts: report.s.deployments.length,
    ...observed(report),
  };
}

function latestRun(ledger: ReturnType<typeof ledgerAudit>, workspace: string, run?: string) {
  if (!ledger.events || !ledger.latest)
    return { status: ledger.status === "missing" && !run ? "none" : ledger.status };
  try {
    identifier(ledger.latest);
    const entries = ledger.events.map(decode);
    validateSaved(entries, ledger.latest);
    return summary(evaluate(active(entries), proofReader(workspace, ledger.latest)));
  } catch {
    return { status: "invalid" };
  }
}

function failure(error: unknown) {
  return (error as NodeJS.ErrnoException).code === "ENOENT" ? "missing" : "unsafe";
}
function config(path: string) {
  try {
    const cfg = loadConfig(path, { safe: true });
    const { shared, headless, settle_timeout_seconds, wait_timeout_seconds, keep_raw_console } = cfg.browser;
    const repo_roles: Counts = {};
    for (const repo of cfg.repos) count(repo_roles, repo.role);
    return {
      status: "readable",
      repos: cfg.repos.length,
      repo_roles,
      browser: { shared, headless, settle_timeout_seconds, wait_timeout_seconds, keep_raw_console },
      gitlab_components: cfg.gitlab.components.length,
      jira_project_key: !!cfg.jira.project_key,
      jira_acceptance_criteria_field: !!cfg.jira.acceptance_criteria_field,
      standing_approval: !!cfg.standing_approval,
      counted_controls: cfg.counted_controls.length,
      field_state: !!cfg.field_state,
    };
  } catch (error) {
    return { status: failure(error) };
  }
}
function grant(name: string) {
  try {
    return { status: "readable", entries: readAllowlist(name).size };
  } catch (error) {
    return {
      status:
        error instanceof Error && error.message.startsWith("Invalid grant") ? "invalid" : failure(error),
      entries: 0,
    };
  }
}
function build() {
  try {
    return buildHash();
  } catch {
    return "unavailable";
  }
}

function detail(workspace: string, folder: string, database: ReturnType<typeof mapAudit>, run?: string) {
  const ledger = ledgerAudit(join(folder, "ledger.db"), run);
  const schema_placeholders = {
    nav_macros: "unbuilt",
    "pages.last_tested_ms": "unbuilt",
    row_list_locators: "excluded_by_design",
  };
  return JSON.stringify({
    version: VERSION,
    build: build(),
    installed: !!process.env.CLAUDE_PLUGIN_DATA,
    database: { ...database, counts: { ...database.counts, ...ledger.findings }, schema_placeholders },
    plans: ledger.plans,
    usage: readUsage(join(folder, "usage.json"), ledger.latest ?? run) ?? "unrecorded",
    latest_run: latestRun(ledger, workspace, run),
    workspace: config(join(folder, "config.toml")),
    grants: { "jira.allow": grant("jira.allow"), "console.allow": grant("console.allow") },
  });
}

export async function audit(args: string[], workspace = process.cwd()) {
  const verbose = args.includes("--detail");
  const params = args.toSpliced(args.indexOf("--detail"), verbose ? 1 : 0);
  if (!verbose && params[0] === "--run") throw new Error("Use --run with audit --detail.");
  if (params.length && (params.length !== 2 || params[0] !== "--run"))
    throw new Error("Use audit [--detail [--run RUN]].");
  const run = params[1];
  if (run !== undefined) {
    try {
      identifier(run);
    } catch {
      throw new Error("Invalid run ID.");
    }
  }
  const folder = join(workspace, ".dokimos");
  const db = mapAudit(join(folder, "map.db"), verbose);
  if (verbose) return detail(workspace, folder, db, run);
  const prefix = `version=${VERSION} status=${db.status}`;
  if (!db.counts) throw new Error(prefix);
  const { files, pages, controls, hits, repairs, a11y_regressed } = db.counts;
  return (
    `${prefix} files=${files} pages=${pages} controls=${controls} hits=${hits} repairs=${repairs}` +
    (a11y_regressed ? ` a11y_regressed=${a11y_regressed}` : "")
  );
}

const names = words(`.dokimos/config.toml counted.allow effects.allow jira.allow knowledge.allow console.allow
console-raw.jsonl report.jsonl GLOSSARY.md tsconfig.json jsconfig.json map.db ledger.db
Component-to-Backend parameter-compatible fault.independent_evidence independent_evidence
review.item review.source review.reference review.evidence review.acknowledged review.resolved
start.cases[].criteria start.cases[].id plan.cases[].id start.pages start.selected start.cases
decision.expected decision.source decision.checkpoint decision.note decision.attempt
batch.revision batch.record batch.attempt batch.visit assessment.actual assessment.conclusion`);
const fields = words("batch.build decision.case decision.live batch.case assessment.case fault.case");
const labels = words(`schema_placeholders pages.last_tested_ms row_list_locators source_seeded_locators
browser_verified_locators verified_fixed_findings jira_acceptance_criteria_field console.allow jira.allow
settle_timeout_seconds wait_timeout_seconds keep_raw_console frame_load_incomplete incomplete_requests
incomplete_unsupported_content incomplete_unreadable_json incomplete_unexpected_shape unassigned_console unassigned_graphql`);

function publicSource() {
  const root = resolve(import.meta.dirname, "../..");
  const files = new Set<string>(),
    lines = new Set<string>();
  const paths = ["GLOSSARY.md", "scripts/check-env"];
  try {
    paths.push(
      ...shippedFiles(root).filter((path) => !path.startsWith("dist/") && path !== "package-lock.json"),
    );
    paths.push(
      ...readdirSync(join(root, "docs/adr"))
        .filter((file) => file.endsWith(".md"))
        .map((file) => `docs/adr/${file}`),
    );
  } catch {
    // An incomplete install can only exempt verified source.
  }
  for (const file of paths) {
    try {
      const text = readRegular(join(root, file), { limit: 1_000_000, private: false }).toString("utf8");
      files.add(file);
      for (const line of text.split("\n")) lines.add(line.trim());
    } catch {
      // Missing, linked and unreadable files are never approved.
    }
  }
  return { files, lines };
}

const site = /\b(?:\d{1,3}\.){3}\d{1,3}\b|:\/\/|@[\w.-]+|\b[\w-]{1,63}\.[a-z]{2,63}\b/iu;
const pathPattern = /\/home\/|\/users\/|~\/|\\users\\/i;
const privateId = /\b[\w-]{20,}\b|\b\d{8,}\b/;
const token =
  /(?<![^\s("'\x60])[\w./-]+(?:\[(?:\d{1,5}|\.{3})?\][\w.-]*)*(?<!\.)(?::\d{1,5}(?:-\d{1,5})?)?(?=[.,;:!?)"'\x60]*(?:\s|$))/g;
const release =
  /(?<![^\s("'\x60])(?:Dokimos |version=)\d{1,4}(?:\.\d{1,4}){2} (?:build=[0-9a-f]{64}|commit=[0-9a-f]{40})(?=[.,;:!?)"'\x60]*(?:\s|$))/g;

function review(line: string, files: Set<string>) {
  const rest = line
    .replace(release, " ")
    .replace(
      /"version"\s*:\s*"\d{1,4}(?:\.\d{1,4}){2}"\s*,\s*"build"\s*:\s*"[0-9a-f]{64}"(?=[,}])|"last_synced_ms"\s*:\s*1\d{12}(?=[,}])|\bpages\.last_tested_ms=unbuilt\b/g,
      " ",
    )
    .replace(/"([\w.]+)"(?=\s*:)/g, (all, key) => (labels.has(key) ? " " : all))
    .replace(
      /(?<=Invalid )[a-z_]+\.[a-z_]+(?=\. Supply )|(?<!\S)[a-z_]+\.[a-z_]+(?= is required\. Supply )/g,
      (key) => (fields.has(key) ? " " : key),
    )
    .replace(/(?<!\S)--paste @file(?=[.,;:!?]*(?:\s|$))/g, " ")
    .replace(token, (value) => {
      const name = value.replace(/\[[^\]]+\]/g, "[]");
      return names.has(name) || files.has(name.split(":")[0] ?? "") ? " " : value;
    });
  const issues = [];
  if (site.test(rest)) issues.push("address");
  if (pathPattern.test(rest)) issues.push("path");
  if (privateId.test(rest)) issues.push("identifier");
  if (mask(line) !== line) issues.push("secret");
  return issues;
}

export function debrief(input: string) {
  if (!input.trim() || input.length > 65536) throw new Error("Review a draft of 1 to 65536 characters.");
  const { files, lines } = publicSource();
  const flagged = [];
  for (const [i, line] of input.split(/\r\n?|\n/).entries()) {
    const stripped = line.trim();
    if (lines.has(stripped) || lines.has(stripped.replace(/^\d{1,5}(?::|\s)\s*/, ""))) continue;
    const issues = review(line, files);
    if (issues.length) flagged.push(`Review line ${i + 1} for private details. Found ${issues.join(", ")}.`);
  }
  if (flagged.length) throw new Error(flagged.join("\n"));
  return "No pattern matched. Complete a manual review before sharing.";
}
