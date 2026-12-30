import { hash, randomBytes } from "node:crypto";
import type { Runner } from "../core/remote.ts";
import { evidenceText, fence } from "../core/sanitize.ts";
import type { Jira } from "./_auth.ts";
import { Gap, type Publication, type Retry, type Session, sessions } from "./_sessions.ts";
import type { Ticket } from "./client.ts";
import { readTicket } from "./client.ts";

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
function prefix(text: string, bytes: number, lines = Infinity, limit = Infinity) {
  let end = 0;
  for (const char of text) {
    bytes -= Buffer.byteLength(char);
    if (bytes < 0 || limit-- <= 0) break;
    end += char.length;
    if (char === "\n" && --lines <= 0) break;
  }
  return text.slice(0, end);
}
export function ticketPage(ticket: Ticket, page: number, snapshot?: string) {
  const full = text(ticket, false);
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

type Request = { key: string; question: string; page: number; after?: string; done?: boolean };
export type Ports = {
  publication?: Publication;
  retry?: Retry;
  run?: Runner;
  workspace?: string;
  now?: () => number;
  clock?: () => number;
};
function includeLinks(state: Session, ticket: Ticket, depth: number) {
  if (depth >= 2) return "";
  for (const key of ticket.related) {
    if (Object.keys(state.eligible).length >= 50 || key.length > 80)
      return "Gap. Additional links omitted.\n";
    state.eligible[key] ??= depth === 0 ? 1 : 2;
  }
  return "";
}
function reserve(state: Session, key: string, jira: Jira) {
  if (state.pending)
    throw new Gap("Gap. Already checked or pending. Close the question with --done if blocked.");
  if (state.seen[key]) throw new Gap("Gap. Already checked this ticket. Reuse the earlier evidence.");
  const depth = state.eligible[key];
  if (depth === undefined) throw new Gap("Gap. Select a linked issue within two hops.");
  const seconds = Math.min(jira.ticket_timeout_seconds, Math.floor(state.ms / 2000));
  if (seconds <= 0) throw new Gap("Gap. No time left for a ticket and its older comments.");
  const pending = randomBytes(16).toString("hex");
  const { site, ms } = state;
  state.pending = pending;
  state.seen[key] = [0, ""];
  state.remaining--;
  state.ms -= seconds * 2000;
  return { pending, site, ms, seconds, depth };
}
function resume(state: Session, key: string, page: number) {
  const saved = state.seen[key];
  if (!saved?.[1] || saved[0] !== page) throw new Gap("Gap. Use only the next printed page for this ticket.");
  state.remaining--;
  return saved[1];
}
function next(state: Session, key: string, page: number, contents: string, cursor: string) {
  const bytes = 5600;
  const chunk = prefix(contents, bytes, 55);
  const rest = contents.slice(chunk.length);
  let body = fence(chunk);
  if (rest)
    body += state.remaining
      ? `\nContinue this ticket with --page ${page + 1}`
      : "\nGap. More evidence remains beyond the lookup budget.";
  state.seen[key] = [page + 1, prefix(rest, state.remaining * bytes + 4)];
  return `${body}\nUse --after ${cursor} for this question. Finish with the original key and --done.`;
}
function begin(question: string, key: string, started: number): Session {
  return { question, started, site: "", remaining: 5, ms: 60000, eligible: { [key]: 0 }, seen: {} };
}
export function investigate(request: Request, jira: Jira, ports: Ports) {
  const { key, question, page, after, done } = request;
  if (!question.trim() || key.length > 80) throw new Gap("Gap. Supply one live issue and a question.");
  if (after === undefined && (done || page !== 1))
    throw new Gap("Gap. Use --after to continue or finish a question.");
  const digest = hash("sha256", JSON.stringify([question, jira]));
  const now = ports.now ?? Date.now;
  const workspace = ports.workspace ?? process.cwd();
  const cursor = after ?? `v2-${randomBytes(12).toString("hex")}`;
  const work = sessions(
    workspace,
    now,
    (active, started) => {
      if (after === undefined && (active[cursor] || Object.keys(active).length >= 4))
        throw new Gap("Gap. Finish an active question before starting another.");
      const state = after === undefined ? begin(digest, key, started) : active[cursor];
      if (state?.question !== digest)
        throw new Gap("Gap. This continuation has expired or belongs to another question.");
      if (done) {
        if (state.eligible[key] !== 0 || page !== 1)
          throw new Gap("Gap. Use the original key and omit --page to finish this question.");
        delete active[cursor];
        return state.pending ? "Question closed. An already sent Jira read may still finish." : "";
      }
      if (!state.remaining) throw new Gap("Gap. The Jira lookup budget is exhausted.");
      if (page !== 1) return next(state, key, page, resume(state, key, page), cursor);
      const work = reserve(state, key, jira);
      active[cursor] = state;
      return work;
    },
    after,
    ports.publication,
    ports.retry,
  );
  if (typeof work === "string") return work;
  const clock = ports.clock ?? (() => performance.now());
  const start = clock();
  const item = readTicket(key, { ...jira, ticket_timeout_seconds: work.seconds }, null, {
    full: true,
    site: work.site,
    run: ports.run,
  });
  const ms = work.ms - Math.max(0, clock() - start);
  return sessions(
    workspace,
    now,
    (active) => {
      const state = active[cursor];
      if (state?.pending !== work.pending || state.question !== digest || state.site !== work.site)
        throw new Gap("Gap. This question expired or was closed.");
      delete state.pending;
      state.ms = ms;
      if (item.failed || !item.site || item.site.length > 261 || (state.site && item.site !== state.site)) {
        if (!after) delete active[cursor];
        throw new Gap(
          item.failed
            ? "Gap. Jira read failed or access denied. Leave this ticket unresolved."
            : "Gap. Could not verify this ticket on the original Jira site.",
        );
      }
      state.site = item.site;
      const data = `${item.site} ${item.key}\n${includeLinks(state, item, work.depth)}${text(item, true)}`;
      return next(state, key, page, data, cursor);
    },
    after,
    ports.publication,
    ports.retry,
  );
}
