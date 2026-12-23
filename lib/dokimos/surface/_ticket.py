"""Display paged ticket evidence and explicitly selected Jira links."""

import argparse
import fcntl
import hashlib
import os
import secrets
import stat
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import msgspec

from dokimos.core import SettingsError
from dokimos.core.config import Jira
from dokimos.core.files import personal_storage, safe_file
from dokimos.core.sanitize import MAX_LINES, evidence_text, fence
from dokimos.jira.client import Ticket, read_ticket

_PAGE_BYTES = 5600


def _text(ticket: Ticket, *, cite: bool = False) -> str:
    label = "Acceptance Criteria" if ticket.claims else "Acceptance Criteria · Leads only"
    fields = (
        ("Summary", ticket.summary),
        (label, ticket.cited_criteria()),
        ("Description", ticket.description),
        ("Comments", ticket.cited_comments if cite else ticket.comments),
        ("Linked issues", ticket.links),
    )
    text = "\n".join(f"{label}\n{body}" for label, body in fields if body)
    if ticket.partial:
        text = ("Gap. Some comments were unavailable.\n" if cite else "[Comments omitted]\n") + text
    if ticket.grant_note:
        text = f"{ticket.grant_note}\n{text}"
    return "\n".join(evidence_text(text).splitlines())


def _page(text: str, page: int, *, bounded: bool = False) -> tuple[str, str]:
    if not text and page == 1:
        return fence(""), ""
    start = 0
    chunk = ""
    for _ in range(page):
        if start == len(text):
            raise SettingsError("No such ticket page. Start at --page 1.")
        chunk = "".join(text[start : start + 6000].splitlines(keepends=True)[:MAX_LINES])
        if bounded:
            chunk = chunk.encode()[:_PAGE_BYTES].decode(errors="ignore")
        start += len(chunk)
    return fence(chunk), text[start:]


class _Investigation(msgspec.Struct):
    question: str
    started: float
    site: str = ""
    remaining: int = 5
    seconds: float = 60
    eligible: dict[str, int] = {}
    seen: dict[str, tuple[int, str]] = {}


def _read(state: _Investigation, key: str, jira: Jira) -> str:
    if key in state.seen:
        raise SettingsError("Gap. Already checked this ticket. Reuse the earlier evidence.")
    depth = state.eligible.get(key, 3)
    if depth > 2:
        raise SettingsError("Gap. Select a linked issue within two hops.")
    timeout = min(jira.ticket_timeout_seconds, int(state.seconds / 2))
    if timeout <= 0:
        raise SettingsError("Gap. No time left for a ticket and its older comments.")
    state.seen[key] = (0, "")
    state.remaining -= 1
    start = time.monotonic()
    bounded = msgspec.structs.replace(jira, ticket_timeout_seconds=timeout)
    ticket = read_ticket(key, bounded, full=True, site=state.site)
    state.seconds -= time.monotonic() - start
    if ticket.failed:
        raise SettingsError("Gap. Jira read failed or access denied. Leave this ticket unresolved.")
    if not ticket.site or len(ticket.site) > 261 or state.site and ticket.site != state.site:
        raise SettingsError("Gap. Could not verify this ticket on the original Jira site.")
    state.site = ticket.site
    source = f"{ticket.site} {ticket.key}\n"
    if depth < 2:
        for other in ticket.related:
            if len(state.eligible) >= 50 or len(other) > 80:
                source += "Gap. Additional links omitted.\n"
                break
            state.eligible.setdefault(other, depth + 1)
    return source + _text(ticket, cite=True)


def _next(state: _Investigation, key: str, jira: Jira, page: int) -> str:
    if state.remaining <= 0:
        raise SettingsError("Gap. The Jira lookup budget is exhausted.")
    if page == 1:
        text = _read(state, key, jira)
    else:
        expected, text = state.seen.get(key, (0, ""))
        if not text or page != expected:
            raise SettingsError("Gap. Use only the next printed page for this ticket.")
        state.remaining -= 1
    body, rest = _page(text, 1, bounded=True)
    if rest and not state.remaining:
        body += "\nGap. More evidence remains beyond the lookup budget."
    elif rest:
        body += f"\nContinue this ticket with --page {page + 1}"
    tail = rest.encode()[: state.remaining * _PAGE_BYTES + 4]
    state.seen[key] = (page + 1, tail.decode(errors="ignore"))
    return body


@contextmanager
def _sessions(now: float) -> Iterator[dict[str, _Investigation]]:
    path = personal_storage(create=True) / ("jira-" + hashlib.sha256(os.fsencode(Path.cwd())).hexdigest())
    flags = os.O_RDWR | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CREAT
    with os.fdopen(os.open(path, flags, 0o600), "r+b") as file:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode) or not safe_file(info, limit=1048576):
            raise PermissionError
        data = file.read(1048576)
        saved = msgspec.json.decode(data or b"{}", type=dict[str, _Investigation])
        active = {k: v for k, v in saved.items() if 0 <= now - v.started < 900}
        try:
            yield active
        finally:
            file.seek(0)
            file.write(msgspec.json.encode(active))
            file.truncate()


def _investigate(key: str, jira: Jira, args: argparse.Namespace) -> int:
    if args.paste is not None or not (args.question or "").strip() or len(key) > 80:
        raise SettingsError("Gap. Supply one live issue and a question.")
    if args.after is None and (args.done or args.page != 1):
        raise SettingsError("Gap. Use --after to continue or finish a question.")
    question = hashlib.sha256(msgspec.json.encode((args.question, jira))).hexdigest()
    now = time.time()
    with _sessions(now) as active:
        if args.after is None:
            if len(active) >= 4:
                raise SettingsError("Gap. Finish an active question before starting another.")
            cursor = secrets.token_hex(12)
            state = _Investigation(question, now, eligible={key: 0})
        else:
            cursor = args.after
            if cursor not in active or active[cursor].question != question:
                raise SettingsError("Gap. This continuation has expired or belongs to another question.")
            state = active[cursor]
        if args.done:
            if state.eligible.get(key) != 0 or args.page != 1:
                raise SettingsError("Gap. Use the original key and omit --page to finish this question.")
            del active[cursor]
            return 0
        text = _next(state, key, jira, args.page)
        active[cursor] = state
    print(text)
    print(f"Use --after {cursor} for this question. Finish with the original key and --done.")
    return 0


def run(args: argparse.Namespace, jira: Jira) -> int:
    from dokimos.jira.client import ticket_key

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
        return _investigate(key, jira, args)
    ticket = read_ticket(key, jira, args.paste, full=True)
    page, rest = _page(_text(ticket), args.page)
    print(page)
    if rest:
        print(f"Continue with the same command and --page {args.page + 1}")
    return int(ticket.failed)
