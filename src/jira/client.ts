import { readRegular } from "../core/files.ts";
import type { Runner } from "../core/remote.ts";
import { evidenceText, fence, mask, printable } from "../core/sanitize.ts";
import { call, field, type Jira, object, origin, ticketPattern } from "./_auth.ts";
import { comments, links } from "./_comments.ts";
import { flatten, header } from "./_content.ts";
import { extract } from "./_criteria.ts";
import { prose } from "./_lines.ts";

export { authStatus, criteriaConfigured, ticketKey } from "./_auth.ts";
export type Ticket = {
  summary: string;
  description: string;
  criteria: string;
  comments: string;
  failed: boolean;
  links: string;
  partial: boolean;
  site: string;
  key: string;
  claims: { status: string; source: string; expected: string }[];
  related: string[];
  cited_comments: string;
  grant_note: string;
  issuetype: string;
  status: string;
  resolution: string;
  prose: Record<string, string>;
  cited_criteria: string;
};
type Options = { full?: boolean; site?: string; run?: Runner; workspace?: string };
function empty(): Ticket {
  return {
    summary: "",
    description: "",
    criteria: "",
    comments: "",
    failed: false,
    links: "",
    partial: false,
    site: "",
    key: "",
    claims: [],
    related: [],
    cited_comments: "",
    grant_note: "",
    issuetype: "",
    status: "",
    resolution: "",
    prose: {},
    cited_criteria: "",
  };
}
function name(value: unknown) {
  const label = object(value) ? value.name : value;
  return typeof label === "string" && label.length <= 80 && printable(label)
    ? evidenceText(label.trim())
    : "";
}
function pasted(text: string) {
  const [summary = "", ...rest] = text.trim().split("\n");
  return header.test(summary) ? { description: text } : { summary, description: rest.join("\n") };
}
function followUpKey(key: string, site: string, options: Options) {
  return options.full && site && (!options.site || site === options.site) ? key : "";
}
function parse(raw: string, jira: Jira, key: string, options: Options) {
  const doc: unknown = key || raw.trimStart().startsWith("{") ? JSON.parse(raw) : pasted(raw);
  if (!object(doc)) throw new Error("Invalid ticket.");
  const site = origin(doc, key);
  const fields = Object.hasOwn(doc, "fields") ? doc.fields : doc;
  if (!object(fields)) throw new Error("Invalid ticket.");
  const summary = mask(flatten(fields.summary)).trim();
  const evidence = extract(fields, jira, site, key, options.workspace);
  if (!(summary + flatten(fields.description) + evidence.criteria).trim() && !fields.attachment)
    throw new Error("Invalid ticket.");
  const cited = evidence.claims.map((c) => `${c.status} [${c.source}] ${c.expected}`).join("\n");
  const full = !!options.full;
  const request = followUpKey(key, site, options);
  const data = Object.hasOwn(fields, "comment") ? fields.comment : fields.comments;
  const { all, ...notes } = comments(data, request, jira, full, options.run);
  return {
    ...empty(),
    ...evidence,
    ...notes,
    ...links(full ? fields.issuelinks : null),
    prose: site && !evidence.criteria && !notes.partial ? prose(site, key, evidence.description, all) : {},
    site,
    key: site ? key : "",
    summary,
    cited_criteria: cited || evidence.criteria,
    issuetype: name(fields.issuetype),
    status: name(fields.status),
    resolution: name(fields.resolution),
  };
}
function failure(reason: string) {
  return {
    ...empty(),
    failed: true,
    summary: `[WARN] Jira read unavailable (${reason}). Use --paste @file.`,
  };
}
function tryRecover(
  stdout: string | undefined,
  code: string | undefined,
  jira: Jira,
  key: string,
  options: Options,
) {
  if (!stdout || (code !== "ACLI_OUTPUT" && code !== "ACLI_FAILED")) return;
  try {
    const recovered = parse(stdout, jira, key, options);
    return recovered.key === key ? recovered : undefined;
  } catch {
    return;
  }
}
export function readTicket(key: string, jira: Jira, paste?: string | null, options: Options = {}): Ticket {
  if (paste != null) {
    try {
      const bytes = readRegular(paste.replace(/^@/, ""), { private: false, limit: 8 * 1024 * 1024 });
      return parse(new TextDecoder("utf8", { fatal: true }).decode(bytes), jira, "", options);
    } catch {
      throw new Error("Check the local ticket copy and permissions.");
    }
  }
  if (!ticketPattern.test(key)) return failure("invalid key");
  const fields = ["summary", "description", "comment", "issuetype", "status", "resolution"];
  if (field.test(jira.acceptance_criteria_field)) fields.push(jira.acceptance_criteria_field);
  if (options.full) fields.push("issuelinks");
  const { raw, stdout, code, reason, sandboxed } = call(
    ["jira", "workitem", "view", key, "--json", "--fields", fields.join(",")],
    jira.ticket_timeout_seconds,
    options.run,
  );
  if (raw === undefined) {
    const recovered = tryRecover(stdout, code, jira, key, options);
    return recovered ?? failure(sandboxed ? `acli jira workitem view, ${reason}` : reason);
  }
  try {
    return parse(raw, jira, key, options);
  } catch {
    return failure("invalid response");
  }
}

function searchRow(item: unknown) {
  if (!object(item) || typeof item.key !== "string" || !ticketPattern.test(item.key)) return "";
  const fields = object(item.fields) ? item.fields : item;
  const summary = evidenceText(mask(flatten(fields.summary)).replace(/\s+/g, " ").trim());
  const status = name(fields.status) || "unknown";
  const kind = name(fields.issuetype);
  return `${item.key} [${status}${kind ? ` / ${kind}` : ""}] ${summary || "(no summary)"}`;
}
function formatSearch(body: string, cap: number) {
  try {
    const parsed: unknown = JSON.parse(body);
    const items = Array.isArray(parsed)
      ? parsed
      : object(parsed) && Array.isArray(parsed.issues)
        ? parsed.issues
        : null;
    if (!items) return;
    const rows = items.slice(0, cap).map(searchRow).filter(Boolean);
    return rows.length
      ? fence(rows.join("\n"), { maxLines: cap + 2, maxChars: 6000 })
      : "No matching Jira issues found.";
  } catch {
    return;
  }
}
export function searchTickets(query: string, jira: Jira, options: { limit?: number; run?: Runner } = {}) {
  const phrase = query
    .replace(/["\\\r\n]+/g, " ")
    .replace(/\s+/g, " ")
    .trim();
  if (!phrase || phrase.length > 200) throw new Error("Supply a short non-empty Jira search phrase.");
  const cap = Math.min(Math.max(1, options.limit ?? 10), 20);
  const project = /^[A-Z][A-Z0-9_]*$/.test(jira.project_key) ? `project = "${jira.project_key}" AND ` : "";
  const jql = `${project}(summary ~ "${phrase}" OR description ~ "${phrase}") ORDER BY updated DESC`;
  const { raw, stdout, code, reason, sandboxed } = call(
    ["jira", "workitem", "search", "--jql", jql, "--json", "--limit", String(cap)],
    jira.ticket_timeout_seconds,
    options.run,
  );
  const body = raw ?? (code === "ACLI_OUTPUT" ? stdout : undefined);
  const formatted = body === undefined ? undefined : formatSearch(body, cap);
  if (formatted !== undefined) return formatted;
  const why =
    raw === undefined ? (sandboxed ? `acli jira workitem search, ${reason}` : reason) : "invalid response";
  return `[WARN] Jira search unavailable (${why}).`;
}
