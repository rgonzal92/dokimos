import { readRegular } from "../core/files.ts";
import type { Runner } from "../core/remote.ts";
import { evidenceText, mask, printable } from "../core/sanitize.ts";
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
type Options = { full?: boolean; site?: string; run?: Runner };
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
  const evidence = extract(fields, jira, site, key);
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
  const { raw, reason, sandboxed } = call(
    ["jira", "workitem", "view", key, "--json", "--fields", fields.join(",")],
    jira.ticket_timeout_seconds,
    options.run,
  );
  if (raw === undefined) return failure(sandboxed ? `acli jira workitem view, ${reason}` : reason);
  try {
    return parse(raw, jira, key, options);
  } catch {
    return failure("invalid response");
  }
}
