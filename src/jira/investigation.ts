import { hash } from "node:crypto";
import type { Runner } from "../core/remote.ts";
import { evidenceText, fence } from "../core/sanitize.ts";
import type { Jira } from "./_auth.ts";
import { readTicket, type Ticket } from "./client.ts";

function text(ticket: Ticket, cite: boolean) {
  const label = `Acceptance Criteria${ticket.claims.length ? "" : " · Leads only"}`;
  const fields = [
    ["Summary", ticket.summary],
    [label, ticket.cited_criteria],
    ["Description", ticket.description],
    ["Comments", cite ? ticket.cited_comments : ticket.comments],
    ["Linked issues", ticket.links],
  ];
  const partial = ticket.partial
    ? cite
      ? "Gap. Some comments were unavailable."
      : "[Comments omitted]"
    : "";
  const items = fields.filter(([, value]) => value).map((row) => row.join("\n"));
  return evidenceText([ticket.grant_note, partial, ...items].filter(Boolean).join("\n")).replace(
    /\r\n|[\r\v\f\u0085\u2028\u2029]/gu,
    "\n",
  );
}
function prefix(body: string, bytes: number, lines = Infinity, limit = Infinity) {
  let end = 0;
  for (const char of body) {
    bytes -= Buffer.byteLength(char);
    if (bytes < 0 || limit-- <= 0) break;
    end += char.length;
    if (char === "\n" && --lines <= 0) break;
  }
  return body.slice(0, end);
}
export function ticketPage(ticket: Ticket, page: number, snapshot?: string, cite = false) {
  const full = text(ticket, cite);
  const digest = hash("sha256", full).slice(0, 16);
  if (snapshot !== undefined && snapshot !== digest)
    throw new Error("Ticket changed between page reads. Restart from --page 1.");
  let rest = full;
  let chunk = "";
  for (let i = 0; i < page; i++) {
    if (i && !rest) throw new Error("No such ticket page. Start at --page 1.");
    chunk = prefix(rest, Infinity, 55, 6000);
    rest = rest.slice(chunk.length);
  }
  return (
    fence(chunk) +
    (rest ? `\nContinue with the same command and --page ${page + 1} --snapshot ${digest}` : "")
  );
}

export type Ports = { run?: Runner; workspace?: string };

function enqueueLinks(queue: [string, number][], related: string[], seen: Set<string>, nextHop: number) {
  for (const key of related) {
    if (queue.length >= 50) break;
    if (seen.has(key) || queue.some(([queued]) => queued === key)) continue;
    queue.push([key, nextHop]);
  }
}
export function readLinked(
  root: Ticket,
  depth: 1 | 2,
  jira: Jira,
  ports: Ports = {},
  maxTickets = 5,
): string {
  if (!root.site || !root.key) return "Gap. Linked ticket lookup requires a live verified Jira issue.";
  const seen = new Set<string>([root.key]);
  const queue: [string, number][] = root.related.slice(0, 50).map((k) => [k, 1]);
  const sections: string[] = [];
  const gaps: string[] = root.related.length > 50 ? ["Gap. Additional links omitted."] : [];
  while (queue.length && sections.length < maxTickets) {
    const [key, hop] = queue.shift() ?? ["", 0];
    if (!key || key.length > 80 || seen.has(key)) continue;
    seen.add(key);
    const item = readTicket(key, jira, null, { full: true, site: root.site, ...ports });
    if (item.failed || item.site !== root.site) {
      gaps.push(`Gap. Linked issue ${key} unavailable or on another Jira site.`);
      continue;
    }
    sections.push(`${item.site} ${item.key} (hop ${hop})\n${prefix(text(item, true), 4000, 45)}`);
    if (hop < depth) enqueueLinks(queue, item.related, seen, hop + 1);
  }
  if (queue.some(([k]) => !seen.has(k))) gaps.push("Gap. Linked ticket lookup budget reached.");
  const out = [...sections, ...gaps].join("\n\n");
  return out ? fence(out, { maxBytes: 22000, maxLines: 300 }) : "No readable linked issues.";
}
