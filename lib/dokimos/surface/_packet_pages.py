"""Join ranked Pages with their Existing Tests, Intent Locators and open Findings for one packet."""

import re
import sqlite3
from collections import Counter
from collections.abc import Iterator

import msgspec

from dokimos.core.config import WorkspaceConfig
from dokimos.core.obligations import TicketTerms
from dokimos.core.sanitize import evidence_text, mask
from dokimos.jira.client import TICKET_KEY, Ticket
from dokimos.store import codemap_store as store
from dokimos.store.findings import finding_route, open_findings_for_page
from dokimos.store.navigation import TEST_PREVIEW, Spec, existing_tests, page_hints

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


class SavedPages(msgspec.Struct, frozen=True):
    """What one packet shows from the Source Map."""

    targets: list[str] = []
    impact: store.Impact = store.Impact()
    headings: list[str] = []
    prerequisites: tuple[str, ...] = ()
    notice: str = ""
    saved_ms: int | None = None
    notes: tuple[str, ...] = ()
    keyword: bool = False


def _heading(page: store.ImpactedPage, label: str, component: str) -> str:
    reason = label + page.reason
    shown = "" if reason == page.route_pattern else f" {reason}"
    return f"{page.route_pattern}{shown}" + (f" · component {component}" if component else "")


def _omitted(routes: list[str]) -> list[str]:
    if not routes:
        return []
    listed = ", ".join(routes)
    if len(raw := listed.encode()) > 300:
        listed = raw[:300].decode(errors="ignore").rpartition(", ")[0] + " and others"
    return [f"Gaps: affected Pages not shown ({len(routes)}): {listed}"]


def _headings(
    conn: sqlite3.Connection, ranked: store.RankedPages, labels: dict[str, str]
) -> tuple[int, list[str]]:
    """How many leading Pages fit the budget, and their headings with the routes left out."""
    count, headings = 0, list[str]()
    components = store.page_components(conn, (p.page_id for p in ranked.pages))
    lines = [
        _heading(p, labels.get(p.route_pattern, ""), components.get(p.page_id, "")) for p in ranked.pages
    ]
    for count in range(len(lines), -1, -1):
        rest = [*(p.route_pattern for p in ranked.pages[count:]), *ranked.more]
        headings = [*lines[:count], *_omitted(rest)]
        if len(evidence_text("\n".join(headings)).encode()) <= PAGE_BUDGET:
            break
    return count, headings


def read_pages(
    conn: sqlite3.Connection,
    cfg: WorkspaceConfig,
    targets: list[str],
    terms: TicketTerms,
    synced: store.SyncResult | None,
) -> SavedPages:
    """Read together under the caller's snapshot, including any ranked keyword lookup."""
    entries, notice = store.read_evidence(conn, cfg, synced)
    found = store.find_pages(
        conn, targets, terms, fit=lambda ranked, labels: _headings(conn, ranked, labels)[0]
    )
    headings = _headings(conn, found.ranked, found.labels)[1]
    partial = len(headings) > found.count
    scope = found.ranked.scope(found.count if partial else None, cfg.map.permission_helpers)
    return SavedPages(
        found.targets,
        scope.impact(),
        headings,
        scope.prerequisites(entries),
        "\n".join(filter(None, (notice, found.unresolved))),
        store.saved_ms(conn),
        found.notes,
        found.keyword,
    )


def _rank_tests(
    indexed: list[tuple[int, list[Spec]]], summary: str, details: str, impact: store.Impact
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
    routes = [store.words(page.route_pattern) for page in impact.pages]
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
    conn: sqlite3.Connection, placed: list[tuple[int, Spec, str]], room: int
) -> Iterator[tuple[int, str]]:
    """Use the room the titles left to show what the strongest matches assert."""
    found = store.read_assertions(conn, [spec for _, spec, _ in placed])
    for i, spec, entry in placed:
        if (summary := found.get(spec)) and summary.checks:
            more = f", +{summary.more} more" if summary.more else ""
            checks = f" [checks {', '.join(summary.checks)}{more}]"
            if (size := len(checks.encode())) <= room:
                entry += checks
                room -= size
        yield i, entry


def _test_previews(
    conn: sqlite3.Connection, impact: store.Impact, ticket: Ticket | None, focused: bool
) -> list[str]:
    indexed = [existing_tests(conn, page.page_id) for page in impact.pages]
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
        impact,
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
    for i, entry in _with_checks(conn, placed, room):
        counts[i] += entry
    return [label + (marker if count else "") for label, count in zip(counts, omitted, strict=True)]


def page_details(
    conn: sqlite3.Connection,
    config: WorkspaceConfig,
    saved: SavedPages,
    target: str,
    ticket: Ticket | None,
    focused: bool,
) -> tuple[list[str], list[str], list[str]]:
    selected = finding_route(conn, mask(target)) if target.startswith("/") and "#" in target else None
    impact, lines = saved.impact, saved.headings.copy()
    room = PAGE_BUDGET - len(evidence_text("\n".join(lines)).encode())
    controls: list[str] = []
    bugs: list[str] = []
    more = False
    regressed = 0
    for i, (page, preview) in enumerate(
        zip(impact.pages, _test_previews(conn, impact, ticket, focused), strict=True)
    ):
        route = page.route_pattern
        lines[i] += preview
        hints, locators, lost = page_hints(conn, page.page_id, route, page.frame_chain, config.app.base_url)
        regressed += lost
        if hints:
            extra = "\n  " + " ".join(hints)
            if (size := len(evidence_text(extra).encode())) <= room:
                lines[i] += extra
                room -= size
        if locators:
            controls.extend((route, *locators))
        if selected and selected.partition("#")[0] == route:
            route = selected
        rows = open_findings_for_page(conn, route, 6)
        more |= len(rows) > 5
        bugs.extend(" ".join(f"{route} {r.finding_id} {r.title}".split()) for r in rows[:5])
    if more or len(evidence_text("\n".join(bugs)).encode()) > FINDINGS_BUDGET:
        bugs.insert(0, "Findings omitted. Run finding list --route <path>")
    if regressed:
        controls.insert(0, f"Warning: a11y_regressed={regressed} (saved role or accessible name unavailable)")
    return lines, controls, bugs
