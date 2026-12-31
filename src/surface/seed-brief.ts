import { hash } from "node:crypto";
import { parseArgs } from "node:util";
import type * as v from "valibot";
import { changedLimits } from "../core/config.ts";
import type { existingTests, Plan } from "../core/plan/index.ts";
import { evidenceText, fenceJson } from "../core/sanitize.ts";
import { readLedger } from "../store/db.ts";
import { factScope, queryFacts } from "../store/facts.ts";
import { VERSION } from "../version.ts";
import { requireOption as check } from "./map-cli.ts";
import { generationLabel } from "./map-lookup.ts";
import type { gather } from "./plan-input.ts";

type Context = Awaited<ReturnType<typeof gather>>;
function json(value: unknown) {
  return fenceJson(value).replaceAll("\u2028", "\\u2028").replaceAll("\u2029", "\\u2029");
}

function page(
  plan: Plan,
  budget: number,
  after: string | undefined,
  project: (row: Plan["obligations"][number]) => unknown,
  next: (remaining: number, token: string) => string,
) {
  const revision = hash("sha256", JSON.stringify([plan.plan_id, plan.obligations])).slice(0, 16);
  const index = after ? Number(after.split(".")[1]) : 0;
  check(
    !after ||
      (Number.isSafeInteger(index) &&
        index > 0 &&
        index < plan.obligations.length &&
        after === `${revision}.${index}`),
    "The inventory changed or the cursor is invalid. Start again.",
  );
  return prefix(plan.obligations.slice(index), budget, project, (count) => {
    const end = index + count;
    const left = plan.obligations.length - end;
    return left ? next(left, end ? `${revision}.${end}` : "") : "";
  });
}

function prefix<T>(
  items: T[],
  budget: number,
  project: (item: T) => unknown,
  notice: (count: number) => string,
) {
  const rows: unknown[] = [];
  const empty = Buffer.byteLength(json([]));
  let end = 0;
  for (const item of items) {
    const row = project(item);
    budget -= Buffer.byteLength(json([row])) - empty + Number(rows.length > 0);
    if (budget < 0) break;
    rows.push(row);
    if (budget >= Buffer.byteLength(notice(rows.length))) end = rows.length;
  }
  return { rows: rows.slice(0, end), suffix: notice(end) };
}

export function inventoryReply(plan: Plan, args: string[]) {
  const { values } = parseArgs({ args, options: { after: { type: "string" }, bytes: { type: "string" } } });
  const limit = Number(values.bytes ?? 24000);
  check(Number.isSafeInteger(limit) && limit >= 256 && limit <= 30000, "Use --bytes from 256 to 30000.");
  const { rows, suffix } = page(
    plan,
    limit - Buffer.byteLength(`${json([])}\n`),
    values.after,
    ({ id, text, disposition }) => ({ id, text, disposition }),
    (_, token) => `\nCursor: ${token}`,
  );
  check(
    rows.length || !suffix,
    "Gap: Inventory record exceeds the reply budget. Check the saved plan before continuing.",
  );
  return json(rows) + suffix;
}

function excerpt(value: string, room: number) {
  let text = "";
  for (const c of evidenceText(value)) {
    room -= c === "\u2028" || c === "\u2029" ? 6 : Buffer.byteLength(JSON.stringify(c)) - 2;
    if (room < 3) break;
    text += c;
  }
  return `${text}…`;
}
const emptyText = Buffer.byteLength(json(""));

type Fields = Record<string, unknown>;
function put(body: Fields, missing: string[], key: string, value: unknown, room: number, prose = false) {
  if (!value) return;
  if (Array.isArray(value)) {
    const { rows } = prefix(
      value,
      room,
      (item) => item,
      () => "",
    );
    if (rows.length) body[key] = rows;
    if (rows.length < value.length) missing.push(key);
    return;
  }
  if (Buffer.byteLength(json(value)) - emptyText <= room) {
    body[key] = value;
    return;
  }
  missing.push(key);
  if (typeof value !== "string" || !prose || room < 3) return;
  const part = excerpt(value, room);
  const text = key === "criteria" ? part.slice(0, Math.max(0, part.lastIndexOf("\n"))) : part;
  if (text && Buffer.byteLength(json(text)) - emptyText <= room) body[key] = text;
}

function evidence(plan: Plan, ticket: Context["ticket"]) {
  const leads = plan.pages.flatMap((p) =>
    p.tests.map((test) => ({ page: p.route, test: test as v.InferOutput<typeof existingTests>[number] })),
  );
  const body: Fields = { obligations: [], unresolved: plan.gaps.length };
  const missing: string[] = [];
  put(body, missing, "goal", plan.default_goal?.join(" · "), 1200);
  put(body, missing, "summary", ticket?.summary || plan.request || plan.target, 2100, true);
  if (ticket && plan.request) put(body, missing, "request", plan.request, 2100, true);
  put(body, missing, "criteria", ticket?.cited_criteria, 5000, true);
  put(body, missing, "gaps", plan.gaps.map((g) => g.text).join("\n"), 1800, true);
  const first = leads[0];
  put(body, missing, "page", first?.page ?? plan.pages[0]?.route, 1200);
  if (first) {
    const { file, line: declaration, revision, title, link } = first.test;
    const test: Fields = { file, declaration, revision, link };
    put(test, missing, "title", title, 600, true);
    put(body, missing, "Existing Test", { page: first.page, test }, 2800);
  }
  const extras = [
    ["description", ticket?.description],
    ["test checks", first?.test.checks],
    ["additional tests", leads.slice(1)],
    ["affected pages", plan.pages.map((p) => [p.route, p.component, p.reason])],
    ["comments", ticket?.cited_comments || ticket?.comments],
  ] as const;
  return { body, missing, extras };
}

function cachedObservations(plan: Plan, { cfg, pages, routes }: Context) {
  try {
    const scope = factScope(cfg);
    if (!scope.context || !scope.build) return [];
    const db = readLedger(process.cwd());
    try {
      const hints: string[] = [];
      for (const route of [...new Set([...pages, ...routes, ...plan.pages.map((p) => p.route)])].slice(
        0,
        20,
      )) {
        for (const { summary, role, build } of queryFacts(db, {
          route_scope: route,
          ...scope,
          limit: 3 - hints.length,
        }).facts)
          hints.push(`${route} [cached observation] ${summary} (${role}, ${build})`);
        if (hints.length === 3) break;
      }
      return hints;
    } finally {
      db.close();
    }
  } catch {
    return ["Gap: Cached observations unavailable."];
  }
}

export function seedBrief(plan: Plan, found: Context, path: string) {
  const header = `Seeded ${plan.plan_id} · ${path}\n${plan.obligations.length} Obligations`;
  const root = found.cfg.repos.length === 1 && found.cfg.repos[0]?.root === "." ? " repo-root=." : "";
  const footer = `Discovery version=${VERSION} build=${plan.dokimos_build}${changedLimits(found.cfg.map)}${root} generation=${generationLabel(plan.generation)}`;
  const { body, missing, extras } = evidence(plan, found.ticket);
  put(body, missing, "cached observations", cachedObservations(plan, found), 600);
  const note = (keys: string[]) =>
    keys.length ? `Gap: Evidence omitted or shortened — ${keys.join(", ")}.\n` : "";
  const reserve = note([...missing, ...extras.filter(([, value]) => value?.length).map(([key]) => key)]);
  const limit = 24000 - Buffer.byteLength(`${header}\n\n${reserve}${footer}\n`);
  const { rows, suffix } = page(
    plan,
    limit - Buffer.byteLength(json(body)),
    undefined,
    ({ id, text }) => [id, text],
    (n, token) =>
      `Gap: ${n} Obligations omitted. ${token ? "" : "If a row is too large, check the saved plan. "}Run plans .dokimos/plans/${plan.plan_id}.md --inventory${token ? ` --after ${token}` : ""}\n`,
  );
  body.obligations = rows;
  for (const [key, value] of extras) {
    const room = limit - Buffer.byteLength(suffix + json({ ...body, [key]: "" }));
    put(body, missing, key, value, room, true);
  }
  return `${header}\n${json(body)}\n${note(missing)}${suffix}${footer}`;
}
