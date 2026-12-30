import { isWorkspaceTrusted } from "../core/files.ts";
import { verifiedSite } from "../core/jira-claims.ts";
import type { Runner } from "../core/remote.ts";
import { fence } from "../core/sanitize.ts";
import { call, type Jira, object, origin, ticketKey } from "./_auth.ts";

const manual = "still, excerpt or timestamped description";
const media = new Map([
  ["image/png", { extension: /\.png$/i, ask: "still" }],
  ["image/jpeg", { extension: /\.jpe?g$/i, ask: "still" }],
  ["text/plain", { extension: /\.txt$/i, ask: "excerpt" }],
  ["video/mp4", { extension: /\.mp4$/i, ask: "timestamped description" }],
]);
function followUp({ filename, mimeType, size, durationSeconds }: Record<string, unknown>) {
  const type = typeof mimeType === "string" ? media.get(mimeType) : undefined;
  if (!type || typeof filename !== "string" || !type.extension.test(filename))
    return { reason: "Unsupported or inconsistent file type.", ask: manual };
  if (typeof size !== "number" || !Number.isInteger(size) || size <= 0 || size > 30000)
    return { reason: "Unknown or excessive size.", ask: manual };
  if (
    mimeType === "video/mp4" &&
    !(typeof durationSeconds === "number" && durationSeconds > 0 && durationSeconds <= 60)
  )
    return { reason: "Unknown or excessive duration.", ask: manual };
  return { reason: "No approved content reader.", ask: type.ask };
}
function member(rows: unknown, key: string, id: string) {
  if (!Array.isArray(rows)) throw new Error();
  const matching = rows.filter(object).filter((row) => String(row.id) === id);
  const row = matching[0];
  if (!row || matching.length !== 1 || ("issueKey" in row && row.issueKey !== key)) throw new Error();
  return row;
}
type Lookup = { jira: Jira; key: string; site: string; id: string; run?: Runner };
function metadata({ jira, key, site, id, run }: Lookup) {
  function read(...args: string[]): unknown {
    const { raw, stdout, code } = call(
      ["jira", "workitem", ...args],
      Math.min(jira.ticket_timeout_seconds, 30),
      run,
    );
    const body = raw ?? (code === "ACLI_OUTPUT" ? stdout : undefined);
    if (!body || Buffer.byteLength(body) > 15000) throw new Error();
    return JSON.parse(body);
  }
  try {
    const issue = read("view", key, "--json", "--fields", "attachment");
    if (!object(issue) || origin(issue, key) !== site || !object(issue.fields)) throw new Error();
    const attached = member(issue.fields.attachment, key, id);
    const row = member(read("attachment", "list", "--key", key, "--json"), key, id);
    if (![2, 3].some((v) => row.self === `${site}/rest/api/${v}/attachment/${id}`)) throw new Error();
    for (const field of ["self", "mimeType", "filename", "size", "durationSeconds"]) {
      if (field in attached && attached[field] !== row[field]) throw new Error();
    }
    const { reason, ask } = followUp(row);
    return { reason: `${key} attachment ${id}. ${reason}`, ask };
  } catch {
    return { reason: "Unverified issue or attachment.", ask: manual };
  }
}
function trustedAttachments(jira: Jira, site: string, workspace?: string) {
  return (
    !!jira.allow_attachment_metadata &&
    site === jira.trusted_criteria_site &&
    !!workspace &&
    isWorkspaceTrusted(workspace)
  );
}
function check({ jira, site, id, key, run, workspace }: Lookup & { workspace?: string }) {
  if (!/^[1-9][0-9]{0,18}$/.test(id)) return { reason: "Supply a numeric attachment ID.", ask: manual };
  if (verifiedSite(site) !== site) return { reason: "Supply the approved HTTPS Jira site.", ask: manual };
  const project = jira.project_key.toUpperCase();
  if (!key || key.length > 100 || key.split("-")[0] !== project || !trustedAttachments(jira, site, workspace))
    return { reason: "Attachment access disabled for this site or project.", ask: manual };
  return metadata({ jira, site, id, key, run });
}
type Flags = { target: string; site?: string; attachment?: string; question?: string; workspace?: string };
export function attachmentGap(
  { target, site = "", attachment: id = "", question = "", workspace }: Flags,
  jira: Jira,
  run?: Runner,
) {
  if (!/^[\p{L}\p{N}_ ?:!(),'-]{1,240}$/u.test(question) || !/\p{L}/u.test(question))
    return "Gap. Name one short question without links. No Jira access. Continue independent checks.";
  const key = jira.project_key ? ticketKey(target, jira) : "";
  const { reason, ask } = check({ jira, key, site, id, run, workspace });
  return `Gap. ${reason} The Guard limits this check to metadata only. Continue independent checks. At the end ask for the smallest relevant ${ask}.\n${fence(question)}`;
}
