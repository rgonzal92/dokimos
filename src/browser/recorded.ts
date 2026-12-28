import { join } from "node:path";
import { loadConfig } from "../core/config.ts";

import { isRead } from "../core/report/index.ts";
import { type connectLedger, runLedger } from "../store/db.ts";
import { requireUpgrade } from "../store/migrate.ts";
import { allowUnrecorded, nextCheck, prepareBatch, verifyChecks } from "../store/report.ts";
import { Approvals } from "./approval.ts";
import type { Binding, Observed } from "./binding.ts";
import type { LivePage } from "./session.ts";
import type { Act, Outcome } from "./types.ts";
import { refusal } from "./validation.ts";

type Pending = ReturnType<typeof prepareBatch>;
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
    () => loadConfig(join(workspace, ".dokimos/config.toml"), { safe: true }),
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
async function perform(live: LivePage, cmd: Act, p: Pending, workspace: string) {
  let claimed = false;
  const extras: Record<string, unknown> = {};
  const bound = binding(workspace, p, cmd, extras, (ops) => {
    claimed = p.claim(ops, cmd);
    return claimed;
  });
  const out = await live.executeRecorded(cmd, bound);
  const r = out.result;
  if (!r) throw new Error();
  if (!claimed) {
    const safety = r.auth_expired || live.stopped || live.unverified;
    p.refusal(
      r,
      safety ? "safety" : "preflight",
      cmd.steps.map((s) => s.op),
    );
    return out;
  }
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
async function series(db: ReturnType<typeof connectLedger>, workspace: string, live: LivePage, cmd: Act) {
  let p: Pending | undefined = prepareBatch(db, workspace, cmd.run_id);
  const checks = p.batch.checks.length;
  if (checks) verifyChecks(p.batch, cmd);
  const end = performance.now() + 30000;
  let i = 0,
    out: Outcome;
  do {
    const step = cmd.steps[checks ? i : 0];
    if (!step) throw new Error();
    const single = { ...cmd, run_id: p.batch.batch, steps: checks ? [step] : cmd.steps };
    out = await perform(live, single, p, workspace);
    i++;
    if (
      (!checks && !p.decision.intermittent) ||
      (!out.result?.ok && !out.result?.check_failed) ||
      performance.now() >= end
    )
      break;
    p = nextCheck(db, workspace, single.run_id);
  } while (p);
  if (i > 1) out.text += `\nRecorded ${i} checks. Review the run before continuing.`;
  return out;
}
export async function execute(live: LivePage, cmd: Act, workspace: string) {
  try {
    const { db, close } = runLedger(workspace);
    try {
      requireUpgrade(workspace);
      if (cmd.run_id.startsWith("b.")) return await series(db, workspace, live, cmd);
      allowUnrecorded(db);
      return await live.execute(cmd);
    } finally {
      close();
    }
  } catch {
    return refusal(
      "Check setup and the active Run Report. Use only the latest unclaimed batch. Never replay an action.",
    );
  }
}
