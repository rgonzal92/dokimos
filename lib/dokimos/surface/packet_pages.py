"""Lay out the Pages of one Context Packet within their byte budgets, from a Dossier already read."""

import re
from collections import Counter
from collections.abc import Iterable, Iterator
from pathlib import Path

import msgspec

from dokimos.codemap import NON_CODE
from dokimos.codemap.sync import ASSETS, SUFFIXES
from dokimos.core.obligations import TicketTerms
from dokimos.core.sanitize import evidence_text, mask
from dokimos.jira.client import TICKET_KEY, Ticket
from dokimos.store import codemap_store as store
from dokimos.store.navigation import TEST_PREVIEW, Spec

FILE_SUFFIXES = SUFFIXES | ASSETS | {f".{ext}" for ext in NON_CODE} | {".log", ".py", ".sql", ".toml"}
PAGE_BUDGET = 1000
FINDINGS_BUDGET = 250
# Filler words that would match code by chance.
STOPWORDS = frozenset(
    """about above after again all also and any are because been before being below but can cannot
    could did does doing done down each either even ever every few for from further had has have having
    her here hers him his how into its itself just let like may might more most must need not now off
    once only other our out over own same she should since some such than that the their them then there
    these they this those through too under until upon use used user users very via want was way were
    what when where which while who whom why will with within without would yet you your""".split()
)


def _heading(lead: store.PageLead) -> str:
    route = lead.page.route_pattern
    shown = "" if lead.reason == route else f" {lead.reason}"
    return f"{route}{shown}" + (f" · component {lead.component}" if lead.component else "")


def _headings(leads: tuple[store.PageLead, ...], omitted: tuple[str, ...]) -> list[str]:
    lines = [_heading(lead) for lead in leads]
    if omitted:
        listed = ", ".join(omitted)
        if len(raw := listed.encode()) > 300:
            listed = raw[:300].decode(errors="ignore").rpartition(", ")[0] + " and others"
        lines.append(f"Gaps: affected Pages not shown ({len(omitted)}): {listed}")
    return lines


def _routes(leads: Iterable[store.PageLead]) -> list[str]:
    return [lead.page.route_pattern for lead in leads]


def _fit(leads: tuple[store.PageLead, ...], more: tuple[str, ...]) -> tuple[store.PageLead, ...]:
    """The leading Pages that fit the budget beside the routes left out."""
    routes = tuple(_routes(leads))
    for count in range(len(leads), 0, -1):
        headings = _headings(leads[:count], routes[count:] + more)
        if len(evidence_text("\n".join(headings)).encode()) <= PAGE_BUDGET:
            return leads[:count]
    return ()


def _promoted(lead: store.PageLead, site: str) -> store.PageLead:
    """Say why a named Page comes first. A reason that only repeats the route adds nothing."""
    page = lead.page
    if page.reason == page.route_pattern:
        page = msgspec.structs.replace(page, reason="")
    return msgspec.structs.replace(lead, page=page, ticket_site=site)


def choose_pages(ranking: store.PacketRanking) -> tuple[store.PageLead, ...]:
    """The Pages that fit, best first.

    A Page that the ticket names goes first when the other keyword matches would push it out. Named
    Pages with no keyword match keep the top places, then those that did not fit, then the others,
    whose headings stay as short as they were. A Git lead is marked only when its heading fitted
    before the ticket's names were ranked.
    """
    leads, more, first = ranking.pages.leads, ranking.pages.more, ranking.first or ranking.pages
    fitted = set(_routes(_fit(first.leads, first.more)))
    if not ranking.keyword:
        unmarked = (msgspec.structs.replace(lead, git_reason=None) for lead in leads)
        pairs = zip(leads, unmarked, strict=True)
        return _fit(tuple(x if x.page.route_pattern in fitted else plain for x, plain in pairs), more)

    def place(front: list[store.PageLead]) -> tuple[store.PageLead, ...]:
        moved = set(_routes(front))
        rest = (lead for lead in leads if lead.page.route_pattern not in moved)
        return _fit((*front, *rest), tuple(route for route in more if route not in moved))

    front, kept = [lead for lead in leads if lead.ticket_site is not None], list[store.PageLead]()
    for lead in first.leads:
        if lead.page.route_pattern in ranking.named:
            if lead.page.route_pattern in fitted:
                kept.append(lead)
            else:
                front.append(_promoted(lead, ranking.named[lead.page.route_pattern]))
    shown = place(front)
    return shown if set(_routes(kept)) <= set(_routes(shown)) else place(front + kept)


def _rank_tests(
    indexed: list[tuple[int, list[Spec]]], summary: str, details: str, leads: tuple[store.PageLead, ...]
) -> list[tuple[int, Spec]]:
    ignored = STOPWORDS | {"show", "change", "check", "find"}
    terms = store.words(re.sub(rf"\b{TICKET_KEY.pattern}\b", "", summary)) - ignored
    context = store.words(details) - ignored - terms
    candidates = [
        (i, spec, store.words(spec.title))
        for i, (_, pairs) in enumerate(indexed)
        for spec in pairs
        if spec.title != "[withheld]"
    ]
    frequency = Counter(term for *_, words in candidates for term in words)
    routes = [store.words(route) for route in _routes(leads)]
    ranked = []
    for i, spec, words in candidates:
        words = {w for w in words if len(w) > 2}
        score = sum(1 / frequency[w] for w in sorted(words & terms))
        score += sum(0.25 / frequency[w] for w in sorted(words & context))
        score += len(terms & store.words(spec.file.rsplit("/", 1)[-1]))
        score += len(terms & routes[i])
        ranked.append((-score, i, spec.file, spec.line, spec))
    first: dict[tuple[str, str], tuple[int, Spec]] = {}
    rest = []
    for _, i, _, _, spec in sorted(ranked):
        file = spec.repo, spec.file
        if file in first:
            rest.append((i, spec))
        else:
            first[file] = i, spec
    return [*first.values(), *rest]


def _with_checks(
    details: list[store.PageDetails], placed: list[tuple[int, Spec, str]], room: int
) -> Iterator[tuple[int, str]]:
    """Use the room the titles left to show what the strongest matches assert."""
    for i, spec, entry in placed:
        if (summary := details[i].checks.get(spec)) and summary.checks:
            more = f", +{summary.more} more" if summary.more else ""
            checks = f" [checks {', '.join(summary.checks)}{more}]"
            if (size := len(checks.encode())) <= room:
                entry += checks
                room -= size
        yield i, entry


def _test_previews(
    leads: tuple[store.PageLead, ...],
    details: list[store.PageDetails],
    ticket: Ticket | None,
    focused: bool,
) -> list[str]:
    indexed = [(found.tests, found.specs) for found in details]
    counts = [
        f"\n  Existing Tests ({count})" if count else " · Existing Tests (0 indexed)" for count, _ in indexed
    ]
    omitted = [count for count, _ in indexed]
    marker = " …"
    room = TEST_PREVIEW - sum(
        len((label + (marker if count else "")).encode())
        for label, count in zip(counts, omitted, strict=True)
    )
    ranked = _rank_tests(
        indexed,
        ticket.summary if ticket else "",
        " ".join((ticket.criteria, ticket.description)) if ticket else "",
        leads,
    )
    reserve = [
        len(evidence_text(f"; {spec.label(True)} [title omitted]").encode()) if focused and i == 0 else 0
        for i, spec in ranked[:3]
    ]
    placed = []
    for n, (i, spec) in enumerate(ranked):
        separator = " " if omitted[i] == indexed[i][0] else "; "
        entry = evidence_text(f"{separator}{spec.label(focused)} — {spec.title}")
        if focused and spec.line and len(entry.encode()) + sum(reserve[n + 1 :]) > room:
            entry = evidence_text(f"{separator}{spec.label(True)} [title omitted]")
        size = len(entry.encode())
        if size <= room:
            placed.append((i, spec, entry))
            room -= size
            omitted[i] -= 1
    for i, entry in _with_checks(details, placed, room):
        counts[i] += entry
    return [label + (marker if count else "") for label, count in zip(counts, omitted, strict=True)]


class PacketPages(msgspec.Struct, frozen=True):
    """What a Context Packet says about the Pages that fit."""

    lines: list[str] = []
    controls: list[str] = []
    bugs: list[str] = []
    impact: store.Impact = store.Impact()
    prerequisites: tuple[str, ...] = ()


def packet_pages(dossier: store.Dossier, ticket: Ticket | None, focused: bool) -> PacketPages:
    leads = choose_pages(dossier.ranking)
    impact, prerequisites = dossier.behind(leads)
    details = [dossier.details[lead.page.page_id] for lead in leads]
    lines = _headings(leads, impact.more)
    room = PAGE_BUDGET - len(evidence_text("\n".join(lines)).encode())
    controls: list[str] = []
    bugs: list[str] = []
    for i, preview in enumerate(_test_previews(leads, details, ticket, focused)):
        found = details[i]
        lines[i] += preview
        if found.samples:
            extra = "\n  " + " ".join(found.samples)
            if (size := len(evidence_text(extra).encode())) <= room:
                lines[i] += extra
                room -= size
        if found.controls:
            controls.extend((leads[i].page.route_pattern, *found.controls))
        bugs.extend(" ".join(f"{found.finding_route} {r.finding_id} {r.title}".split()) for r in found.open)
    more = any(found.more_open for found in details)
    if more or len(evidence_text("\n".join(bugs)).encode()) > FINDINGS_BUDGET:
        bugs.insert(0, "Findings omitted. Run finding list --route <path>")
    if regressed := sum(found.regressed for found in details):
        controls.insert(0, f"Warning: a11y_regressed={regressed} (saved role or accessible name unavailable)")
    return PacketPages(lines, controls, bugs, impact, prerequisites)


def keywords(ticket: Ticket) -> TicketTerms:
    """Keep literal names and phrases separate from the ranked file search and from ordinary words."""
    text = mask("\n".join((ticket.summary, ticket.criteria, ticket.description)))
    routes = re.compile(
        r"(?<![\w:/.])((?:/(?:\*|:[\w-]+\?(?!\w)|[\w:-]+(?:\.[\w-]+)*))+)"
        r"""/?(?:\?[^\s"“”‘’'`,;)\]}]+)?"""
    )
    named = [
        path.rstrip(":")
        for path in routes.findall(text)
        if path.split("/", 2)[1].lower() != "api" and Path(path).suffix.lower() not in FILE_SUFFIXES
    ]
    named += re.findall(r"""["“‘'`]([\w -]{1,80})["”’'`]""", text)
    named += re.findall(r"\b(?:and|or)\s+([A-Z]\w*)", text)
    text = routes.sub(" ", text)
    named += re.findall(r"\b[A-Z]\w+(?: [a-z]\w+){1,4}", text)
    words = [w for w in re.findall(r"[a-zA-Z]\w{2,}", text) if w.lower() not in STOPWORDS]
    terms = dict.fromkeys(w.lower() for w in words[:400])
    query = " OR ".join(f'"{w}"' for w in terms)
    return TicketTerms(query, tuple(dict.fromkeys(named))[:100], tuple(terms))
