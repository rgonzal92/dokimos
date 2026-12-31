import { changedFiles } from "../codemap/changes.ts";
import { allowed, type loadConfig } from "../core/config.ts";
import { moduleRoutesForShell, urlPath } from "../core/endpoints.ts";
import { sourceExtension } from "../core/models.ts";
import { shown } from "../core/sanitize.ts";
import type { Ticket } from "../jira/client.ts";

type Config = ReturnType<typeof loadConfig>;
type Selection = { items: string[]; gaps: string[]; sources?: Map<string, string> };

const limit = 20;
function route(value: string, cfg: Config) {
  if (value.startsWith("//") || (!value.startsWith("/") && !allowed(cfg.app, value, true))) return;
  const raw = urlPath(value);
  if (/^\/(?:[\w:-]+\/)*[\w:-]*$/.test(raw) && shown(raw) === raw) return raw;
}
function clue(token: string, cfg: Config) {
  const value = token
    .replace(/^\[[^\]]*\]\((.*)\)$/, "$1")
    .replace(/^(?:[`'"([]|<(?!\/))+|[`'")>\],;!]+$/g, "")
    .replace(/(?<![./])\.$/, "");
  if (value.startsWith("/") || /^https?:/i.test(value)) return route(value, cfg);
  if (/^[A-Z][a-z]+[A-Z]\w+$/.test(value)) return value;
  const path = value.replace(/^\.\//, "").replace(/:\d+(?::\d+)?$/, "");
  if (
    !sourceExtension.test(path) ||
    shown(path) !== path ||
    !/^(?:[\w.-]+:)?[\w.-]+(?:\/[\w.-]+)*$/.test(path)
  )
    return;
  if (path.split(/[:/]/).includes(".")) return;
  if (path.includes(":") && !cfg.repos.some((repo) => path.startsWith(`${repo.id}:`))) return;
  return path;
}
function* tokens(text: string) {
  for (const [token] of text.matchAll(/\S+/g)) {
    if (token.length > 4096) continue;
    if (/[?#]|\/\/|:\//.test(token)) yield token;
    else yield* token.split(/[,;]/);
  }
}
function ticketTargets(ticket: Ticket, cfg: Config) {
  const sources = new Map<string, string>(),
    guesses = new Map<string, string>();
  for (const field of ["summary", "description", "criteria", "comments"] as const) {
    for (const raw of tokens(ticket[field])) {
      const target = clue(raw, cfg);
      if (!target) continue;
      const bucket = target.startsWith("/") || sourceExtension.test(target) ? sources : guesses;
      if (!bucket.has(target)) bucket.set(target, field);
    }
  }
  for (const [target, field] of guesses) sources.set(target, field);
  return sources;
}
function diffTargets(cfg: Config, base: string, gaps: string[]) {
  const sources = new Map<string, string>();
  for (const repo of cfg.repos) {
    const files = changedFiles(repo.root, base);
    if (!files) gaps.push(`Gap: could not read branch changes for ${repo.id}`);
    else for (const path of files) sources.set(`${repo.id}:${path}`, "diff");
  }
  return sources;
}
export function targets(
  o: { target: string; base?: string; request?: string; pages?: string[] },
  cfg: Config,
  ticket?: Ticket,
  search = true,
): Selection {
  const gaps: string[] = [];
  if (ticket?.failed || ticket?.partial) gaps.push("Gap: ticket unavailable or incomplete.");
  if (!search) return { items: [], gaps };
  let sources = new Map<string, string>();
  if (o.base) {
    sources = diffTargets(cfg, o.base, gaps);
  } else if (o.request) {
    if (ticket) sources = ticketTargets(ticket, cfg);
    for (const p of o.pages ?? []) {
      sources.set(p, "request");
      for (const mod of moduleRoutesForShell(p, cfg.map.frame_routes)) sources.set(mod, "request");
    }
  } else if (ticket) {
    sources = ticketTargets(ticket, cfg);
  } else sources.set(o.target, "direct");
  return select(sources, gaps);
}
function select(sources: Map<string, string>, gaps: string[]) {
  const items: string[] = [],
    sample: string[] = [];
  for (const [target, field] of sources) {
    if (items.length < limit) items.push(target);
    else if (sample.length < 3) sample.push(`${field} ${shown(target)}`);
    else break;
  }
  const unchecked = sources.size - limit;
  if (!items.length) gaps.push("Gap: no specific source target found.");
  if (unchecked > 0) {
    const more = unchecked > sample.length ? ` and ${unchecked - sample.length} more` : "";
    gaps.push(`Gap: ${unchecked} additional targets unchecked. ${sample.join(", ")}${more}.`);
  }
  return { items, gaps, sources };
}
