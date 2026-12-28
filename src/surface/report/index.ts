import { join } from "node:path";

type Database = ReturnType<typeof connectLedger>;

import { authorizer } from "../../browser/approval.ts";
import { privateFolder, publishText } from "../../core/private.ts";
import {
  ensure,
  identifier,
  inputs,
  render,
  type Start,
  type Ticket,
  validateStart,
} from "../../core/report/index.ts";
import { fetchVersions } from "../../gitlab/client.ts";
import { criteriaConfigured, readTicket } from "../../jira/client.ts";
import { type connectLedger, runLedger, write } from "../../store/db.ts";
import { evaluateRun, finishRun, record, startRun } from "../../store/report.ts";
import { environment, type Options } from "../../store/report-admission.ts";

export function snapshot(workspace: string, start: Pick<Start, "ticket" | "criteria">): Ticket {
  const empty = { site: "", claims: [], inferred: {} };
  if (!start.ticket) return empty;
  try {
    const { jira } = environment(workspace);
    if (!criteriaConfigured(start.ticket, jira)) return empty;
    const { site, claims } = readTicket(start.ticket, jira);
    return {
      site,
      claims: claims.filter((c) => c.status !== "Lead" && start.criteria.includes(c.expected)),
      inferred: {},
    };
  } catch {
    return empty;
  }
}
function history(workspace: string) {
  try {
    const cfg = environment(workspace);
    if (cfg.gitlab.components.length) return fetchVersions(cfg);
  } catch {
    return;
  }
}
export function startPlan(
  db: Database,
  run: string,
  data: unknown,
  workspace = process.cwd(),
  inferred: Record<string, [string, string]> = {},
  fresh?: Ticket,
) {
  const start = validateStart(data),
    at = Date.now();
  const versions = history(workspace);
  start.jira = { ...(fresh ?? snapshot(workspace, start)), inferred };
  start.versions = versions?.components ?? [];
  start.unrecorded = versions?.unrecorded ?? {};
  return write(db, () => {
    const opened = startRun(db, run, start, workspace, () => at);
    if (versions && start.cases.some((c) => start.selected.includes(c.id) && c.dependencies.length))
      record(
        db,
        run,
        { kind: "deployment", reason: "start", components: [] },
        { workspace, history: versions },
      );
    return opened;
  });
}
export function completedCases(db: Database, run: string, workspace = process.cwd()) {
  const { results } = evaluateRun(db, run, workspace);
  return results.filter((r) => r.verdict !== "BLOCKED").map((r) => r.c.id);
}
function options(workspace: string, rollout: boolean): Options {
  return {
    workspace,
    ticket: (start) => snapshot(workspace, start),
    history: rollout ? history(workspace) : undefined,
    authorize: authorizer(workspace, () => environment(workspace)),
  };
}
function append(db: Database, run: string, data: unknown, workspace: string) {
  const group = inputs(data),
    e = group[0];
  ensure(e, "Missing report entry.");
  if (e.kind === "start") {
    const start = startPlan(db, run, e, workspace);
    const n = start.selected.length;
    return `Recorded start for ${run} (${n} selected case${n === 1 ? "" : "s"}, entry 1, started_ms ${start.started_ms}).`;
  }
  ensure(e.kind !== "deployment" || e.reason !== "start", "Use deployment change or resume after the start.");
  const { batch, entry } = record(db, run, data, options(workspace, e.kind === "deployment"));
  if (batch) return batch;
  if (group.length > 1)
    return `Recorded ${group.length} reviews (entries ${entry - group.length + 1}–${entry}).`;
  const detail = "case" in e ? ` for ${e.case} attempt ${e.attempt}` : "";
  return `Recorded ${e.kind}${detail} (entry ${entry}).`;
}
function show(db: Database, run: string, workspace: string, finish: boolean, concise: boolean) {
  if (finish) write(db, () => finishRun(db, run));
  const result = evaluateRun(db, run, workspace);
  const { text, summary } = render(run, result);
  const path = `.dokimos/runs/${run}/report.md`;
  try {
    privateFolder(join(workspace, ".dokimos/runs", run), true);
    const backup = publishText(join(workspace, path), text);
    if (concise) return JSON.stringify({ ...summary, path, published: true, backup: backup || undefined });
    return text + (backup ? `Previous report preserved in ${backup}.\n` : "");
  } catch (error) {
    const last = result.s.last;
    if (last?.kind !== "finish" || last.active) throw error;
    throw new Error(
      `Run ${run} is already closed. Could not publish ${path}. Run report ${run} to regenerate it. Do not repeat browser steps.`,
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
export async function report(args: string[], input: string, workspace = process.cwd(), open = runLedger) {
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
      : append(db, run, data, workspace);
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
