import { currentGeneration } from "../codemap/changes.ts";
import { loadConfig } from "../core/config.ts";
import type { Plan } from "../core/plan/index.ts";
import { capLines, evidenceText, fence, fenceJson, printable, shown } from "../core/sanitize.ts";
import { fetchVersions } from "../gitlab/client.ts";
import { readTicket, type Ticket, ticketKey } from "../jira/client.ts";
import { targets } from "./_targets.ts";
import { paths, refresh, requireOption } from "./map-cli.ts";
import { answer, contextTarget, generationLabel, lookupMap, mapText } from "./map-lookup.ts";
import { reconcile } from "./reconcile.ts";

type Config = ReturnType<typeof loadConfig>;
type Scope = {
  target: string;
  base?: string;
  paste?: string;
  details?: boolean;
  inventory?: boolean;
  "no-sync"?: boolean;
};
function validRoute(target: string) {
  const path = target.split(/[?#]/, 1)[0] ?? "";
  try {
    const decoded = decodeURIComponent(target);
    return (
      printable(decoded) &&
      evidenceText(decoded) === decoded &&
      !/\s|%2f/i.test(path) &&
      !/\\|\/\/|\/\.{1,2}(?:\/|$)/.test(decodeURIComponent(path))
    );
  } catch {
    return false;
  }
}
export function prepare(o: Scope, goal?: string) {
  const cfg = loadConfig(undefined, { safe: true });
  requireOption(
    !!o.base !== !!o.target && printable(o.target || o.base || "") && evidenceText(o.target) === o.target,
  );
  const key = o.base ? "" : ticketKey(o.target, cfg.jira);
  requireOption(o.paste === undefined || (o.paste && key));
  requireOption(goal === undefined || key, "Use a ticket with --goal.");
  if (!key && !o.base) {
    requireOption(contextTarget(o), "Use a route, symbol or file.");
    if (o.target.startsWith("/")) requireOption(validRoute(o.target), "Use a safe application route.");
  }
  return { cfg, key, goal: requestedGoal(goal) } as const;
}

export async function gather(o: Scope, plain = false, { cfg, key } = prepare(o)) {
  const ticket = key ? readTicket(key, cfg.jira, o.paste) : undefined;
  const scope = targets(o, cfg, ticket);
  const synced = !o["no-sync"] && cfg.repos.length ? await refresh() : undefined;
  if (synced?.lines) scope.gaps.push(...synced.lines.slice(1));
  return lookup(o, plain, { cfg, key, ticket, ...scope, synced: synced?.generation });
}

export function savedTicket(cfg: Config, ticket: Ticket) {
  const o = { target: ticket.key };
  try {
    const found = lookup(o, false, { cfg, key: ticket.key, ticket, ...targets(o, cfg, ticket) });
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

function plainContext(input: Inputs) {
  const { map, ledger } = paths();
  const { items } = input;
  let brief = introduction(input, items.length < 2);
  let generation: string | undefined;
  const notice = (i: number) =>
    i === items.length
      ? ""
      : `Gap: ${items.length - i} targets omitted. Run context --no-sync "<target>" for one remaining target at a time.\n${fence(`Next target: ${shown(items[i] ?? "")}`)}`;
  const remaining = () => 30000 - brief.reduce((n, line) => n + Buffer.byteLength(line) + 1, 0);
  let room = remaining();
  for (const [i, target] of items.entries()) {
    const packet = answer(map, ledger, { mode: "context", target });
    if (packet.outcome === "ok") {
      const current = generationLabel(packet.generation);
      requireOption(
        !generation || (current === generation && current !== "unavailable"),
        "Map changed. Repeat this lookup.",
      );
      generation = current;
    }
    const text = mapText(packet, true);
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
  }
  return brief.join("\n");
}

function lookup(o: Scope, plain: boolean, input: Inputs) {
  const { cfg, key, ticket, items, gaps } = input;
  const parts: unknown[] = [];
  const { map, ledger } = paths();
  if (o.details) {
    const text = lookupMap(
      map,
      ledger,
      { mode: "context", target: o.target, details: true },
      { strict: true, gaps },
    );
    return { data: reconcile([], gaps), display: () => text, key, ticket, cfg };
  }
  if (plain && !o.inventory)
    return { data: reconcile([], gaps), display: () => plainContext(input), key, ticket, cfg };
  for (const target of items) {
    const row = answer(map, ledger, { mode: "context", target, inventory: true }, undefined, !!ticket);
    if (row.outcome === "invalid") throw new Error(row.text);
    if (row.outcome !== "ok") gaps.push(row.text);
    else parts.push(row.data);
  }
  const data = reconcile(parts, gaps);
  if (!items.length && cfg.repos.length) {
    data.generation = input.synced ?? answer(map, ledger, "generation").generation ?? "";
  }
  const display = () => fenceJson({ schema_version: 1, ...data });
  return { data, display, key, ticket, cfg };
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
  if (!goal) return;
  const { key, ticket, cfg } = found;
  requireOption(key && ticket, "Use a ticket with --goal.");
  if (goal !== "auto") {
    return [goal, "User command"];
  }
  const basis = `Inferred from Jira ${ticket.issuetype || "unknown type"} (${ticket.status || "unknown status"})`;
  if (!/^(bug|defect)$/i.test(ticket.issuetype)) return ["CHECK BEHAVIOR", basis];
  const status = ticket.status.toLowerCase();
  const resolved =
    ticket.resolution ||
    /^(?:(?:ready for |in )?(?:qa|test|testing|staging|review)|code review|resolved|done)$/.test(status);
  const tracked = cfg.gitlab.components.length > 0;
  if (!resolved && !(tracked && fetchVersions(cfg).components.some((c) => c.links.includes(key)))) {
    const open = /^(open|reopened|new|to do|backlog|in progress|in development)$/.test(status);
    return [open ? "REPRODUCE" : "CHECK BEHAVIOR", basis];
  }
  return [tracked || cfg.app.revision ? "VERIFY FIX" : "CHECK BEHAVIOR", basis];
}
