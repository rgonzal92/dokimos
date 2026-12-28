import { join } from "node:path";
import { isDeepStrictEqual } from "node:util";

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

export function ticketSnapshot(criteria: string[], ticket?: ReturnType<typeof readTicket>): Ticket {
  if (!ticket?.site || ticket.partial || ticket.failed) return { site: "", claims: [], inferred: {} };
  return {
    site: ticket.site,
    claims: ticket.claims.filter((c) => c.status !== "Lead" && criteria.includes(c.expected)),
    inferred: {},
  };
}
export function snapshot(workspace: string, start: Pick<Start, "ticket" | "criteria">): Ticket {
  const jira = settings(workspace)?.jira;
  if (jira && start.ticket && criteriaConfigured(start.ticket, jira)) {
    try {
      return ticketSnapshot(start.criteria, readTicket(start.ticket, jira));
    } catch {
      return ticketSnapshot([]);
    }
  }
  return ticketSnapshot([]);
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
export type StartServices = { build?: () => string; now?: () => number; versions?: typeof fetchVersions };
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
export function startPlan(
  data: unknown,
  context: ReturnType<typeof startContext>,
  inferred: Record<string, [string, string]> = {},
  fresh?: Ticket,
) {
  const start = validateStart(data);
  const { workspace, at, versions } = context;
  start.jira = { ...(fresh ?? snapshot(workspace, start)), inferred };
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
    history: rollout ? history(settings(workspace)) : undefined,
    authorize: authorizer(workspace, () => environment(workspace)),
  };
}
function append(db: Database, run: string, data: unknown, workspace: string) {
  const group = inputs(data),
    e = group[0];
  ensure(e, "Missing report entry.");
  if (e.kind === "start") {
    const start = startPlan(e, startContext(workspace))(db, run);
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
