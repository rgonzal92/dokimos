import { join } from "node:path";
import { isDeepStrictEqual } from "node:util";

type Database = ReturnType<typeof connectLedger>;

import { authorizer } from "../../browser/approval.ts";
import { type Evidence, emptyTicket, type JiraNotice, jiraNotice } from "../../core/jira-notice.ts";
import { privateFolder, publishText } from "../../core/private.ts";
import type { Runner } from "../../core/remote.ts";
import {
  checkHuntScope,
  ensure,
  identifier,
  inputs,
  render,
  type Start,
  validateStart,
} from "../../core/report/index.ts";
import { fetchVersions } from "../../gitlab/client.ts";
import { criteriaConfigured, readTicket } from "../../jira/client.ts";
import { type connectLedger, runLedger, write } from "../../store/db.ts";
import { isOwnedRecord } from "../../store/records.ts";
import { evaluateRun, finishRun, record, startRun } from "../../store/report.ts";
import { environment, type Options } from "../../store/report-admission.ts";

export function ticketSnapshot(criteria: string[], ticket: ReturnType<typeof readTicket>): Evidence {
  if (ticket.failed) return emptyTicket("unavailable");
  if (ticket.partial) return emptyTicket("partial");
  if (!ticket.site) return emptyTicket("unverifiable");
  return {
    snapshot: {
      site: ticket.site,
      claims: ticket.claims.filter((c) => c.status !== "Lead" && criteria.includes(c.expected)),
      inferred: {},
    },
  };
}
export function snapshot(
  workspace: string,
  start: Pick<Start, "ticket" | "criteria">,
  run?: Runner,
): Evidence {
  const jira = settings(workspace)?.jira;
  if (!jira) return emptyTicket("unavailable");
  if (!start.ticket || !criteriaConfigured(start.ticket, jira)) return emptyTicket("skipped");
  try {
    return ticketSnapshot(start.criteria, readTicket(start.ticket, jira, undefined, { run, workspace }));
  } catch {
    return emptyTicket("unavailable");
  }
}
function settings(workspace: string) {
  try {
    return environment(workspace);
  } catch {
    return;
  }
}
function history(cfg: ReturnType<typeof settings>, read = fetchVersions) {
  try {
    if (cfg?.gitlab.components.length) return read(cfg);
  } catch {
    return;
  }
}
export type StartServices = {
  build?: () => string;
  now?: () => number;
  versions?: typeof fetchVersions;
  jira?: Runner;
};
export function startContext(workspace: string, services: StartServices = {}) {
  const now = services.now ?? Date.now;
  const at = now();
  const build = (services.build ?? buildHash)();
  const cfg = settings(workspace);
  const versions = history(cfg, services.versions);
  return { workspace, build, cfg, services, at, now, versions };
}
function verify(context: ReturnType<typeof startContext>, start: Start) {
  const now = context.now();
  const { cfg, build, services, workspace, at } = context;
  ensure(
    build === (services.build ?? buildHash)() && isDeepStrictEqual(cfg, settings(workspace)),
    "Settings or build changed during start.",
  );
  ensure(
    at <= now &&
      start.versions.every(
        (p) =>
          p.observed_ms >= at &&
          p.observed_ms <= now &&
          cfg &&
          p.environment === cfg.app.base_url &&
          cfg.gitlab.components.some((c) => c.id === p.component),
      ),
    "Missing or stale deployment during start.",
  );
}
export function startPlan(data: unknown, context: ReturnType<typeof startContext>, fresh?: Evidence) {
  const start = validateStart(data);
  const { workspace, at, versions } = context;
  const evidence = fresh ?? snapshot(workspace, start, context.services.jira);
  start.jira = evidence.snapshot;
  start.versions = versions?.components ?? [];
  start.unrecorded = versions?.unrecorded ?? {};
  return (db: Database, run: string) =>
    write(db, () => {
      verify(context, start);
      const opened = startRun(db, run, start, workspace, () => at);
      if (versions && start.cases.some((c) => start.selected.includes(c.id) && c.dependencies.length))
        record(
          db,
          run,
          { kind: "deployment", reason: "start", components: [] },
          { workspace, history: versions },
        );
      return { opened, evidence };
    });
}
export function completedCases({ results }: ReturnType<typeof evaluateRun>) {
  return results.filter((r) => r.verdict !== "BLOCKED").map((r) => r.c);
}
function options(db: Database, workspace: string, rollout: boolean): Options {
  return {
    workspace,
    ticket: (start) => snapshot(workspace, start),
    history: rollout ? history(settings(workspace)) : undefined,
    authorize: authorizer(
      workspace,
      () => environment(workspace),
      (runId, recordId) => !!isOwnedRecord(db, runId, recordId),
    ),
  };
}
function explain(notice?: JiraNotice) {
  if (!notice) return "";
  const messages = {
    partial: "Jira evidence incomplete.",
    unavailable: "Jira evidence unavailable.",
    unverifiable: "Could not verify the Jira issue.",
    skipped: "Jira check skipped.",
    pasted: "A pasted Jira issue cannot establish a rule.",
    conflict: "Trusted Jira criteria conflict.",
    no_match: "No applicable trusted Jira criterion matched.",
    citation_changed: "The Jira citation changed.",
  };
  const { retired, ...issues } = notice;
  const reasons = Object.keys(issues) as (keyof typeof messages)[];
  const warning = reasons.length
    ? ` ${reasons.map((reason) => messages[reason]).join(" ")} Confirm the expected result.`
    : "";
  return retired
    ? warning +
        ` Retired ${retired} Ticket + Code expectation${retired === 1 ? "" : "s"}. Start a new test to recompute.`
    : warning;
}
function append(db: Database, run: string, data: unknown, workspace: string, services: StartServices) {
  const first = Array.isArray(data) ? data[0] : data;
  if (first && typeof first === "object" && (first as { kind?: unknown }).kind === "start") {
    const [e] = inputs(data);
    ensure(e?.kind === "start", "Missing report entry.");
    checkHuntScope(e);
    const context = startContext(workspace, services);
    const { opened: start, evidence } = startPlan(e, context)(db, run);
    const n = start.selected.length;
    return (
      `Recorded start for ${run} (${n} selected case${n === 1 ? "" : "s"}, entry 1, started_ms ${start.started_ms}).` +
      explain(jiraNotice(evidence, start)) +
      Object.values(context.versions?.notes ?? {})
        .map((note) => `\n${note}`)
        .join("")
    );
  }
  const rollout = !!first && typeof first === "object" && (first as { kind?: unknown }).kind === "deployment";
  if (rollout)
    ensure(
      (first as { reason?: unknown }).reason !== "start",
      "Use deployment change or resume after the start.",
    );
  const { batch, entry, jira_notice, group } = record(db, run, data, options(db, workspace, rollout));
  if (batch) return batch;
  const e = group[0];
  ensure(e, "Missing report entry.");
  if (group.length > 1)
    return `Recorded ${group.length} reviews (entries ${entry - group.length + 1}–${entry}).`;
  const detail = "case" in e ? ` for ${e.case} attempt ${e.attempt}` : "";
  return `Recorded ${e.kind}${detail} (entry ${entry}).${explain(jira_notice)}`;
}
function show(db: Database, run: string, workspace: string, finish: boolean, concise: boolean) {
  if (finish) write(db, () => finishRun(db, run));
  const result = evaluateRun(db, run, workspace);
  const { text, summary, jiraComment } = render(run, result);
  const path = `.dokimos/runs/${run}/report.md`;
  const jiraPath = `.dokimos/runs/${run}/jira-comment.md`;
  const closed = result.s.last?.kind === "finish" && !result.s.last.active;
  const writeJira = closed && !(result.s.start.request && !result.s.start.ticket);
  let target = path;
  try {
    privateFolder(join(workspace, ".dokimos/runs", run), true);
    const backup = publishText(join(workspace, path), text);
    target = jiraPath;
    const jiraBackup = writeJira ? publishText(join(workspace, jiraPath), jiraComment, false) : "";
    if (concise)
      return JSON.stringify({
        ...summary,
        path,
        jira_comment_path: writeJira ? jiraPath : undefined,
        published: true,
        backup: backup || undefined,
        jira_backup: jiraBackup || undefined,
      });
    return (
      text +
      (backup ? `Previous report preserved in ${backup}.\n` : "") +
      (jiraBackup ? `Previous Jira draft preserved in ${jiraBackup}.\n` : "")
    );
  } catch (error) {
    if (!closed) throw error;
    throw new Error(
      `Run ${run} is already closed. Could not publish ${target}. Run report ${run} to regenerate it. Do not repeat browser steps.`,
    );
  }
}
function parseJson(text: string) {
  ensure(Buffer.byteLength(text) <= 65536, "Use at most 64 KiB of JSON.");
  try {
    return JSON.parse(text) as unknown;
  } catch {
    throw new Error("Use valid JSON for the report entry.");
  }
}
export async function report(
  args: string[],
  input: string,
  workspace = process.cwd(),
  open = runLedger,
  services: StartServices = {},
) {
  const [run, action, value] = args;
  const concise = action === "--finish" && args.length === 3 && value === "--summary-only";
  ensure(
    run &&
      (args.length === 1 ||
        concise ||
        (action === "--record" && args.length === 3) ||
        (action === "--finish" && args.length === 2)),
    "Use report RUN [--record JSON | --finish [--summary-only]].",
  );
  identifier(run);
  const data = value === undefined || concise ? undefined : parseJson(value === "-" ? input : value);
  if (data && typeof data === "object" && "kind" in data && data.kind === "plan")
    return preview(data, previewContext(workspace));
  const { db, close } = open(workspace);
  try {
    return data === undefined
      ? show(db, run, workspace, action === "--finish", concise)
      : append(db, run, data, workspace, services);
  } finally {
    close();
  }
}
export { finding } from "./_finding.ts";

import { buildHash } from "../../core/build.ts";
import { preview } from "../../core/report/index.ts";
import { citations } from "../../store/plans.ts";

function previewContext(workspace: string) {
  let revision = "",
    base_url = "";
  try {
    ({ revision, base_url } = environment(workspace).app);
  } catch {}
  return {
    revision,
    environment: base_url,
    now: Date.now(),
    build: buildHash(),
    verify: citations(workspace),
  };
}
