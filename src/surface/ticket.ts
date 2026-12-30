import { parseArgs } from "node:util";
import { loadConfig } from "../core/config.ts";
import { verifiedSite } from "../core/jira-claims.ts";
import { attachmentGap } from "../jira/attachments.ts";
import { readTicket, searchTickets, ticketKey } from "../jira/client.ts";
import { type Ports, readLinked, ticketPage } from "../jira/investigation.ts";

const option = { type: "string" } as const;
function parse(args: string[]) {
  try {
    const {
      values,
      positionals: [target, ...extra],
    } = parseArgs({
      args,
      allowPositionals: true,
      options: {
        page: option,
        paste: option,
        snapshot: option,
        links: option,
        question: option,
        attachment: option,
        site: option,
        search: { type: "boolean" },
        limit: option,
      },
    });
    if (target && !extra.length) return { target, ...values };
  } catch {}
  throw new Error("Check the ticket arguments.");
}
function runSearch(
  flags: ReturnType<typeof parse>,
  jira: ReturnType<typeof loadConfig>["jira"],
  options: Options,
) {
  if (
    flags.paste !== undefined ||
    flags.snapshot !== undefined ||
    flags.links !== undefined ||
    flags.question !== undefined ||
    flags.attachment !== undefined ||
    flags.site !== undefined
  )
    throw new Error("Use --search alone with a search phrase and optional --limit.");
  const limit = flags.limit ? Number(flags.limit) : 10;
  if (!Number.isInteger(limit) || limit < 1 || limit > 20)
    throw new Error("Use an integer --limit between 1 and 20.");
  return searchTickets(flags.target, jira, { limit, run: options.run });
}
type Options = Ports & { jira?: ReturnType<typeof loadConfig>["jira"]; workspace?: string };
function readLive(
  flags: ReturnType<typeof parse>,
  jira: ReturnType<typeof loadConfig>["jira"],
  workspace: string,
  options: Options,
) {
  const key = ticketKey(flags.target, jira),
    number = flags.page ?? "1";
  if (!key || !/^(?:0*[1-9][0-9]*)$/.test(number) || !Number.isSafeInteger(Number(number)))
    throw new Error("Supply a ticket key and a positive page number.");
  if (flags.snapshot !== undefined && !/^[a-f0-9]{16}$/.test(flags.snapshot))
    throw new Error("Use the printed --snapshot value from page 1.");
  if (flags.site !== undefined && verifiedSite(flags.site) !== flags.site)
    throw new Error("Supply a valid HTTPS Jira site origin.");
  const result = readTicket(key, jira, flags.paste, {
    full: true,
    site: flags.site,
    run: options.run,
    workspace,
  });
  if (result.failed) throw new Error(result.summary);
  if (flags.site && result.site !== flags.site)
    throw new Error("Gap. Could not verify this ticket on the requested Jira site.");
  if (flags.links !== undefined) {
    if (flags.paste !== undefined || flags.snapshot !== undefined || flags.page !== undefined)
      throw new Error("Use --links 1 or --links 2 alone on a live ticket.");
    const depth = Number(flags.links);
    if (depth !== 1 && depth !== 2) throw new Error("Use --links 1 or --links 2.");
    return `${ticketPage(result, 1, undefined, true)}\n${readLinked(result, depth, jira, { run: options.run, workspace })}`;
  }
  return ticketPage(result, Number(number), flags.snapshot);
}
export async function ticket(args: string[], _input: string, options: Options = {}) {
  const flags = parse(args);
  const jira = options.jira ?? loadConfig(undefined, { safe: true }).jira;
  const workspace = options.workspace ?? process.cwd();
  if (flags.search) return runSearch(flags, jira, options);
  if (flags.attachment !== undefined || flags.question !== undefined) {
    if (
      flags.paste !== undefined ||
      flags.page !== undefined ||
      flags.snapshot !== undefined ||
      flags.links !== undefined
    )
      return "Gap. Use attachment mode alone. No Jira access. Continue independent checks.";
    return attachmentGap({ ...flags, workspace }, jira, options.run);
  }
  return readLive(flags, jira, workspace, options);
}
