import { randomBytes } from "node:crypto";
import { join } from "node:path";
import type * as v from "valibot";
import { buildHash } from "../core/build.ts";
import { allowed, currentSourceLine, knownId, loadConfig, signInUrl } from "../core/config.ts";
import { declaredPageRoute, normalizeRoute } from "../core/endpoints.ts";
import type { Evidence } from "../core/jira-notice.ts";
import type { act } from "../core/models.ts";
import {
  admit,
  type Batch,
  type Case,
  checkAuthority,
  checkBoundRevision,
  checkDecision,
  type Decision,
  type Deployment,
  decode,
  type Entry,
  ensure,
  exact,
  group,
  identifier,
  preparations,
  type ReadImage,
  type Rollout,
  requireAdmission,
  type Start,
  type State,
  selected,
  settings,
  validateResume,
  verifyChecks,
} from "../core/report/index.ts";
import { readMap } from "./codemap/lookup.ts";

export type Options = {
  read?: ReadImage;
  workspace: string;
  now?: () => number;
  build?: () => string;
  token?: () => string;
  authorize?: (p: ReturnType<typeof preparations>) => Record<string, string>;
  ticket?: (start: Start) => Evidence;
  history?: { components: Deployment[]; unrecorded: Record<string, string> };
};
type Command = v.InferOutput<typeof act>;
export function environment(workspace: string) {
  return loadConfig(join(workspace, ".dokimos/config.toml"), { safe: true });
}
function generalAuthority(c: Case, d: Decision, workspace: string) {
  const g = d.general;
  if (!g) return false;
  const path = join(workspace, ".dokimos");
  try {
    return (
      readMap(join(path, "map.db"), 200, join(path, "ledger.db"), (m) =>
        m.claims.some(
          (row) =>
            row.required &&
            row.grant === d.source &&
            row.general &&
            row.target === d.expected &&
            row.build === g.build &&
            row.role === g.role &&
            row.general.application === g.application &&
            row.general.include.includes(c.pages[0] ?? "") &&
            row.general.prerequisites.every((item) => g.prerequisites.includes(item)),
        ),
      ) === true
    );
  } catch {
    return false;
  }
}
function source(s: State, e: Entry, workspace: string) {
  if (e.kind !== "decision" && e.kind !== "batch" && e.kind !== "assessment") return;
  const d = e.kind === "decision" ? e : s.attempts.get(e.case)?.at(-1)?.decision;
  const c = selected(s.start, e.case);
  if (!d || checkAuthority(s, c, d, generalAuthority(c, d, workspace))) return;
  const gap = "Expectation unavailable. Verify the current source and scope.";
  if (e.kind === "batch") requireAdmission(false, gap);
  if (e.kind === "decision") {
    e.note += ` ${gap}`;
    e.rule = "Gap";
  } else {
    e.actual += ` ${gap}`;
    e.decisive = false;
  }
}
function stamp(s: State, e: Rollout, o: Options) {
  const { app } = environment(o.workspace);
  const previous = s.events.findLast((x) => x.kind === "began" || x.kind === "deployment");
  e.since = previous?.at ?? s.start.started_ms;
  e.environment = app.base_url;
  e.at = (o.now ?? Date.now)();
  e.build = (o.build ?? buildHash)();
  const fetched = o.history;
  for (const item of e.components) {
    ensure(!item.links.length, "Only GitLab can link a correction.");
    confirm(
      item,
      fetched?.components ?? [],
      !!fetched?.components.length || !!Object.keys(fetched?.unrecorded ?? {}).length,
    );
  }
  const names = new Set(e.components.map((p) => p.component));
  ensure(names.size === e.components.length, "One revision per deployment component.");
  for (const item of fetched?.components ?? []) if (!names.has(item.component)) e.components.push(item);
  for (const [key, reason] of Object.entries(fetched?.unrecorded ?? {}))
    if (!names.has(key)) e.unrecorded[key] = reason;
  for (const id of Object.keys(e.checked)) selected(s.start, id);
}
function confirm(proof: Deployment, history: Deployment[], configured: boolean) {
  if (proof.source === "user" || !configured) return;
  ensure(proof.source !== "history", "Omit history entries. Read the GitLab deployment.");
  if (proof.correction)
    ensure(
      history.some(
        (p) =>
          p.component === proof.component &&
          p.revision === proof.revision &&
          p.links.includes(proof.correction),
      ),
      "Correction unavailable in GitLab.",
    );
}
function fresh(p: Deployment, b: Batch, start: number, end: number) {
  return (
    p.observed_ms >= start &&
    p.observed_ms <= end &&
    p.environment === b.environment &&
    knownId(p.component) &&
    knownId(p.revision) &&
    p.revision !== b.build
  );
}
function bindComponents(r: Rollout, b: Batch, c: Case, d: Decision, fix: boolean) {
  requireAdmission(
    c.dependencies.length && r.build === b.build && b.environment === r.environment,
    "Check deployment environment and component dependencies.",
  );
  for (const name of c.dependencies) {
    const parts = r.components.filter((item) => item.component === name);
    const p = parts[0];
    requireAdmission(
      parts.length === 1 && p && fresh(p, b, r.since, r.at),
      "Missing, conflicting or stale Deployment Evidence.",
    );
    b.components[name] = p.revision;
    if (name === c.dependencies[0]) {
      requireAdmission(b.revision === p.revision, "Use the primary component revision.");
      b.revision_source = p.source === "visible" ? "observed" : p.source;
    }
    if (fix && (!c.fix_components.length || c.fix_components.includes(name)))
      requireAdmission(
        knownId(d.deployment_fix) &&
          (p.correction === d.deployment_fix || p.links.includes(d.deployment_fix)),
        "Link the correction to every fix component.",
      );
  }
}
function single(s: State, b: Batch, d: Decision, c: Case, fix: boolean, now: number) {
  const opening = s.start;
  const known = knownId(b.revision) && b.revision !== b.build;
  const missing = c.dependencies.every((name) => Object.hasOwn(opening.unrecorded, name));
  if (known && b.revision === opening.configured_revision && missing) {
    b.revision_source = "config";
    return;
  }
  requireAdmission(b.revision_source !== "config", "Use the saved application revision.");
  if (d.deployment) {
    const p = d.deployment;
    requireAdmission(
      fresh(p, b, opening.started_ms, now) && p.revision === b.revision,
      "Match the current deployment and revision.",
    );
    if (fix)
      requireAdmission(
        knownId(d.deployment_fix) && p.correction === d.deployment_fix,
        "Match the current deployed correction.",
      );
    b.revision_source = p.source === "visible" ? "observed" : p.source;
  } else {
    requireAdmission(!fix, "VERIFY FIX requires Deployment Evidence or the saved application revision.");
    provenance(opening, b, d, known, now);
  }
  requireAdmission(
    !c.dependencies.length || (missing && b.revision_source === "unknown"),
    "Missing component deployment.",
  );
}
function provenance(start: Start, b: Batch, d: Decision, known: boolean, now: number) {
  if (!known || b.revision_source === "unknown") {
    b.revision_source = "unknown";
    b.revision_unconfigured =
      b.revision === "unknown" &&
      !start.configured_revision &&
      !start.versions.length &&
      !Object.keys(start.unrecorded).length;
  } else if ((d.live ?? b.visit?.live)?.release?.[1] === b.revision) b.revision_source = "observed";
  else if (start.versions.some((p) => p.revision === b.revision && fresh(p, b, start.started_ms, now)))
    b.revision_source = "history";
  else {
    requireAdmission(
      b.revision_source !== "history" && b.revision_source !== "observed",
      "Supply matching Deployment Evidence.",
    );
    b.revision_source ??= "declared";
  }
}
function bind(s: State, b: Batch, o: Options) {
  const d = exact(s, b).decision,
    c = selected(s.start, b.case);
  const { app } = environment(o.workspace);
  b.environment = app.base_url;
  const fix = c.intent === "VERIFY FIX" || d.confirmed_intent === "VERIFY FIX";
  requireAdmission(!d.revision || d.revision === b.revision, "Keep decision and batch revision consistent.");
  requireAdmission(!d.general || d.general.build === b.revision, "Verify the declared application build.");
  const p = preparations(s, b, d);
  if (d.rule === "Preparation") {
    requireAdmission(p.preparation && o.authorize, "Separate approval required before preparation.");
    b.grants = o.authorize(p);
  }
  if (d.rule === "Prerequisite") return;
  const r = s.deployments.at(-1);
  const firstMissing =
    r?.reason === "start" &&
    (!c.dependencies.length || c.dependencies.some((key) => Object.hasOwn(r.unrecorded, key)));
  if (r && !firstMissing) bindComponents(r, b, c, d, fix);
  else single(s, b, d, c, fix, (o.now ?? Date.now)());
}
function reachable(s: State, path: string, workspace: string) {
  const { app } = environment(workspace);
  const url = new URL(path, app.base_url).href;
  ensure(allowed(app, url) && !signInUrl(app, url), "Use an application address in resume.path.");
  const route = declaredPageRoute(path.split(/[?#]/)[0]?.replace(/\{[^/]*\}|\[[^/]*\]/g, ":id") ?? "");
  const known = [normalizeRoute(path), route];
  const opened = [...s.observed.values()].some(
    (o) => o.began.ops[0] === "goto" && o.completed > 0 && known.includes(o.route ?? ""),
  );
  ensure(
    opened || knownPage(workspace, path, route),
    "Open this Page with goto once, or use one from the Source Map.",
  );
}
function basis(s: State, e: Decision, workspace: string) {
  validateResume(e);
  if (e.resume) reachable(s, e.resume.path, workspace);
  if (e.deployment)
    confirm(
      e.deployment,
      s.start.versions,
      !!s.start.versions.length || !!Object.keys(s.start.unrecorded).length,
    );
}
export function supply(run: string, s: State, e: Entry, o: Options, continuing = false) {
  if (e.kind === "batch") {
    identifier(e.record);
    e.build = (o.build ?? buildHash)();
    e.batch = `b.${o.token?.() ?? randomBytes(6).toString("hex")}.${run}`;
  }
  if (e.kind === "assessment" && e.confirmation) e.confirmation.build = (o.build ?? buildHash)();
  if (e.kind === "deployment") stamp(s, e, o);
  if (e.kind === "decision") basis(s, e, o.workspace);
  source(s, e, o.workspace);
  if (e.kind === "review")
    review(run, s, e, {
      read: o.read ?? (() => false),
      rule: (d) => !d.general || generalAuthority(selected(s.start, d.case), d, o.workspace),
    });
  if (e.kind === "batch") dependent(s, exact(s, e).decision);
  admit(s, e, o.read);
  if (e.kind === "batch") {
    identifier(e.revision);
    const d = exact(s, e).decision;
    if (!continuing || s.start.command === "bug-hunt") group(s, d, e, !continuing);
    bind(s, e, o);
    checkBoundRevision(d, e);
    requireAdmission(
      settings(s, selected(s.start, e.case), d, e),
      "Verify the required shared setting before dependent actions.",
    );
    visit(s, e, o.workspace);
  }
  return decode(e);
}
export function verifyClaim(s: State, b: Batch, workspace: string, cmd?: Command) {
  requireAdmission(
    environment(workspace).app.base_url === b.environment && b.build === buildHash(),
    "Browser build or settings changed. Do not replay.",
  );
  source(s, b, workspace);
  const d = exact(s, b).decision;
  checkDecision(s.start, selected(s.start, b.case), d, b);
  checkBoundRevision(d, b);
  if (s.start.command === "bug-hunt" && b.checks.length) {
    group(s, d, b, false);
    if (cmd) verifyChecks({ ...b, checks: b.checks.slice(0, 1) }, cmd);
  }
  if (d.intermittent) {
    const step = cmd?.steps[0];
    requireAdmission(
      step && step.target === d.intermittent.target && step.value === d.intermittent.value,
      "Use the exact independent check.",
    );
  }
  if (b.stability) requireAdmission(!cmd?.burst, "Use one stability action without burst.");
  if (b.visit) {
    requireAdmission(cmd, "Use the verified visit.");
    visit(s, b, workspace, cmd);
  }
  verifyNavigation(workspace, b, cmd);
}
function verifyNavigation(workspace: string, b: Batch, cmd?: Command) {
  const nav = b.navigation;
  if (!nav) return;
  const step = cmd?.steps[0];
  requireAdmission(
    step &&
      !cmd?.burst &&
      cmd?.steps.length === 1 &&
      step.op === nav.op &&
      step.target === nav.target &&
      !step.scope &&
      !step.save_as,
    "Use the reviewed navigation step alone.",
  );
  if (nav.op === "press")
    requireAdmission(
      ["ArrowLeft", "ArrowRight", "Escape"].includes(step.value ?? ""),
      "Use a non-submitting navigation key.",
    );
  const { file, line, text } = nav.code;
  const role = nav.target.split(":")[1] ?? "";
  const roles = {
    click: ["tab", "button"],
    press: ["tab", "searchbox"],
    fill: ["searchbox"],
    select: ["combobox"],
  };
  const writes =
    /\b(?:save|submit|edit|create|update|delete|remove|send|command|publish|dispatch|apply|confirm|approve|pay|start|stop|reset|unlock|invite|upload|fetch|axios|xmlhttprequest|mutation|post|put|patch)\b/i;
  requireAdmission(
    nav.path.startsWith("/") &&
      roles[nav.op].includes(role) &&
      !writes.test(nav.target) &&
      !writes.test(text) &&
      (!file || currentSourceLine({ file, line, text }, environment(workspace).repos)),
    "Verify a non-writing navigation control.",
  );
}

type CarryCtx = {
  current?: { case: string; attempt: number };
  batch?: string;
  record?: string;
  revision: string;
};

function fillTarget(obj: Record<string, unknown>, ctx: CarryCtx) {
  if (!ctx.current) return obj;
  if (obj.kind === "batch") {
    const out: Record<string, unknown> = {
      ...obj,
      case: obj.case ?? ctx.current.case,
      attempt: obj.attempt ?? ctx.current.attempt,
    };
    if (!out.revision && ctx.revision) out.revision = ctx.revision;
    if (!out.record && ctx.record) out.record = ctx.record;
    return out;
  }
  if (obj.kind === "assessment") {
    const out: Record<string, unknown> = {
      ...obj,
      case: obj.case ?? ctx.current.case,
      attempt: obj.attempt ?? ctx.current.attempt,
    };
    if (!out.batch && ctx.batch) out.batch = ctx.batch;
    return out;
  }
  return obj;
}

function fillEntry(entry: unknown, ctx: CarryCtx) {
  if (!entry || typeof entry !== "object") return entry;
  const obj = entry as Record<string, unknown>;
  if (obj.kind === "decision" && typeof obj.case === "string" && typeof obj.attempt === "number") {
    ctx.current = { case: obj.case, attempt: obj.attempt };
    return obj;
  }
  return fillTarget(obj, ctx);
}

export function autoCarry(raw: unknown, events: Entry[], run: string): unknown {
  if (!events.length || typeof raw !== "object" || !raw) return raw;
  const items = Array.isArray(raw) ? raw : [raw];
  const state = active(events, run);
  const lastBatch =
    state.current?.proof.at(-1)?.began.binding ?? state.events.findLast((e) => e.kind === "batch");
  const ctx: CarryCtx = {
    current: state.current?.decision,
    batch: lastBatch && "batch" in lastBatch ? lastBatch.batch : undefined,
    record: lastBatch && "record" in lastBatch ? lastBatch.record : undefined,
    revision:
      (lastBatch && "revision" in lastBatch ? lastBatch.revision : "") || state.start.configured_revision,
  };
  const filled = items.map((entry) => fillEntry(entry, ctx));
  return Array.isArray(raw) ? filled : filled[0];
}

import { active, dependent, review } from "../core/report/index.ts";
import { knownPage, visit } from "./report-visit.ts";
