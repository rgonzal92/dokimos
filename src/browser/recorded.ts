import * as v from "valibot";
import { workspaceConfig } from "../core/config.ts";
import { snapshot } from "../core/models.ts";
import { AdmissionStop, admissionRefusal, isRead, type Observation, sampleId } from "../core/report/index.ts";
import { fence } from "../core/sanitize.ts";
import { type connectLedger, runLedger } from "../store/db.ts";
import { factScope, memoryScope, queryFacts } from "../store/facts.ts";
import { requireUpgrade } from "../store/migrate.ts";
import { isOwnedRecord } from "../store/records.ts";
import {
  allowUnrecorded,
  nextCheck,
  planBatch,
  prepareBatch,
  recordSession,
  startCheck,
  verifyChecks,
} from "../store/report.ts";
import type { Capture } from "../store/report-images.ts";
import { ApprovalError, Approvals, authorizer } from "./approval.ts";
import type { Binding, Observed } from "./binding.ts";
import type { LivePage } from "./session.ts";
import type { Act, Outcome, StepResult } from "./types.ts";
import { refusal } from "./validation.ts";

type Pending = ReturnType<typeof prepareBatch>;

function binding(
  db: Ledger,
  workspace: string,
  p: Pending,
  cmd: Act,
  extras: Record<string, unknown>,
  claim: Binding["claim"],
): Binding {
  const { batch: b, decision, history, preparation, pages } = p;
  const authority = new Approvals(
    workspace,
    () => workspaceConfig(workspace),
    () => history,
    (runId, recordId) => isOwnedRecord(db, runId, recordId),
  );
  const change = preparation ? { authority, target: preparation, grants: b.grants } : undefined;
  return {
    ...passive(p, extras),
    id: cmd.run_id,
    pages,
    field:
      p.field && cmd.steps.length === 1
        ? {
            ...p.field,
            framed: !!b.frame,
            save: (field, url) => {
              extras.field = field;
              const route = p.field?.route || p.pages[0];
              const index = route?.split("/").lastIndexOf(":id") ?? -1;
              if (index >= 0) extras.record_match = URL.parse(url)?.pathname.split("/")[index] === b.record;
            },
          }
        : undefined,
    claim,
    change,
    expected_http: p.expected_http,
    expected_http_method: p.expected_http_method,
    expected_http_path: p.expected_http_path,
    checks: {
      batch: b,
      decision,
      transitionRead: p.transition && p.initial && cmd.screenshot && isRead(cmd.steps.map((s) => s.op)),
    },
    diagnostics: ({ details, dropped, raw }) => {
      Object.assign(extras, { diagnostics: details, dropped, raw_console: raw });
    },
    recorded: b.stability
      ? undefined
      : (steps, url) => {
          extras.journey = steps;
          const route = steps.at(-1)?.route.split("/");
          const index = route?.lastIndexOf(":id") ?? -1;
          if (index >= 0 && !extras.field)
            extras.record_match = URL.parse(url)?.pathname.split("/")[index] === b.record;
        },
  };
}
function passive({ batch, api, accessibility }: Pending, extras: Record<string, unknown>): Observed {
  if (batch.stability)
    return {
      measured(result) {
        extras.stability = result;
      },
    };
  if (api)
    return {
      api,
      status: (result) => {
        extras.api = result;
      },
    };
  if (accessibility)
    return {
      accessibility,
      scanned: (result) => {
        extras.scan = result;
      },
    };
  return {};
}
const clean = "Nothing was sent or saved.";
const saved = "No test step was sent. The batch remains saved.";
const unsent = "No test step ran and the plan was not saved.";
type Refusal = Parameters<Pending["refusal"]>[1];
function stopped({ p, ops }: Request, result: StepResult, reason: Refusal, receipt?: string) {
  const { prepare: change } = p.preparation?.live ?? {};
  if (reason === "preflight" && receipt && !change?.shared) {
    result.error = `${result.error} ${receipt}`;
    return;
  }
  const item = p.refusal(result, reason, ops);
  result.batch = p.batch.batch;
  return item;
}
function settingResult(bound: Binding, markers: Pending["decision"]["live"], op?: string) {
  if (bound.field && (op === "goto" || op === "reload")) return [];
  return bound.change?.ownership
    ? []
    : bound.change
      ? bound.change.authority.markers(bound.change.target, true, bound.change.observedVersion)
      : (markers?.settings ?? []);
}
async function perform(db: Ledger, live: LivePage, request: Request, workspace: string, receipt?: string) {
  const { p, single } = request;
  let tried = false;
  const extras: Record<string, unknown> = {};
  const bound = binding(db, workspace, p, single, extras, (ops) => {
    tried = true;
    return p.claim(ops, single, live.address(single.steps[0]));
  });
  let capture: Capture | null = null;
  bound.captured = (image) => {
    capture = image;
  };
  const out = await live.executeRecorded(single, bound);
  const r = out.result;
  if (!r) throw new Error();
  const safety = r.auth_expired || live.stopped || bound.sessionMismatch;
  if (!bound.claimed) {
    const reason = safety ? "safety" : bound.interrupted ? "execution" : "preflight";
    return {
      out,
      item: tried || (live.blockedByDialog && !safety) ? undefined : stopped(request, r, reason, receipt),
    };
  }
  r.batch = p.batch.batch;
  const { live: markers, intermittent, offset } = p.decision;
  if (markers && (r.ok || r.check_failed) && bound.checks?.verified) {
    extras.live_checked = true;
    extras.frame_key = bound.frameKey;
    extras.ownership = bound.change?.ownership;
    if (intermittent) extras.sample_id = sampleId(intermittent, offset);
    extras.setting_result = settingResult(bound, markers, single.steps[0]?.op);
  }
  if (safety) extras.safety = true;
  extras.interrupted = bound.interrupted;
  const item = p.observe(r, extras, capture);
  if (item.memory_scope && !request.many) hint(db, workspace, live, item, r);
  return { out, item };
}
type Ledger = ReturnType<typeof connectLedger>;
function checkRequest(live: LivePage, cmd: Act, p: Pending, index = 0) {
  const grouped = p.batch.checks.length > 0;
  if (grouped && !index) verifyChecks(p.batch, cmd);
  const many = grouped || !!p.decision.intermittent;
  const steps = grouped ? cmd.steps.slice(index, index + 1) : cmd.steps;
  const single = { ...cmd, run_id: p.batch.batch, steps };
  if (many) single.snapshot = false;
  const ops = steps.map((s) => s.op);
  p.check(ops, single, live.address(steps[0]));
  return { p, single, many, ops };
}
type Request = ReturnType<typeof checkRequest>;
type Checks = NonNullable<StepResult["checks"]>;
function recorded(item: Observation) {
  const { completed, screenshot, counts, error, duration_ms, errors_observed } = item;
  const { case: id, attempt, batch } = item.began.binding;
  return { case: id, attempt, batch, completed, screenshot, counts, error, duration_ms, errors_observed };
}
function remaining({ batch, decision }: Pending, item: Observation) {
  const plan = decision.intermittent;
  if (!plan) return batch.checks.slice(1).map((check) => check.case);
  if (item.error === "check_failed") return [];
  return Array.from(
    { length: plan.threshold - decision.offset - 1 },
    (_, i) => `Attempt ${decision.attempt + i + 1}`,
  );
}
async function series(
  db: Ledger,
  workspace: string,
  live: LivePage,
  cmd: Act,
  opened: Request,
  { receipt, elapsed }: { receipt: string; elapsed: () => number },
) {
  const end = elapsed() + 30000;
  const checks: Checks = [];
  let current = opened,
    rest: string[] = [],
    expired = false,
    out: Outcome;
  try {
    for (;;) {
      rest = [];
      const step = await perform(db, live, current, workspace, checks.length ? undefined : receipt);
      out = step.out;
      if (!current.many || !step.item) break;
      checks.push(recorded(step.item));
      rest = remaining(current.p, step.item);
      if (!rest.length || (!out.result?.ok && !out.result?.check_failed)) break;
      expired = elapsed() >= end;
      if (expired) break;
      const next = nextCheck(db, workspace, current.single.run_id);
      if (!next) break;
      current = checkRequest(live, cmd, next, checks.length);
    }
  } catch (error) {
    if (!checks.length) throw error;
    out = refusal(admissionRefusal(error) ?? "Series interrupted.");
  }
  if (opened.many && cmd.snapshot !== false && out.result?.batch && !out.result.snapshot)
    out.result.snapshot = (await live.execute(v.parse(snapshot, {}))).text || undefined;
  reportSeries(out, checks, rest, expired);
  return out;
}
function reportSeries(out: Outcome, checks: Checks, rest: string[], expired: boolean) {
  const result = out.result;
  if (!result || !checks.length) return;
  result.checks = checks;
  if (rest.length) {
    result.unattempted = rest;
    result.ok = false;
    result.error ||= expired ? "Series stopped at 30 seconds." : "Series stopped before the next check.";
  }
  const count = checks.length;
  out.text += `\nRecorded ${count} ${count === 1 ? "check" : "checks"}. Review the run before continuing.`;
  if (result.error && (rest.length || !result.check_failed))
    result.error += " Review the recorded checks. Never replay this series.";
}
function rejected(error: unknown, receipt: string) {
  if (error instanceof ApprovalError || error instanceof AdmissionStop) return refusal(error.message);
  const hint = admissionRefusal(error);
  if (!hint) throw error;
  return refusal(`${hint} ${receipt}`);
}
const setup =
  "Once the user corrects it, send the call again. To correct it yourself, finish this run first, then start a new one.";
type Check = NonNullable<ReturnType<typeof startCheck>>;
async function started(db: Ledger, live: LivePage, cmd: Act, p: Pending, check?: Check) {
  const run = cmd.run_id;
  if (!check || live.started(run, check)) return;
  const reading = p.decision.rule === "Prerequisite",
    opening = live.blank || cmd.steps[0]?.op === "goto";
  if (reading && !opening) return;
  const { missing, seen, result } = await live.start(cmd, check, opening);
  const activity = live.blockedByDialog ? [] : recordSession(db, run, check, missing, result, seen);
  const outcome = result.error
    ? "not compared"
    : missing.length
      ? `differs: ${missing.join(", ")}`
      : "matches";
  const start_check = outcome + (activity.length ? `. Start page activity: ${activity.join(", ")}` : "");
  if (!result.error && (reading || !missing.length)) return { start_check };
  const error = [
    result.error ?? `Start Check: ${missing.join(", ")} not as expected.`,
    unsent,
    ...(result.error ? [] : [setup]),
  ].join(" ");
  return { start_check, stopped: { text: "", error: "", result: { ...result, start_check, error } } };
}
async function planned(
  db: Ledger,
  workspace: string,
  live: LivePage,
  { plan, ...cmd }: Act,
  elapsed: () => number,
) {
  let request: Request, start: Awaited<ReturnType<typeof started>>;
  try {
    const check = startCheck(db, cmd.run_id, workspaceConfig(workspace));
    request = ready(db, workspace, live, cmd, plan);
    start = await started(db, live, cmd, request.p, check);
    if (start?.stopped) return start.stopped;
    if (start) request = ready(db, workspace, live, cmd, plan);
  } catch (error) {
    const out = rejected(error, start ? unsent : clean);
    if (start && out.result) out.result.start_check = start.start_check;
    return out;
  }
  const out = await series(db, workspace, live, cmd, request, { receipt: start ? unsent : clean, elapsed });
  if (start && out.result) out.result.start_check = start.start_check;
  return out;
}
function ready(db: Ledger, workspace: string, live: LivePage, cmd: Act, plan: unknown) {
  const turn = cmd.snapshot_id ?? "";
  const p = planBatch(db, workspace, cmd.run_id, {
    data: plan,
    turn,
    authorize: authorizer(
      workspace,
      () => workspaceConfig(workspace),
      (runId, recordId) => isOwnedRecord(db, runId, recordId),
    ),
  });
  if (!live.accepts(turn))
    throw new AdmissionStop("Copy snapshot_id from the newest reply, or take a fresh browser_snapshot.");
  return checkRequest(live, cmd, p);
}
export async function execute(
  live: LivePage,
  cmd: Act,
  workspace: string,
  elapsed = () => performance.now(),
) {
  if (live.undrained) return refusal(live.undrained);
  try {
    const { db, close } = runLedger(workspace);
    try {
      requireUpgrade(workspace);
      if (cmd.plan !== undefined) return await planned(db, workspace, live, cmd, elapsed);
      if (cmd.run_id.startsWith("b.")) {
        let request: Request;
        try {
          const p = prepareBatch(db, workspace, cmd.run_id);
          const run = p.batch.batch.slice(15),
            check = startCheck(db, run, workspaceConfig(workspace));
          if (check && !live.started(run, check))
            return refusal("Send a new Attempt as plan, so the Start Check can run first. Nothing was sent.");
          request = checkRequest(live, cmd, p);
        } catch (error) {
          return rejected(error, saved);
        }
        return await series(db, workspace, live, cmd, request, { receipt: saved, elapsed });
      }
      allowUnrecorded(db);
      if (cmd.steps.some((step) => step.dialog?.startsWith("accept")))
        return refusal("Accepting a dialog needs a run and a Current decision. Nothing was sent.");
      return await live.execute(cmd);
    } finally {
      close();
    }
  } catch {
    return refusal(
      "Check setup and the active Run Report. An open run needs plan with its steps. Never replay an action.",
    );
  }
}

const delivered = new WeakMap<LivePage, Set<string>>();
function hint(db: Ledger, workspace: string, live: LivePage, item: Observation, result: StepResult) {
  try {
    const scope = factScope(workspaceConfig(workspace), workspace);
    scope.context = memoryScope(scope.context, item.frame_key);
    if (scope.context !== item.memory_scope || !item.route || !result.ok) return;
    const seen = delivered.get(live) ?? new Set<string>();
    if (seen.size >= 32) return;
    const [fact] = queryFacts(db, {
      ...scope,
      route_scope: item.route,
      limit: 1,
      skip: (f) =>
        f.source_ref === `browser:${item.began.binding.batch}` ||
        seen.has(f.fact_id + f.source_ref) ||
        Buffer.byteLength(fence(f.summary)) > 240,
    }).facts;
    if (!fact) return;
    result.cached_observation = fence(fact.summary);
    delivered.set(live, seen.add(fact.fact_id + fact.source_ref));
  } catch {
    // Optional hints follow the committed result (ADR-0031).
  }
}
