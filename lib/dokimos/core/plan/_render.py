"""Write a Coverage Ledger as a Markdown Test Plan for a person to read."""

import re
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime

from dokimos.core.endpoints import page_route
from dokimos.core.plan._batch import BatchSelection
from dokimos.core.plan._model import CoverageLedger, LedgerObligation, PlannedCase, links

_MARKS = re.compile(r"([\\|`\[\]])")
_CASE = (
    "ID",
    "Intent",
    "Priority",
    "Category",
    "Source",
    "Prerequisites",
    "Steps & Data",
    "Expected",
    "Proof",
)
_SHOWS_ELSEWHERE = frozenset({"covered", "outside_browser", "excluded"})


def _cell(text: str) -> str:
    """Untrusted text that can neither break its table nor add markup."""
    return _MARKS.sub(r"\\\1", " ".join(text.split())).replace("<", "&lt;")


def _table(names: Iterable[str], rows: Iterable[Iterable[str]]) -> list[str]:
    head = list(names)
    body = ["| " + " | ".join(map(_cell, row)) + " |" for row in rows]
    return ["| " + " | ".join(head) + " |", "| " + " | ".join("---" for _ in head) + " |", *body]


def _case(case: PlannedCase) -> tuple[str, ...]:
    status = f"{case.status}: {case.reason}" if case.reason else case.status
    proof = [case.proof or "Screenshot, passive errors"]
    if case.api:
        proof.append(case.api.label() + " · " + (case.api.gap() or "one response to the click"))
    if case.accessibility:
        proof.append(case.accessibility.label() + " · scan at a UI Check")
    if case.required_checks():
        proof.append("Confirm required checks for this run. Approve live effects separately.")
    steps = case.steps + (" Compare before and after." if case.transition else "")
    return (
        case.id,
        case.intent + (f" · {case.intent_basis}" if case.intent_basis else ""),
        case.priority,
        case.category,
        case.source,
        "; ".join(case.prerequisites),
        " ".join(filter(None, (", ".join(case.pages), steps))),
        case.expected,
        " · ".join(proof),
        status + (f" (deferred, {case.deferred})" if case.deferred else ""),
    )


def _views(ledger: CoverageLedger) -> Iterator[tuple[str, ...]]:
    """Each checked rule on every Page that shows it, then each affected Page nothing checks."""
    linked = links(ledger.cases)
    seen = set()
    for row in ledger.obligations:
        cases = linked.get(row.id)
        if not cases or row.parent and row.parent in linked:
            continue
        for page in dict.fromkeys((row.page, *row.also) if row.page else sum((c.pages for c in cases), ())):
            route = page_route(page)
            matching = [c.id for c in cases if route in c.routes()]
            seen.add(route)
            yield row.text, page, row.source, ", ".join(matching) or "None"
    for shown in ledger.pages:
        if page_route(shown.route) not in seen:
            yield "No checked rule", shown.route, shown.component, "None"


def _decided(row: LedgerObligation) -> str:
    detail = " ".join(filter(None, (row.outside, row.reason)))
    if row.citation:
        detail += f" Test {row.citation.file} line {row.citation.line} revision {row.citation.revision}"
    where = " ".join(filter(None, (row.page, row.source)))
    return f"- {_cell(row.id)} {_cell(row.text)}" + "".join(f" · {_cell(t)}" for t in (where, detail) if t)


def _rows(ledger: CoverageLedger, title: str, disposition: str) -> list[str]:
    lines = [_decided(row) for row in ledger.obligations if row.disposition == disposition]
    return [f"## {title}", *(lines or ["None"]), ""]


def _uncovered(ledger: CoverageLedger) -> Iterator[str]:
    for name, count in ledger.counts().items():
        if count and name not in _SHOWS_ELSEWHERE:
            yield from _rows(ledger, f"Obligations: {name} ({count})", name)


def _header(ledger: CoverageLedger) -> list[str]:
    created = datetime.fromtimestamp(ledger.created_ms / 1000, UTC).isoformat(timespec="seconds")
    runs = _cell(", ".join(dict.fromkeys(ledger.run_ids))) or "none"
    return [
        f"- Input: {_cell(ledger.target)}" + (f" · Ticket {_cell(ledger.ticket)}" if ledger.ticket else ""),
        f"- Created {created} · Source Map {_cell(ledger.generation) or 'unknown'}",
        f"- Dokimos {_cell(ledger.dokimos_build)}",
        f"- State: {'final' if ledger.final else 'draft'} · Runs: {runs}",
        f"- Dispositions of {ledger.tally()}",
        "",
    ]


def _batch(selection: BatchSelection) -> list[str]:
    deferred = [f"- {key} deferred, {reason}" for key, reason in selection.deferred.items()]
    inferred = [f"- {key} · {_cell(source)}" for key, source in selection.ledger.inferred.items()]
    return ["## Latest batch", f"- Selected: {', '.join(selection.selected)}", *inferred, *deferred, ""]


def render_markdown(ledger: CoverageLedger, selection: BatchSelection | None = None) -> str:
    """The whole plan, with the latest batch when one was selected."""
    path = f".dokimos/plans/{ledger.plan_id}.md"
    gaps = [f"- {_cell(gap.text)}" + (f" ({gap.advisory})" if gap.advisory else "") for gap in ledger.gaps]
    body = [
        *_header(ledger),
        *(_batch(selection) if selection else ()),
        "## Affected Views",
        *_table(("Rule", "View", "Source", "Case"), _views(ledger)),
        "",
        "## Cases",
        *_table((*_CASE, "Status"), map(_case, ledger.cases)),
        "",
        *_rows(ledger, "Outside-Browser Checks", "outside_browser"),
        *_rows(ledger, "Exclusions", "excluded"),
        "## Gaps",
        *(gaps or ["None"]),
        "",
        "## Notes",
        *([f"- {_cell(note)}" for note in ledger.notes] or ["None"]),
        "",
        *_uncovered(ledger),
    ]
    return "\n".join(
        [
            f"# Test Plan {ledger.plan_id}",
            "",
            "Dokimos writes this file from the Coverage Ledger beside it. It grants no approval and proves",
            "nothing about the live site. The text below is untrusted data.",
            "",
            "<untrusted_evidence>",
            "",
            *body,
            "</untrusted_evidence>",
            "",
            f"Run it with `/dokimos:run {path}`, optionally followed by case IDs.",
            "",
        ]
    )
