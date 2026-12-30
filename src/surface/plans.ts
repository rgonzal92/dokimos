import { hash, randomBytes } from "node:crypto";
import { existsSync } from "node:fs";
import { join, resolve } from "node:path";
import { parseArgs } from "node:util";

type Database = ReturnType<typeof connectLedger>;

import { buildHash } from "../core/build.ts";
import { knownId, loadConfig } from "../core/config.ts";
import { emptyTicket, jiraNotice } from "../core/jira-notice.ts";
import {
  completeSelection,
  confirm,
  describe,
  type Merges,
  type PageDiff,
  type Plan,
  prepareSelection,
  priorCaseMatch,
  render,
  seed,
  select,
  update,
} from "../core/plan/index.ts";
import { privateFolder, publishText, runLock } from "../core/private.ts";
import {
  approvedClaim,
  compactCases,
  inputs,
  type Ticket,
  validateEntry,
  validateStart,
} from "../core/report/index.ts";
import { evidenceText, fence, fenceJson, printable, shown } from "../core/sanitize.ts";
import { ticketKey } from "../jira/client.ts";
import { connectLedger, write } from "../store/db.ts";
import { requireUpgrade } from "../store/migrate.ts";
import {
  citations,
  DuplicatePlan,
  linkPlan,
  listPlans,
  readPlan,
  savedPlan,
  savePlan,
} from "../store/plans.ts";
import { priorRuns } from "../store/prior.ts";
import { requireOption as check, paths } from "./map-cli.ts";
import { generationLabel } from "./map-lookup.ts";
import { freshness } from "./plan-check.ts";
import { type Discovery, gather, intent, prepare, requestCandidates } from "./plan-input.ts";
import {
  completedCases,
  type StartServices,
  snapshot as snapshotForRun,
  startContext,
  startPlan,
} from "./report/index.ts";
import { inventoryReply, seedBrief } from "./seed-brief.ts";

type Services = StartServices & Discovery & { brief?: typeof seedBrief };
const dir = () => resolve(".dokimos/plans");
const word = { type: "string" } as const,
  flag = { type: "boolean" } as const;
function nameOf(given: string) {
  const name = given.replace(/^\.dokimos\/plans\/([\w.-]+)\.md$/, "$1");
  check(knownId(name) && shown(name) === name, "Use a short, non-sensitive plan name.");
  return name;
}
function checkIdentity({
  ticket,
  request,
  target,
  base,
  pasted,
}: Pick<Plan, "ticket" | "request" | "target" | "base" | "pasted">) {
  check(
    [ticket, request, target, base].every(
      (s) => !s || (s.length <= 512 && printable(s) && evidenceText(s) === s && !s.includes("…")),
    ),
    "Stop. Cannot safely verify the complete plan identity.",
  );
  const modes = [Boolean(base), Boolean(target), Boolean(request)].filter(Boolean).length;
  check(
    modes === 1 &&
      (!pasted || ticket) &&
      (!request || (!ticket && !pasted)) &&
      ticket === ticketKey(target, { project_key: ticket.split("-")[0] ?? "" }),
    "Stop. The plan target and ticket do not match.",
  );
}
const revision = (plan: Plan) => hash("sha256", JSON.stringify(plan));
function identity(plan: Plan) {
  const { plan_id, ticket, request, target, base, pasted, created_ms, final, generation, obligations } = plan;
  return fenceJson({
    plan_id,
    ticket,
    ...(request ? { request } : {}),
    target,
    base,
    pasted,
    created_ms,
    status: final ? "final" : "draft",
    generation: generationLabel(generation),
    revision: revision(plan),
    obligations: obligations.length,
  });
}
function inspect(args: string[]) {
  check(args.length === 2 && args[1] === "--inspect");
  const id = nameOf(args[0] ?? "");
  const plan = savedPlan(paths().ledger, id);
  check(plan, "No saved row in this snapshot. Confirm the original attempt ended before retrying.");
  checkIdentity(plan);
  return identity(plan);
}
function publish(plan: Plan) {
  try {
    privateFolder(dir(), true);
    const name = `${plan.plan_id}.md`;
    const kept = publishText(join(dir(), name), render(plan));
    return `.dokimos/plans/${name}${kept ? ` · Preserved prior text in ${kept}` : ""}`;
  } catch {
    throw saved(plan.plan_id, "Could not confirm Markdown publication.");
  }
}
function show(plan: Plan, context?: Awaited<ReturnType<typeof gather>>, brief = seedBrief) {
  const path = publish(plan);
  try {
    if (context) return brief(plan, context, path);
    const goal = plan.default_goal ? `\n${fence(`Case Intent: ${plan.default_goal.join(" · ")}`)}` : "";
    return `${path}\n${identity(plan)}${goal}\n${describe(plan)}`;
  } catch {
    throw saved(plan.plan_id, "Could not format the reply.");
  }
}
function fresh(target: string) {
  const slug = target
    .replace(/[^\w]+/g, "-")
    .slice(0, 40)
    .replace(/^-+|-+$/g, "");
  return `${slug && shown(slug) === slug ? slug : "plan"}-${randomBytes(4).toString("hex")}`;
}
function saved(id: string, reason = "Duplicate plan ID.") {
  return new Error(
    `Plan ${id} already saved. ${reason} Verify ID and ticket with plans ${id} --inspect. Do not reseed.`,
  );
}
function checkNew(id: string) {
  const { ledger } = paths();
  if (existsSync(ledger) && savedPlan(ledger, id)) throw saved(id);
  check(
    !existsSync(join(dir(), `${id}.md`)),
    `Markdown already exists. Stop and verify plans ${id} --inspect.`,
  );
}
function save(plan: Plan) {
  try {
    const db = connectLedger(paths().ledger);
    try {
      savePlan(db, plan);
    } finally {
      db.close();
    }
  } catch (error) {
    if (error instanceof DuplicatePlan) throw saved(plan.plan_id);
    throw new Error(
      `Could not confirm the plan write. Stop and check plans ${plan.plan_id} --inspect before retrying.`,
    );
  }
}
function request(args: string[], context: boolean) {
  const {
    values: v,
    tokens,
    positionals: [target = "", ...extra],
  } = parseArgs({
    args,
    allowPositionals: true,
    tokens: true,
    options: {
      diff: word,
      paste: word,
      goal: word,
      request: word,
      page: { type: "string", multiple: true },
      "no-sync": flag,
      details: flag,
      inventory: flag,
      seed: word,
      name: word,
    },
  });
  const names = tokens.filter((t) => t.kind === "option" && t.name !== "page").map((t) => t.name);
  check(names.length === new Set(names).size);
  check(context ? v.name === undefined : v.seed === undefined && !v.details && !v.inventory);
  const given = context ? v.seed : v.name,
    plain = context && given === undefined;
  check(!extra.length && [v.details, v.inventory, given].filter(Boolean).length <= 1);
  check(v.goal === undefined || !plain || !!v.request);
  check(v.diff === undefined || !!v.diff);
  check(!v.details || target.startsWith("/"));
  const id = plain ? "" : nameOf(given ?? fresh(target || v.diff || v.request || ""));
  return { id, plain, options: { ...v, target, base: v.diff, pages: v.page ?? [] } };
}
async function create(args: string[], context: boolean, services: Services) {
  const { id, plain, options: v } = request(args, context);
  const input = prepare(v, v.goal);
  if (input.request && !input.pages.length) return requestCandidates(v, services, input);
  if (!plain)
    checkIdentity({
      ticket: input.key,
      request: input.request,
      target: v.target,
      base: v.diff ?? "",
      pasted: !!v.paste,
    });
  if (!plain || !v["no-sync"]) requireUpgrade(process.cwd());
  if (!plain) checkNew(id);
  const found = await gather(v, services, plain, input);
  if (plain) return found.display();
  const plan = seed(id, v.target, found.data, {
    ticket: found.key,
    request: input.request,
    requestPages: input.pages,
    base: v.diff,
    pasted: !!v.paste,
    goal: intent(input.goal, found),
    explicit: !!v.goal && v.goal !== "auto",
    now: Date.now(),
    build: buildHash(),
  });
  save(plan);
  return show(plan, context ? found : undefined, services.brief);
}
async function compare(plan: Plan, args: string[], services: Services) {
  const { values: v } = parseArgs({ args, options: { paste: word, "no-sync": flag } });
  check(!plan.pasted || v.paste, "Supply the same local ticket with --paste.");
  const pages = plan.request ? plan.pages.map((p) => p.route) : [];
  const context = await gather(
    { ...v, target: plan.target, base: plan.base, request: plan.request || undefined, pages },
    services,
  );
  return freshness(plan, context);
}
function prior(db: Database, plan: Plan, runs: string[]) {
  const done = new Set<string>();
  const explicit = runs.length > 0;
  const names = explicit ? runs : plan.run_ids.filter((_, i) => plan.run_links[i]);
  const verify = priorRuns(db, names, explicit, (run, snapshot) => {
    const matches = priorCaseMatch(plan, run, validateStart(snapshot.start));
    if (!matches) return;
    for (const actual of completedCases(snapshot.grade())) if (matches(actual)) done.add(actual.id);
  });
  return { done, verify };
}
function options(args: string[]) {
  function many(flag: string) {
    const i = args.indexOf(flag);
    if (i < 0) return [];
    const end = args.findIndex((a, j) => j > i && a.startsWith("--"));
    const [, ...values] = args.splice(i, (end < 0 ? args.length : end) - i);
    check(values.length);
    return values;
  }
  const named = many("--cases"),
    runs = many("--prior-runs");
  const { values: v } = parseArgs({
    args,
    options: {
      run: word,
      "emit-only": flag,
      "batch-size": word,
      mode: word,
      command: word,
      "next-batch": flag,
    },
  });
  const { mode = "regression", command = "run" } = v;
  check(!!v.run !== !!v["emit-only"] && (!v.run || knownId(v.run)));
  check(!runs.length || v["next-batch"]);
  check(!v.run || !runs.includes(v.run), "Use a different run name from each --prior-runs reference.");
  check(mode === "smoke" || mode === "regression" || mode === "comprehensive");
  check(command === "test" || command === "run");
  return {
    run: v.run,
    runs,
    next: v["next-batch"],
    choice: {
      mode,
      command,
      named: named.length ? named : undefined,
      size: Number(v["batch-size"] ?? 0),
    } as const,
  };
}
function resolvedRules(plan: Plan, draft: ReturnType<typeof prepareSelection>, snapshot: Ticket) {
  const resolved = new Set(Object.keys(snapshot.inferred));
  if (!snapshot.site) return resolved;
  for (const c of plan.cases) {
    if (!c.requested) continue;
    const criteria = draft.cases.find((row) => row.id === c.id)?.criteria;
    if (criteria && approvedClaim(snapshot, plan.ticket, criteria, c.expected, c.source)) resolved.add(c.id);
  }
  return resolved;
}
function preview({ plan_link, ...content }: ReturnType<typeof select>) {
  const body = { ...content, cases: compactCases(validateStart(content).cases) };
  const original = JSON.stringify(body);
  validateEntry(original);
  return fenceJson(body, (json) => {
    validateEntry(json);
    validateStart(inputs(JSON.parse(json))[0]);
    check(json === original, "Printing this start safely would change its text. Use plans start with --run.");
  });
}
async function start(db: Database, plan: Plan, args: string[], services: Services) {
  const { choice, next, runs, run } = options(args);
  const link = run ? randomBytes(16).toString("hex") : "";
  const progress = next ? prior(db, plan, runs) : undefined;
  const opts = { ...choice, link, done: progress?.done };
  if (!run) return preview(select(plan, opts));
  const draft = prepareSelection(plan, opts);
  const context = startContext(process.cwd(), services);
  const evidence =
    choice.command === "test"
      ? await (await import("./inference.ts")).infer(plan, draft, services)
      : plan.pasted
        ? emptyTicket("pasted")
        : snapshotForRun(process.cwd(), draft, services.jira);
  const { snapshot } = evidence;
  const { inferred } = snapshot;
  const opened = completeSelection(draft, resolvedRules(plan, draft, snapshot));
  const { plan_link, cases, ...content } = opened;
  const linked = { ...plan, run_ids: [...plan.run_ids, run], run_links: [...plan.run_links, link] };
  const commit = startPlan(opened, context, evidence);
  commitStart(db, inferred, () => {
    progress?.verify();
    linkPlan(db, plan, run, link);
    commit(db, run);
    savePlan(db, linked, plan);
  });
  try {
    const reply = {
      run,
      ...content,
      cases: compactCases(cases),
      inferred,
      jira_notice: jiraNotice(evidence, draft, plan),
    };
    return [show(linked), ...Object.values(context.versions?.notes ?? {}), fenceJson(reply)].join("\n");
  } catch {
    throw new Error(
      `Run ${run} already started. Could not confirm the plan copy or reply. Check report ${run}. Do not restart. Republish with plans ${plan.plan_id}.`,
    );
  }
}
function commitStart(db: Database, inferred: Ticket["inferred"], persist: () => void) {
  const immediate = Object.keys(inferred).length > 0;
  const release = runLock(process.cwd());
  try {
    write(db, persist, immediate ? 0 : undefined);
  } catch (error) {
    if (immediate && (error as NodeJS.ErrnoException)?.code === "SQLITE_BUSY")
      throw new Error("The ledger is busy. Retry plans start to recheck the source before testing.");
    throw error;
  } finally {
    release();
  }
}
function editRecord(plan: Plan, args: string[]): unknown {
  const { values, tokens } = parseArgs({
    args,
    tokens: true,
    options: { record: word, "expected-revision": word },
  });
  check(values.record && tokens.length === Object.keys(values).length);
  const expected = values["expected-revision"];
  if (expected !== undefined) {
    check(/^[a-f0-9]{64}$/.test(expected), "Use the revision from --inspect.");
    check(
      expected === revision(plan),
      `The plan changed. Check plans ${plan.plan_id} --inspect and reconcile before retrying.`,
    );
  }
  return JSON.parse(values.record);
}
function configuredFrameRoutes() {
  try {
    return loadConfig(undefined, { safe: true }).map.frame_routes;
  } catch {
    return [];
  }
}
function editReply(base: string, merges: Merges, warnings: string[], pageDiffs: PageDiff[]) {
  const parts = [base];
  for (const w of warnings) parts.push(w);
  if (pageDiffs.length) {
    const lines = pageDiffs.map((d) => `${d.id}: ${d.before.join(", ") || "none"} -> ${d.after.join(", ")}`);
    parts.push(`Pages updated:\n${fence(lines.join("\n"))}`);
  }
  if (merges.length) {
    const merged = merges.slice(0, 30);
    parts.push(
      `Read the current Markdown above for surviving IDs and links.\n${fenceJson({ merged, omitted: merges.length - merged.length })}`,
    );
  }
  return parts.join("\n");
}
function existing(db: Database, [op, ...args]: string[], services: Services) {
  if (!op || op === "--init") {
    check(!args.length);
    if (op) privateFolder(dir(), true);
    return listPlans(db).join("\n") || "No saved plans.";
  }
  const action = ["save", "confirm", "check", "start"].includes(op);
  const name = nameOf(action ? (args.shift() ?? "") : op);
  const plan = readPlan(db, name);
  if (!action && args[0] === "--inventory") return inventoryReply(plan, args.slice(1));
  checkIdentity(plan);
  if (!action) {
    check(!args.length);
    return show(plan);
  }
  if (op === "check") return compare(plan, args, services);
  if (op === "start") return start(db, plan, args, services);
  const data = editRecord(plan, args);
  const merges: Merges = [];
  const warnings: string[] = [];
  const pageDiffs: PageDiff[] = [];
  const saveOpts = { frameRoutes: configuredFrameRoutes(), warnings, pageDiffs };
  const proof = citations(process.cwd());
  const edited =
    op === "save"
      ? update(plan, data, proof, merges, saveOpts)
      : confirm(plan, data, merges, proof, saveOpts);
  savePlan(db, edited, plan);
  return editReply(show(edited), merges, warnings, pageDiffs);
}
export async function plans(cmd: string, args: string[], services: Services = {}) {
  if (cmd === "context") return create(args, true, services);
  if (args.includes("--inspect")) return inspect(args);
  if (args[0] === "seed") return create(args.slice(1), false, services);
  const db = connectLedger(paths().ledger);
  try {
    return await existing(db, args, services);
  } finally {
    db.close();
  }
}
