import { join } from "node:path";
import * as v from "valibot";
import { loadConfig } from "../core/config.ts";
import { snapshot } from "../core/models.ts";
import { isRead } from "../core/report/index.ts";
import { type connectLedger, runLedger } from "../store/db.ts";
import { requireUpgrade } from "../store/migrate.ts";
import {
  allowUnrecorded,
  nextCheck,
  planBatch,
  prepareBatch,
  recordSession,
  startCheck,
  verifyChecks,
} from "../store/report.ts";
import { ApprovalError, Approvals, authorizer } from "./approval.ts";
import type { Binding, Observed } from "./binding.ts";
import type { LivePage } from "./session.ts";
import type { Act, Outcome } from "./types.ts";
import { refusal } from "./validation.ts";

type Pending = ReturnType<typeof prepareBatch>;
const settings = (workspace: string) => loadConfig(join(workspace, ".dokimos/config.toml"), { safe: true });
function binding(
  workspace: string,
  p: Pending,
  cmd: Act,
  extras: Record<string, unknown>,
  claim: Binding["claim"],
): Binding {
  const { batch: b, decision, history, preparation, pages } = p;
  const authority = new Approvals(
    workspace,
    () => settings(workspace),
    () => history,
  );
  const change = preparation ? { authority, target: preparation, grants: b.grants } : undefined;
  return {
    ...passive(p, extras),
    id: cmd.run_id,
    pages,
    claim,
    change,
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
      : (steps) => {
          extras.journey = steps;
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
const clean = "Nothing was sent or saved. Correct the call and send it again.";
async function perform(live: LivePage, cmd: Act, p: Pending, workspace: string, first: boolean) {
  let claimed = false,
    tried = false;
  const extras: Record<string, unknown> = {};
  const bound = binding(workspace, p, cmd, extras, (ops) => {
    tried = true;
    claimed = p.claim(ops, cmd, live.address(cmd.steps[0]));
    return claimed;
  });
  const out = await live.executeRecorded(cmd, bound);
  const r = out.result;
  if (!r) throw new Error();
  if (tried && !claimed) return out;
  if (!claimed) {
    const safety = r.auth_expired || live.stopped || live.unverified;
    const { prepare: change } = p.preparation?.live ?? {};
    if (!safety && first && !change?.shared) {
      r.error = `${r.error?.replace(/ Never replay[^.]*\./g, "")} ${clean}`;
      return out;
    }
    p.refusal(
      r,
      safety ? "safety" : "preflight",
      cmd.steps.map((s) => s.op),
    );
    r.batch = p.batch.batch;
    return out;
  }
  r.batch = p.batch.batch;
  const { live: markers, intermittent, offset } = p.decision;
  if ((markers || p.batch.visit) && (r.ok || r.check_failed) && bound.checks?.verified) {
    extras.live_checked = true;
    if (intermittent) extras.generation = Number(intermittent.generation[1]) + offset;
    extras.setting_result = bound.change
      ? bound.change.authority.markers(bound.change.target, true)
      : (markers?.settings ?? []);
  }
  if (r.auth_expired || live.stopped || live.unverified) extras.safety = true;
  p.observe(r, extras);
  return out;
}
type Ledger = ReturnType<typeof connectLedger>;
async function series(db: Ledger, workspace: string, live: LivePage, cmd: Act, opened: Pending) {
  let p: Pending | undefined = opened;
  const checks = p.batch.checks.length;
  const many = checks > 0 || !!p.decision.intermittent;
  const end = performance.now() + 30000;
  let i = 0,
    out: Outcome;
  do {
    const step = cmd.steps[checks ? i : 0];
    if (!step) throw new Error();
    const single = { ...cmd, run_id: p.batch.batch, steps: checks ? [step] : cmd.steps };
    if (many) single.snapshot = false;
    out = await perform(live, single, p, workspace, i === 0);
    i++;
    if (
      (!checks && !p.decision.intermittent) ||
      (!out.result?.ok && !out.result?.check_failed) ||
      performance.now() >= end
    )
      break;
    p = nextCheck(db, workspace, single.run_id);
  } while (p);
  if (many && cmd.snapshot !== false && out.result && !out.result.snapshot)
    out.result.snapshot = (await live.execute(v.parse(snapshot, {}))).text || undefined;
  if (i > 1) out.text += `\nRecorded ${i} checks. Review the run before continuing.`;
  return out;
}
function reason(error: unknown) {
  const known = error instanceof ApprovalError || (error instanceof Error && !("code" in error));
  return known ? error.message : "Check setup and the active Run Report.";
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
  const activity = recordSession(db, run, check, missing, result, seen);
  const outcome = result.error
    ? "not compared"
    : missing.length
      ? `differs: ${missing.join(", ")}`
      : "matches";
  const start_check = outcome + (activity.length ? `. Start page activity: ${activity.join(", ")}` : "");
  if (!result.error && (reading || !missing.length)) return { start_check };
  const error = [
    result.error ?? `Start Check: ${missing.join(", ")} not as expected.`,
    "No test step ran and the plan was not saved.",
    ...(result.auth_expired ? [] : [setup]),
  ].join(" ");
  return { start_check, stopped: { text: "", error: "", result: { ...result, start_check, error } } };
}
async function planned(db: Ledger, workspace: string, live: LivePage, { plan, ...cmd }: Act) {
  let p: Pending, start: Awaited<ReturnType<typeof started>>;
  try {
    const check = startCheck(db, cmd.run_id, settings(workspace));
    p = ready(db, workspace, live, cmd, plan);
    start = await started(db, live, cmd, p, check);
    if (start?.stopped) return start.stopped;
    if (start) p = ready(db, workspace, live, cmd, plan);
  } catch (error) {
    return refusal(`${reason(error)} ${clean}`);
  }
  const out = await series(db, workspace, live, cmd, p);
  if (start && out.result) out.result.start_check = start.start_check;
  return out;
}
function ready(db: Ledger, workspace: string, live: LivePage, cmd: Act, plan: unknown) {
  const turn = cmd.snapshot_id ?? "";
  const p = planBatch(db, workspace, cmd.run_id, {
    data: plan,
    turn,
    authorize: authorizer(workspace, () => settings(workspace)),
  });
  if (!live.accepts(turn))
    throw new Error("Copy snapshot_id from the newest reply, or take a fresh browser_snapshot.");
  if (p.batch.checks.length) verifyChecks(p.batch, cmd);
  else
    p.check(
      cmd.steps.map((s) => s.op),
      cmd,
      live.address(cmd.steps[0]),
    );
  return p;
}
export async function execute(live: LivePage, cmd: Act, workspace: string) {
  try {
    const { db, close } = runLedger(workspace);
    try {
      requireUpgrade(workspace);
      if (cmd.plan !== undefined) return await planned(db, workspace, live, cmd);
      if (cmd.run_id.startsWith("b.")) {
        const p = prepareBatch(db, workspace, cmd.run_id);
        const run = p.batch.batch.slice(15),
          check = startCheck(db, run, settings(workspace));
        if (check && !live.started(run, check))
          return refusal("Send a new Attempt as plan, so the Start Check can run first. Nothing was sent.");
        if (p.batch.checks.length) verifyChecks(p.batch, cmd);
        return await series(db, workspace, live, cmd, p);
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
