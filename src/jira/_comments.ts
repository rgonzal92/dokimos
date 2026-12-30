import type { Runner } from "../core/remote.ts";
import { mask } from "../core/sanitize.ts";
import { call, type Jira, object, ticketPattern } from "./_auth.ts";
import { flatten } from "./_content.ts";
import { conflicts } from "./_lines.ts";

type Row = { id: string; body: string };
type Comments = { rows: Row[]; total: number; invalid: boolean; changed: boolean };
function parse(data: unknown): Comments {
  const values = object(data) ? data.comments : data;
  if (!Array.isArray(values)) return { rows: [], total: 0, invalid: true, changed: false };
  const seen = new Map<string, string>();
  const rows: Row[] = [];
  let changed = false;
  let invalid = false;
  for (const value of values) {
    const id = object(value) && value.id != null ? String(value.id) : "";
    const body = flatten(object(value) ? (value.body ?? value) : value);
    if (!body.trim()) {
      invalid = true;
      continue;
    }
    if (id && seen.has(id)) {
      if (seen.get(id) !== body) changed = true;
      continue;
    }
    seen.set(id, body);
    rows.push({ id, body });
  }
  return counted(rows, object(data) ? data : {}, values.length, invalid, changed);
}
function counted(
  rows: Row[],
  { startAt = 0, total }: Record<string, unknown>,
  length: number,
  invalid: boolean,
  changed: boolean,
): Comments {
  if (typeof startAt !== "number" || !Number.isSafeInteger(startAt) || startAt < 0)
    return { rows, total: rows.length, invalid: true, changed };
  const end = startAt + length;
  const count = total === undefined ? end : total;
  if (typeof count !== "number" || !Number.isSafeInteger(count) || count < end)
    return { rows, total: rows.length, invalid: true, changed };
  return { rows, total: count, invalid, changed };
}
const partial = (items: Comments) => items.invalid || items.changed || items.rows.length < items.total;
const identifiers = (items: Comments) =>
  new Map(items.rows.filter((row) => row.id).map((row) => [row.id, row.body]));
function merge(first: Comments, next: Comments): Comments {
  const total = Math.max(first.total, next.total);
  const known = identifiers(first),
    listed = identifiers(next);
  const changed =
    first.changed ||
    next.changed ||
    [...known.keys()].some((id) => listed.has(id) && known.get(id) !== listed.get(id));
  const listedBodies = new Set(next.rows.map((row) => row.body));
  if (
    !changed &&
    next.rows.length >= total &&
    first.rows.every(({ id, body }) => (id ? listed.has(id) : listedBodies.has(body)))
  )
    return { ...next, invalid: first.invalid || next.invalid };
  const bodies = new Set(first.rows.map((row) => row.body)),
    unnamed = new Set(first.rows.filter((row) => !row.id).map((row) => row.body));
  const extra = next.rows.filter(({ id, body }) => !known.has(id) && !(id ? unnamed : bodies).has(body));
  return { rows: first.rows.concat(extra), total, invalid: true, changed };
}
function cite({ rows, changed }: Comments) {
  const conflict = conflicts(rows.flatMap((row) => row.body.split("\n")));
  const warning = conflict.size ? "Gap. Possible conflicting comments.\n" : "";
  const note = changed ? "Gap. Jira returned different versions of the same comment.\n" : "";
  const lines = rows.map(
    ({ id, body }, i) => `Comment ${/^\d+$/.test(id) ? id : `#${i + 1}`} · Lead\n${body}`,
  );
  return warning + note + mask(lines.join("\n"));
}
function older(items: Comments, key: string, jira: Jira, run?: Runner) {
  const cmd = ["jira", "workitem", "comment", "list", "--key", key, "--json", "--paginate"];
  const { raw, stdout, code } = call(cmd, jira.ticket_timeout_seconds, run);
  const body = raw ?? (code === "ACLI_OUTPUT" ? stdout : undefined);
  if (body)
    try {
      const listed = parse(JSON.parse(body));
      if (listed.rows.length) return merge(items, listed);
    } catch {}
  return items;
}
export function comments(data: unknown, key: string, jira: Jira, full: boolean, run?: Runner) {
  const initial = parse(data === undefined ? [] : data);
  const found = key && partial(initial) ? older(initial, key, jira, run) : initial;
  const all = mask(found.rows.map((r) => r.body).join("\n")).trim();
  const comments = full
    ? all
    : mask(
        found.rows
          .slice(-3)
          .map((r) => r.body)
          .join("\n"),
      ).trim();
  return { comments, all, partial: partial(found), cited_comments: full ? cite(found) : "" };
}
export function links(rows: unknown) {
  const labels = new Map<string, string>();
  if (Array.isArray(rows))
    for (const row of rows) {
      const issue = object(row) && (row.outwardIssue || row.inwardIssue);
      if (!object(issue) || typeof issue.key !== "string" || !ticketPattern.test(issue.key)) continue;
      const text = flatten(object(issue.fields) ? issue.fields.summary : issue.summary);
      labels.set(issue.key, mask(`${issue.key} ${text}`.trim()));
    }
  return { related: [...labels.keys()], links: [...labels.values()].join("\n") };
}
