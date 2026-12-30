import { parseArgs } from "node:util";
import { loadConfig } from "../core/config.ts";
import { attachmentGap } from "../jira/attachments.ts";
import { readTicket, ticketKey } from "../jira/client.ts";
import { investigate, type Ports, ticketPage } from "../jira/investigation.ts";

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
        question: option,
        after: option,
        done: { type: "boolean" },
        attachment: option,
        site: option,
      },
    });
    if (target && !extra.length) return { target, ...values };
  } catch {}
  throw new Error("Check the ticket arguments.");
}
type Options = Ports & { jira?: ReturnType<typeof loadConfig>["jira"] };
export async function ticket(args: string[], _input: string, options: Options = {}) {
  const flags = parse(args);
  const jira = options.jira ?? loadConfig(undefined, { safe: true }).jira;
  if (flags.attachment !== undefined || flags.site !== undefined) {
    if (
      flags.paste !== undefined ||
      flags.page !== undefined ||
      flags.snapshot !== undefined ||
      flags.after !== undefined ||
      flags.done
    )
      return "Gap. Use attachment mode alone. No Jira access. Continue independent checks.";
    return attachmentGap(flags, jira, options.run);
  }
  const key = ticketKey(flags.target, jira),
    number = flags.page ?? "1";
  if (!key || !/^(?:0*[1-9][0-9]*)$/.test(number) || !Number.isSafeInteger(Number(number)))
    throw new Error("Supply a ticket key and a positive page number.");
  if (flags.snapshot !== undefined && !/^[a-f0-9]{16}$/.test(flags.snapshot))
    throw new Error("Use the printed --snapshot value from page 1.");
  if (flags.question !== undefined || flags.after !== undefined || flags.done) {
    if (flags.paste !== undefined || flags.snapshot !== undefined)
      throw new Error("Gap. Supply one live issue and a question.");
    return investigate(
      { ...flags, key, page: Number(number), question: flags.question ?? "" },
      jira,
      options,
    );
  }
  const result = readTicket(key, jira, flags.paste, { full: true, run: options.run });
  if (result.failed) throw new Error(result.summary);
  return ticketPage(result, Number(number), flags.snapshot);
}
