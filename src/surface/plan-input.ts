import * as v from "valibot";
import { changedFiles, currentGeneration } from "../codemap/changes.ts";
import { loadConfig } from "../core/config.ts";
import { inventory, type Plan } from "../core/plan/index.ts";
import { evidenceText, fence, fenceJson, printable } from "../core/sanitize.ts";
import { fetchVersions } from "../gitlab/client.ts";
import { readTicket, type Ticket, ticketKey } from "../jira/client.ts";
import { paths, refresh, requireOption } from "./map-cli.ts";
import { answer, contextTarget, lookupMap } from "./map-lookup.ts";

type Config = ReturnType<typeof loadConfig>;
type Data = v.InferOutput<typeof inventory>;
type Scope = {
  target: string;
  base?: string;
  paste?: string;
  details?: boolean;
  inventory?: boolean;
  "no-sync"?: boolean;
};
function targets(o: Scope, cfg: Config, ticket?: Ticket) {
  const gaps: string[] = [],
    items: string[] = [];
  if (o.base) {
    for (const repo of cfg.repos) {
      const files = changedFiles(repo.root, o.base);
      if (!files) gaps.push(`Gap: could not read branch changes for ${repo.id}`);
      else items.push(...files.map((p) => `${repo.id}:${p}`));
    }
  } else if (ticket) {
    const text = [ticket.summary, ticket.description, ticket.criteria, ticket.comments].join("\n");
    items.push(
      ...(text.match(
        /(?:^|(?<=\s))\/[\w/:-]+|\b\w+\.(?:tsx?|jsx?|cs|graphql)\b|\b[A-Z][a-z]+(?:[A-Z]\w+)+\b/gm,
      ) ?? []),
    );
    if (ticket.failed || ticket.partial) gaps.push("Gap: ticket unavailable or incomplete.");
  } else items.push(o.target);
  const unique = [...new Set(items)];
  if (!unique.length) gaps.push("Gap: no specific source target. Verify Pages with Find and Trace.");
  if (unique.length > 20) gaps.push(`Gap: ${unique.length - 20} additional targets unchecked.`);
  return { items: unique.slice(0, 20), gaps };
}
function merge(result: Data, next: Data) {
  requireOption(
    !result.generation || result.generation === next.generation,
    "Map changed. Repeat this lookup.",
  );
  result.generation = next.generation;
  for (const page of next.pages) {
    const saved = result.pages.find((p) => p.route === page.route);
    if (!saved) result.pages.push(page);
    else
      for (const row of page.obligations)
        if (!saved.obligations.some((o) => o.id === row.id)) saved.obligations.push(row);
  }
  result.gaps = [...new Set([...result.gaps, ...next.gaps])];
  for (const o of next.general) if (!result.general.some((x) => x.id === o.id)) result.general.push(o);
  result.omitted_routes.push(...next.omitted_routes);
  for (const [k, n] of Object.entries(next.omitted)) {
    const count = typeof n === "number" ? n : Object.values(n).reduce((a, b) => a + b, 0);
    result.omitted[k] = Number(result.omitted[k] ?? 0) + count;
  }
}
function unique(data: Data) {
  const ids = new Map<string, Data["general"][number]>();
  for (const page of [...data.pages, { route: "", obligations: data.general }]) {
    for (const row of page.obligations) {
      const prior = ids.get(row.id);
      if (!prior) ids.set(row.id, row);
      else if (page.route && !prior.also.includes(page.route)) prior.also.push(page.route);
    }
    const kept = page.obligations.filter((o) => ids.get(o.id) === o);
    page.obligations.splice(0, page.obligations.length, ...kept);
  }
  return data;
}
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
  const { items, gaps } = targets(o, cfg, ticket);
  if (!o["no-sync"] && cfg.repos.length) gaps.push(...(await refresh()).split("\n").slice(1));
  return lookup(o, plain, { cfg, key, ticket, items, gaps });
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
function lookup(
  o: Scope,
  plain: boolean,
  input: ReturnType<typeof targets> & { cfg: Config; key: string; ticket?: Ticket },
) {
  const { cfg, key, ticket, items, gaps } = input;
  const result = v.parse(inventory, { gaps });
  const { map, ledger } = paths(),
    brief: string[] = [];
  if (o.details) {
    const text = lookupMap(
      map,
      ledger,
      { mode: "context", target: o.target, details: true },
      { strict: true, gaps },
    );
    return { data: result, display: () => text, key, ticket, cfg };
  }
  if (ticket)
    brief.push(
      fence([ticket.summary, ticket.description, ticket.cited_criteria, ticket.cited_comments].join("\n")),
    );
  for (const target of items) {
    if (plain && !o.inventory) {
      brief.push(lookupMap(map, ledger, { mode: "context", target }));
      continue;
    }
    const row = answer(map, ledger, { mode: "context", target, inventory: true });
    if (row.outcome === "invalid") throw new Error(row.text);
    if (row.outcome !== "ok") result.gaps.push(row.text);
    else merge(result, v.parse(inventory, row.data));
  }
  const data = unique(result);
  const display = () =>
    o.inventory ? fenceJson({ schema_version: 1, ...data }) : [...brief, ...data.gaps].join("\n");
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
