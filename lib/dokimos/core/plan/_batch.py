"""Choose the next Test Cases to run and say what the choice leaves out."""

import re
from collections import Counter
from collections.abc import Iterable, Iterator
from typing import Literal

import msgspec

from dokimos.core import SettingsError
from dokimos.core.plan._inference import Inference
from dokimos.core.plan._model import (
    CoverageLedger,
    LedgerGap,
    PlannedCase,
    Record,
    case_digest,
    links,
    settle,
)
from dokimos.core.report import Case, Start, check_start
from dokimos.core.sanitize import fence

type Mode = Literal["smoke", "regression", "comprehensive"]
_SIZES: dict[Mode, int] = {"smoke": 7, "regression": 20, "comprehensive": 20}
_LOWEST: dict[Mode, str] = {"smoke": "P1", "regression": "P2", "comprehensive": "P3"}
_OPEN = frozenset({"partial", "uncovered", "deferred", "blocked", "needs_confirmation", "unknown"})


class BatchRequest(Record, frozen=True):
    """What to run next. `cases` names an exact selection. A `size` of 0 uses the mode's default."""

    mode: Mode = "regression"
    size: int = 0
    next_batch: bool = False
    cases: tuple[str, ...] = ()
    command: Literal["run", "test"] = "run"
    plan_link: str = ""


class BatchSelection(msgspec.Struct, frozen=True):
    """The start to record, and the ledger that remembers what this batch deferred."""

    start: Start
    ledger: CoverageLedger
    selected: tuple[str, ...]
    deferred: dict[str, str]


def start_case(ledger: CoverageLedger, case: PlannedCase) -> Case:
    """The case as a Run Report declares it, under the ticket claims it checks or its own expected result."""
    claims = [r.text for r in ledger.obligations if r.origin == "jira" and r.id in case.obligation_ids]
    rule = [case.expected] if case.status == "PLANNED" else []
    return Case(
        case.id,
        case.intent,
        list(dict.fromkeys(claims or rule)),
        list(case.pages),
        list(case.prerequisites),
        case.transition,
        case.protected,
        case.shared,
        case.dependencies,
        case.fix_components,
        case.intent_basis,
        case_digest(ledger, case),
        blocked=bool(case.blocker()),
        api=case.api,
        accessibility=case.accessibility,
    )


def _ranked(ledger: CoverageLedger) -> list[PlannedCase]:
    """Most critical first. Within a priority, cases that Existing Tests already cover come last."""
    automated = {row.id for row in ledger.obligations if row.disposition == "automated"}
    return sorted(ledger.cases, key=lambda case: (case.priority, automated.issuperset(case.obligation_ids)))


def _named(ledger: CoverageLedger, request: BatchRequest) -> list[str]:
    cases = {case.id: case for case in ledger.cases}
    if request.next_batch or not set(request.cases) <= cases.keys():
        raise SettingsError("Name only cases from this plan in --cases, without --next-batch.")
    if len(set(request.cases)) != len(request.cases):
        raise SettingsError("Name each case once in --cases.")
    for key in request.cases:
        if reason := cases[key].blocker():
            raise SettingsError("Omit blocked cases from --cases.\n" + fence(f"{key} is BLOCKED: {reason}"))
    return list(request.cases)


def _next(ledger: CoverageLedger, request: BatchRequest, completed: frozenset[str]) -> list[str]:
    ready = [case for case in _ranked(ledger) if not case.blocker()]
    if request.next_batch:
        ready = [case for case in ready if case.id not in completed]
    in_mode = [case for case in ready if case.priority <= _LOWEST[request.mode]]
    if not in_mode:
        if ready:
            raise SettingsError(f"No {request.mode} case is left. Use --mode comprehensive for the others.")
        raise SettingsError("No case is left to run. Each is BLOCKED or already has a PASS or FAIL.")
    critical = sum(case.priority == "P0" for case in in_mode) if request.mode == "smoke" else 0
    size = request.size or max(_SIZES[request.mode], critical)
    return [case.id for case in in_mode[:size]]


def _chosen(
    ledger: CoverageLedger, request: BatchRequest, completed: frozenset[str], leads: dict[str, LedgerGap]
) -> list[str]:
    if not ledger.final:
        raise SettingsError('This plan is not finished. Save it with "final":true first.')
    if not 0 <= request.size <= 1_000:
        raise SettingsError("Use a --batch-size from 1 to 1000.")
    if request.command == "test":
        if request.cases or request.next_batch:
            raise SettingsError("Ticket verification covers the whole ticket. Omit --cases and --next-batch.")
        return [case.id for case in _ranked(ledger) if case.id not in leads]
    return _named(ledger, request) if request.cases else _next(ledger, request, completed)


def _left_out(case: PlannedCase, request: BatchRequest) -> str:
    if request.cases:
        return "not in the requested cases"
    if case.priority > _LOWEST[request.mode]:
        return f"below the {request.mode} priorities"
    return "over the batch size"


def _open_rows(ledger: CoverageLedger) -> Iterator[LedgerGap]:
    """Every row that no Test Case decides. Mapped rules are leads, so they share one advisory."""
    linked = links(ledger.cases)
    mapped = Counter[str]()
    for row in ledger.obligations:
        if row.disposition not in _OPEN or row.id in linked and row.disposition != "partial":
            continue
        if row.origin == "map" and row.id not in linked:
            mapped[row.disposition] += 1
        else:
            yield LedgerGap(f"{row.id} {row.disposition}: {row.reason or row.text}")
    if mapped:
        counts = ", ".join(f"{count} {name}" for name, count in sorted(mapped.items()))
        yield LedgerGap(f"Source Map rules and suggested values without a Test Case: {counts}.", "lead")


def _leads(ledger: CoverageLedger, request: BatchRequest) -> dict[str, LedgerGap]:
    """Keep optional Source Map guesses visible beside the ticket cases with established rules."""
    if request.command != "test":
        return {}
    mapped = {row.id for row in ledger.obligations if row.origin == "map"}
    return {
        case.id: LedgerGap(f"{case.id} Candidate Rule: {case.expected} (basis: {case.source})", "lead")
        for case in ledger.cases
        if case.status == "UNCONFIRMED" and case.obligation_ids and mapped.issuperset(case.obligation_ids)
    }


def _notices(
    ledger: CoverageLedger, deferred: dict[str, str], leads: dict[str, LedgerGap]
) -> list[LedgerGap]:
    grouped: dict[str, list[str]] = {}
    priority = {case.id: case.priority for case in ledger.cases}
    for key, reason in deferred.items():
        grouped.setdefault(reason, []).append(f"{key} {priority[key]}")
    blocked = (
        LedgerGap(f"{c.id} is BLOCKED: {reason}")
        for c in ledger.cases
        if c.id not in leads and (reason := c.blocker())
    )
    return [
        *(LedgerGap(f"Deferred, {reason}: {', '.join(names)}") for reason, names in grouped.items()),
        *blocked,
    ]


def _plain_basis(text: str) -> str:
    text = text.strip()
    while wrapped := re.fullmatch(r"\(basis:\s*(.*)\)|basis:\s*(.*)", text, re.IGNORECASE):
        text = (wrapped[1] or wrapped[2] or "").strip()
    return text


def _trailing_basis(text: str) -> tuple[str, str] | None:
    """Peel the last balanced basis suffix, leaving parentheses inside its wording intact."""
    if not text.endswith(")"):
        return None
    depth = 0
    for i in range(len(text) - 1, -1, -1):
        if text[i] == ")":
            depth += 1
        elif text[i] == "(":
            depth -= 1
            if depth == 0:
                body = text[i + 1 : -1]
                if body.lower().startswith("basis:"):
                    return text[:i].rstrip(), body
                break
    return None


def _suggestion(case: PlannedCase) -> str:
    text, bases = case.expected.rstrip(), [_plain_basis(case.source)]
    while suffix := _trailing_basis(text):
        text, body = suffix
        bases.append(_plain_basis(body))
    unique = {tuple(basis.casefold().split()): basis for basis in reversed(bases) if basis}
    return f"{text} (basis: {' / '.join(unique.values())})" if unique else text


def _questions(cases: Iterable[PlannedCase], inferred: dict[str, str]) -> Iterator[str]:
    for case in cases:
        if case.intent == "UNCONFIRMED":
            yield f"{case.id}: What is the goal of this case? CHECK BEHAVIOR, REPRODUCE, or VERIFY FIX."
        if case.status == "UNCONFIRMED" and case.id not in inferred:
            yield f"{case.id}: Is this the expected result? {_suggestion(case)}"
        if checks := case.required_checks():
            yield f"{case.id}: Confirm {', '.join(checks)} for this run. Approve Live Effects separately."


def _settled(ledger: CoverageLedger, disposition: Literal["excluded", "outside_browser"]) -> list[str]:
    return [
        " — ".join(filter(None, (f"{row.id} {row.text}", row.outside, row.reason)))
        for row in ledger.obligations
        if row.disposition == disposition
    ]


def _start(
    ledger: CoverageLedger,
    request: BatchRequest,
    chosen: list[str],
    gaps: list[LedgerGap],
    leads: Iterable[LedgerGap],
) -> Start:
    every = {case.id: case for case in ledger.cases}
    shown = [every[key] for key in chosen]
    if request.command == "run":
        shown += [case for key, case in every.items() if key not in chosen]
    cases = [start_case(ledger, case) for case in shown]
    claims = [
        row
        for row in ledger.obligations
        if request.command == "test"
        and row.origin == "jira"
        and row.disposition not in ("excluded", "outside_browser")
    ]
    criteria = [row.text for row in claims] + [text for case in cases for text in case.criteria]
    pages = [row.page for row in claims if row.page] + [page for case in cases for page in case.pages]
    questions = list(_questions(shown[: len(chosen)], ledger.inferred))
    reserved = criteria + pages + questions + [gap.text for gap in gaps]
    reserved.extend(item for case in cases for item in case.prerequisites)
    seen = {tuple(text.casefold().split()) for text in reserved}
    for lead in leads:
        words = tuple(lead.text.casefold().split())
        if words not in seen:
            seen.add(words)
            gaps.append(lead)
    return Start(
        request.command,
        ledger.ticket,
        list(dict.fromkeys(criteria)),
        list(dict.fromkeys(pages)),
        cases,
        chosen,
        gaps=[gap.text for gap in gaps],
        plan_link=request.plan_link,
        questions=questions,
        exclusions=_settled(ledger, "excluded"),
        outside_browser=_settled(ledger, "outside_browser"),
        advisories={f"g{i}": gap.advisory for i, gap in enumerate(gaps, 1) if gap.advisory},
    )


def _selected_only(start: Start) -> Start:
    cases = [case for case in start.cases if case.id in start.selected]
    return msgspec.structs.replace(
        start,
        cases=cases,
        criteria=list(dict.fromkeys(text for case in cases for text in case.criteria)),
        pages=list(dict.fromkeys(page for case in cases for page in case.pages)),
    )


def _checked(start: Start) -> Start:
    """Leave out the rows of unselected cases when they do not fit. Their gaps still name them."""
    try:
        check_start(start)
    except SettingsError:
        start = _selected_only(start) if start.command == "run" else start
        try:
            check_start(start)
        except SettingsError as exc:
            hint = (
                "Shorten repeated text in the plan."
                if start.command == "test"
                else "A smaller --batch-size can help."
            )
            raise SettingsError(f"{exc} {hint}") from None
    return start


def select_batch(
    ledger: CoverageLedger,
    request: BatchRequest,
    *,
    completed: frozenset[str] = frozenset(),
    inferred: Inference = Inference(),  # noqa: B008 - frozen and empty
) -> BatchSelection:
    """Pick the cases to run now. `completed` holds those with a live PASS or FAIL.

    The start grants no approval. Each case that waits is deferred in the returned ledger and named in a Gap.
    """
    citations = {key: citation for key, (_, citation) in inferred.matches.items()}
    ledger = msgspec.structs.replace(ledger, inferred=citations)
    leads = _leads(ledger, request)
    chosen = _chosen(ledger, request, completed, leads)
    if leads and not chosen:
        raise SettingsError("Only Source Map leads remain. Link a ticket claim before verifying this ticket.")
    recorded = {*chosen, *completed, *leads}
    waiting = (c for c in _ranked(ledger) if not c.blocker() and c.id not in recorded)
    deferred = {case.id: _left_out(case, request) for case in waiting}
    cases = tuple(msgspec.structs.replace(c, deferred=deferred.get(c.id, "")) for c in ledger.cases)
    ledger = settle(ledger, cases)
    notices = _notices(ledger, deferred, leads)
    optional = [*leads.values(), *inferred.leads]
    if request.cases:
        optional.extend(LedgerGap(gap.text, "lead") for gap in notices)
        notices = []
    gaps = {gap.text: gap for gap in (*ledger.gaps, *notices, *_open_rows(ledger))}
    start = _checked(_start(ledger, request, chosen, list(gaps.values()), optional))
    return BatchSelection(start, ledger, tuple(chosen), deferred)
