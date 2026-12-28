import { changedLimits } from "../core/config.ts";
import type { Plan } from "../core/plan/index.ts";
import { evidenceText, fenceJson } from "../core/sanitize.ts";
import { VERSION } from "../version.ts";
import type { gather } from "./plan-input.ts";

type Context = Awaited<ReturnType<typeof gather>>;
function evidence(plan: Plan, ticket: Context["ticket"]) {
  const leads = plan.pages.flatMap((p) => p.tests.map((test) => ({ page: p.route, test })));
  return [
    ["goal", plan.default_goal?.join(" · ")],
    ["criteria", ticket?.cited_criteria],
    ["summary", ticket?.summary || plan.target],
    ["gaps", plan.gaps.map((g) => g.text).join("\n")],
    ["Existing Test", leads[0]],
    ["description", ticket?.description],
    ["additional tests", leads.slice(1)],
    ["affected pages", plan.pages.map((p) => [p.route, p.component, p.reason])],
    ["comments", ticket?.cited_comments || ticket?.comments],
  ] as const;
}

export function inventoryReply(plan: Plan) {
  return fenceJson(plan.obligations.map(({ id, text, disposition }) => ({ id, text, disposition })));
}

function excerpt(value: string, room: number) {
  let text = "";
  for (const c of evidenceText(value)) {
    room -= Buffer.byteLength(JSON.stringify(c)) - 2;
    if (room < 3) break;
    text += c;
  }
  return `${text}…`;
}

export function seedBrief(plan: Plan, found: Context, path: string) {
  const header = `Seeded ${plan.plan_id} · ${path}\n${plan.obligations.length} Obligations`;
  const root = found.cfg.repos.length === 1 && found.cfg.repos[0]?.root === "." ? " repo-root=." : "";
  const footer = `Discovery version=${VERSION} build=${plan.dokimos_build}${changedLimits(found.cfg.map)}${root}`;
  const gap = "Gap: Additional evidence omitted.";
  const recover = ` Read saved obligations with plans ${plan.plan_id} --inventory.`;
  const body: Record<string, unknown> = {};
  const limit = 24000 - Buffer.byteLength(`${header}\n\n${gap}${recover}\n${footer}\n`);
  const fits = () => Buffer.byteLength(fenceJson(body)) <= limit;
  let omitted = false;
  body.obligations = plan.obligations.map(({ id, text }) => [id, text]);
  if (Buffer.byteLength(fenceJson(body)) > limit - 1024) {
    delete body.obligations;
    omitted = true;
  }
  for (const [key, value] of evidence(plan, found.ticket)) {
    if (!value || (Array.isArray(value) && !value.length)) continue;
    body[key] = value;
    if (fits()) continue;
    delete body[key];
    omitted = true;
    if (typeof value === "string") {
      const room = limit - Buffer.byteLength(fenceJson({ ...body, [key]: "" }));
      if (room >= 3) body[key] = excerpt(value, room);
    }
    break;
  }
  const note = body.obligations ? gap : gap + recover;
  return [header, fenceJson(body), ...(omitted ? [note] : []), footer].join("\n");
}
