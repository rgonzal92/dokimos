"""Display paged ticket evidence and explicitly selected Jira links."""

import argparse

from dokimos.core import SettingsError
from dokimos.core.config import Jira
from dokimos.jira.client import read_ticket, ticket_key
from dokimos.jira.investigation import Request, investigate, ticket_page


def run(args: argparse.Namespace, jira: Jira) -> int:
    if args.attachment is not None or args.site is not None:
        from dokimos.jira.attachments import attachment_gap

        if args.paste is not None or args.page is not None or args.after is not None or args.done:
            print("Gap. Use attachment mode alone. No Jira access. Continue independent checks.")
        else:
            print(attachment_gap(jira, args.key, args.site, args.attachment, args.question))
        return 0
    if args.page is None:
        args.page = 1
    key = ticket_key(args.key, jira)
    if not key or args.page < 1:
        raise SettingsError("Supply a ticket key and a positive page number.")
    if args.question is not None or args.after is not None or args.done:
        if args.paste is not None:
            raise SettingsError("Gap. Supply one live issue and a question.")
        text = investigate(Request(key, args.question, args.after, args.page, args.done), jira)
        if text:
            print(text)
        return 0
    ticket = read_ticket(key, jira, args.paste, full=True)
    page, rest = ticket_page(ticket, args.page)
    print(page)
    if rest:
        print(f"Continue with the same command and --page {args.page + 1}")
    return int(ticket.failed)
