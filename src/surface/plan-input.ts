import { currentGeneration } from "../codemap/changes.ts";
import { loadConfig } from "../core/config.ts";
import { canonicalPageRoute } from "../core/endpoints.ts";
import type { Plan } from "../core/plan/index.ts";
import type { Runner as Jira } from "../core/remote.ts";
import { capLines, evidenceText, fence, fenceJson, mask, printable, shown } from "../core/sanitize.ts";
import { fetchVersions } from "../gitlab/client.ts";
import { readTicket, type Ticket, ticketKey } from "../jira/client.ts";
import type { Runner, readAsync } from "../store/read-process.ts";
import { targets } from "./_targets.ts";
import { paths, refresh, requireOption } from "./map-cli.ts";
import {
  answer,
  contextReaders,
  contextTarget,
  generationLabel,
  lookupMap,
  mapText,
  readInventories,
} from "./map-lookup.ts";
import type { Answer } from "./map-report.ts";
import { reconcile } from "./reconcile.ts";

export type Discovery = { jira?: Jira; run?: Runner; read?: typeof readAsync };
type Config = ReturnType<typeof loadConfig>;
type Scope = {
  target: string;
  base?: string;
  request?: string;
  pages?: string[];
  paste?: string;
  details?: boolean;
  inventory?: boolean;
  "no-sync"?: boolean;
};
function validateRequest(req: string, pages: string[]) {
  requireOption(
    req.trim() && req.length <= 512 && printable(req) && evidenceText(req) === req && mask(req) === req,
    "Use a concise, non-sensitive request phrase.",
  );
  for (const p of pages)
    requireOption(
      p.startsWith("/") && contextTarget({ target: p }),
      "Use a safe application route for --page.",
    );
}
export function prepare(o: Scope, goal?: string) {
  const cfg = loadConfig(undefined, { safe: true });
  const modes = [Boolean(o.base), Boolean(o.target), Boolean(o.request)].filter(Boolean).length;
  if (o.request && (o.target || o.base))
    requireOption(false, "Use either a ticket/target or --request, not both.");
  requireOption(
    modes === 1 && printable(o.target || o.base || o.request || "") && evidenceText(o.target) === o.target,
  );
  const req = o.request ?? "";
  const pages = o.pages ?? [];
  requireOption(!pages.length || !!req, "Use --page only with --request.");
  if (req) validateRequest(req, pages);
  const key = o.base || req ? "" : ticketKey(o.target, cfg.jira);
  requireOption(o.paste === undefined || (o.paste && key));
  requireOption(goal === undefined || key || req, "Use a ticket or --request with --goal.");
  if (!key && !o.base && !req)
    requireOption(contextTarget(o), "Use a safe application route, symbol or file.");
  const canonicalPages = [...new Set(pages.map((p) => canonicalPageRoute(p, cfg.map.frame_routes).route))];
  return { cfg, key, request: req, pages: canonicalPages, goal: requestedGoal(goal) } as const;
}
export async function requestCandidates(
  o: Scope,
  { run }: Discovery,
  { cfg, request: req }: ReturnType<typeof prepare>,
) {
  const synced = !o["no-sync"] && cfg.repos.length ? await refresh() : undefined;
  const { map, ledger } = paths();
  const found = answer(map, ledger, { mode: "find", target: req, max_nodes: 8000 }, run);
  const routes: string[] = [];
  if (found.outcome === "ok") {
    for (const m of found.text.matchAll(/(?:Related Page|Focus|Saved)\s+(\/[^\s()\]]+)/g)) {
      const route = canonicalPageRoute(m[1] ?? "", cfg.map.frame_routes).route;
      if (route && !routes.includes(route)) routes.push(route);
      if (routes.length >= 10) break;
    }
  }
  const gaps = synced?.lines ? synced.lines.slice(1) : [];
  if (found.outcome !== "ok") gaps.push(found.text);
  const body = [
    `Request: ${req}`,
    routes.length ? `Candidate Pages:\n${routes.map((r) => `- ${r}`).join("\n")}` : "Candidate Pages: None",
    ...gaps,
  ].join("\n");
  const prompt = routes.length
    ? "No plan seeded. Ask the user once to choose from the candidate Pages below, then re-run with --page <route>."
    : "No plan seeded. No candidate Pages matched in the saved Source Map. Ask the user for the Page route and re-run with --page <route>.";
  return `${prompt}\n${fence(body)}`;
}

export async function gather(
  o: Scope,
  { jira, run, read }: Discovery,
  plain = false,
  { cfg, key, request: req = "" } = prepare(o),
) {
  const ticket = key
    ? readTicket(key, cfg.jira, o.paste, { run: jira, workspace: process.cwd() })
    : undefined;
  const scope = targets(o, cfg, ticket);
  const synced = !o["no-sync"] && cfg.repos.length ? await refresh() : undefined;
  if (synced?.lines) scope.gaps.push(...synced.lines.slice(1));
  const input = { cfg, key, ticket, ...scope, synced: synced?.generation };
  const displayOnly = (display: () => string) => ({
    data: reconcile([], scope.gaps),
    display,
    key,
    request: req,
    ticket,
    cfg,
    lookupFailed: true,
  });
  if (o.details) {
    const { map, ledger } = paths();
    const text = lookupMap(
      map,
      ledger,
      { mode: "context", target: o.target, details: true },
      { strict: true, gaps: scope.gaps, run },
    );
    return displayOnly(() => text);
  }
  if (plain && !o.inventory) return displayOnly(() => plainContext(input, run));
  const jobs = inventoryJobs(input);
  const rows = jobs.length > 1 ? await readInventories(jobs, read) : serial(jobs, run);
  return { ...lookup(input, rows, run), request: req };
}

function inventoryJobs({ items, ticket }: Inputs) {
  return contextReaders(paths(), items, true, !!ticket);
}

function serial(jobs: ReturnType<typeof inventoryJobs>, run?: Runner) {
  const rows: Answer[] = [];
  for (const job of jobs) {
    const row = job.sync(run);
    if (row.outcome === "invalid") throw new Error(row.text);
    rows.push(row);
    if (row.outcome === "unavailable") break;
  }
  return rows;
}

export function savedTicket(cfg: Config, ticket: Ticket, run?: Runner) {
  const o = { target: ticket.key };
  try {
    const input = { cfg, key: ticket.key, ticket, ...targets(o, cfg, ticket) };
    const found = lookup(input, serial(inventoryJobs(input), run), run);
    if (currentGeneration(paths().map, cfg.repos, found.data.generation)) return found;
  } catch {
    return;
  }
}
type Inputs = ReturnType<typeof targets> & {
  cfg: Config;
  key: string;
  ticket?: Ticket;
  synced?: string | null;
};

function introduction({ ticket, items, gaps, sources }: Inputs, full = false) {
  const start: string[] = [];
  function excerpt(name: string, text: string, maxBytes: number) {
    const safe = evidenceText(text.trimEnd());
    const part = capLines(safe, { maxBytes });
    start.push(fence(part));
    if (part !== safe) start.push(`Gap: Additional ${name} omitted.`);
  }
  if (ticket) {
    excerpt(
      "ticket text",
      [ticket.summary, ticket.description, ticket.cited_criteria, ticket.cited_comments].join("\n"),
      full ? Infinity : 3000,
    );
    const clues = items.filter((t) => sources?.get(t) === "comments").map(shown);
    if (clues.length) excerpt("comment clues", `Comment clues (leads only): ${clues.join(", ")}`, 1000);
  }
  if (gaps.length) excerpt("gaps", [...new Set(gaps)].join("\n"), 1400);
  return start;
}

function unchecked(text: string, count: number) {
  return `${text} ${count} target${count === 1 ? "" : "s"} unchecked.`;
}

function plainContext(input: Inputs, run?: Runner) {
  const { items } = input;
  const jobs = contextReaders(paths(), items, false);
  let brief = introduction(input, items.length < 2);
  let generation: string | undefined;
  const notice = (i: number) =>
    i === items.length
      ? ""
      : `Gap: ${items.length - i} targets omitted. Run context --no-sync "<target>" for one remaining target at a time.\n${fence(`Next target: ${shown(items[i] ?? "")}`)}`;
  const remaining = () => 30000 - brief.reduce((n, line) => n + Buffer.byteLength(line) + 1, 0);
  let room = remaining();
  for (const [i, job] of jobs.entries()) {
    const packet = job.sync(run);
    if (packet.outcome === "ok") {
      const current = generationLabel(packet.generation);
      requireOption(
        !generation || (current === generation && current !== "unavailable"),
        "Map changed. Repeat this lookup.",
      );
      generation = current;
    }
    const text =
      packet.outcome === "unavailable" ? unchecked(packet.text, items.length - i) : mapText(packet, true);
    const size = Buffer.byteLength(text) + 1;
    if (items.length === 1 && size > room) {
      brief = introduction(input);
      room = remaining();
    }
    room -= size;
    if (room < Buffer.byteLength(notice(i + 1)) + Number(i + 1 < items.length)) {
      brief.push(notice(i));
      break;
    }
    brief.push(text);
    if (packet.outcome === "unavailable") break;
  }
  return brief.join("\n");
}

function lookup(input: Inputs, rows: Answer[], run?: Runner) {
  const { cfg, key, ticket, items, gaps } = input;
  const parts: unknown[] = [];
  const unavailable = rows.filter((r) => r.outcome === "unavailable");
  if (unavailable[0])
    gaps.push(unchecked(unavailable[0].text, items.length - rows.length + unavailable.length));
  for (const [i, row] of rows.entries()) {
    if (row.outcome === "ok") parts.push(row.data);
    else if (row.outcome !== "unavailable")
      gaps.push(items.length > 1 ? `${row.text} Target ${i + 1}.` : row.text);
  }
  const data = reconcile(parts, gaps);
  if (!items.length && cfg.repos.length) {
    const { map, ledger } = paths();
    data.generation = input.synced ?? answer(map, ledger, "generation", run).generation ?? "";
  }
  const display = () => fenceJson({ schema_version: 1, ...data });
  return { data, display, key, ticket, cfg, lookupFailed: parts.length < items.length };
}
function requestedGoal(goal?: string) {
  requireOption(
    goal === undefined ||
      goal === "auto" ||
      goal === "CHECK BEHAVIOR" ||
      goal === "REPRODUCE" ||
      goal === "VERIFY FIX",
    "Check --goal.",
  );
  return goal;
}
export function intent(
  goal: ReturnType<typeof requestedGoal>,
  found: Awaited<ReturnType<typeof gather>>,
): Plan["default_goal"] {
  if (found.request) {
    if (goal && goal !== "auto") return [goal, "User command"];
    return ["CHECK BEHAVIOR", "user request, no ticket"];
  }
  if (!goal) return;
  const { key, ticket, cfg } = found;
  requireOption(key && ticket, "Use a ticket or --request with --goal.");
  if (goal !== "auto") {
    return [goal, "User command"];
  }
  const basis = `Inferred from Jira ${ticket.issuetype || "unknown type"} (${ticket.status || "unknown status"})`;
  if (!/^(bug|defect)$/i.test(ticket.issuetype)) return ["CHECK BEHAVIOR", basis];
  const tracked = cfg.gitlab.components.length > 0;
  const deployed = tracked && fetchVersions(cfg).components.some((c) => c.links.includes(key));
  if (ticket.resolution || deployed)
    return [tracked || cfg.app.revision ? "VERIFY FIX" : "CHECK BEHAVIOR", basis];
  return ["CHECK BEHAVIOR", basis];
}
