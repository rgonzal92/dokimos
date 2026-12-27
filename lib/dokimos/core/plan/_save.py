"""Merge an agent's planning decisions into a Coverage Ledger, or refuse the whole update."""

from collections import Counter
from collections.abc import Callable, Sequence
from typing import Literal

import msgspec

from dokimos.core import SettingsError
from dokimos.core.endpoints import page_route
from dokimos.core.obligations import Kind
from dokimos.core.plan._batch import start_case
from dokimos.core.plan._done import restamped
from dokimos.core.plan._model import (
    Citation,
    CoverageLedger,
    Disposition,
    LedgerGap,
    LedgerObligation,
    PlannedCase,
    Record,
    cleaned,
    from_cases,
    links,
    one_line,
    settle,
    wording,
)
from dokimos.core.plan._stale import Results, citation_failures
from dokimos.core.report import CITED_FILE_CAP, ID
from dokimos.core.sanitize import shown

_replace = msgspec.structs.replace
_NAMED = 10
_NEEDS_REASON = frozenset({"partial", "uncovered", "deferred", "blocked", "outside_browser", "excluded"})
_FROM_CASES = frozenset({"covered", "partial"})
_CITES = frozenset({"covered", "partial", "automated"})


class Claim(Record, frozen=True):
    """An Obligation read from the ticket or found by the agent."""

    id: str
    text: str
    origin: Literal["jira", "ai"]
    page: str = ""
    source: str = ""


class Ruling(Record, frozen=True):
    """One decision for the Obligations it names."""

    ids: tuple[str, ...]
    disposition: Disposition
    reason: str = ""
    citation: Citation | None = None
    outside: Literal["", "unit", "API", "manual"] = ""


class Sweep(Record, frozen=True):
    """One decision for mapped rules nobody looked at yet. It can only leave them open."""

    disposition: Literal["uncovered", "deferred", "blocked", "needs_confirmation"]
    reason: str
    kinds: tuple[Kind, ...] = ()
    pages: tuple[str, ...] = ()

    def takes(self, row: LedgerObligation) -> bool:
        return (
            row.origin == "map"
            and row.disposition == "unknown"
            and (not self.kinds or row.kind in self.kinds)
            and (not self.pages or row.page in self.pages)
        )


class PlanUpdate(Record, frozen=True):
    """Everything one save can change. A case with a known ID replaces that case."""

    obligations: tuple[Claim, ...] = ()
    cases: tuple[PlannedCase, ...] = ()
    dispositions: tuple[Ruling, ...] = ()
    rest: tuple[Sweep, ...] = ()
    gaps: tuple[LedgerGap, ...] = ()
    notes: tuple[str, ...] = ()
    final: bool = False

    def citations(self, ledger: CoverageLedger | None = None) -> dict[str, Citation]:
        """New citations and, for any final plan, its retained automated citations."""
        cited = {one_line(key): rule.citation for rule in self.dispositions for key in rule.ids}
        if ledger and (self.final or ledger.final):
            for row in ledger.obligations:
                if row.disposition == "automated":
                    cited.setdefault(row.id, row.citation)
        return {key: citation for key, citation in cited.items() if citation}


class SaveSummary(msgspec.Struct, frozen=True):
    """Exact counts. `merged` maps a dropped case to the one kept. `unopened` lists unchecked citations."""

    counts: dict[Disposition, int]
    cases: dict[str, int]
    merged: dict[str, str]
    unopened: tuple[str, ...]


def _claims(ledger: CoverageLedger, claims: tuple[Claim, ...]) -> CoverageLedger:
    rows = {row.id: row for row in ledger.obligations}
    if len(rows) != len(ledger.obligations):
        raise SettingsError(
            "Two Obligations in this plan have the same ID. Nothing was saved. Seed a plan with a new name."
        )
    if len({claim.id for claim in claims}) != len(claims):
        raise SettingsError("Use each obligations[].id once.")
    for i, claim in enumerate(claims):
        old = rows.get(claim.id)
        if not ID.fullmatch(claim.id) or shown(claim.id) != claim.id or not claim.text:
            raise SettingsError(f"Supply a short non-sensitive id and a text in obligations[{i}].")
        if old and old.origin == "map":
            raise SettingsError(f"obligations[{i}].id belongs to a mapped rule. Use dispositions for it.")
        row = LedgerObligation(claim.id, claim.text, claim.origin, page=claim.page, source=claim.source)
        if (
            old
            and old.text == claim.text
            and old.origin == claim.origin
            and page_route(old.page) == page_route(claim.page)
        ):
            row = _replace(old, page=claim.page, source=claim.source)
        rows[claim.id] = row
    return _replace(ledger, obligations=tuple(rows.values()))


def _check_case(case: PlannedCase, label: str) -> None:
    if not ID.fullmatch(case.id) or shown(case.id) != case.id:
        raise SettingsError(f"Use a short non-sensitive ID in {label}.id.")
    if case.status == "BLOCKED" and not case.reason:
        raise SettingsError(f"Say in {label}.reason what blocks this case.")
    if case.status == "PLANNED":
        case.check_planned(label)
    if case.status == "UNCONFIRMED" and not all((case.source, case.expected)):
        raise SettingsError(
            f"An UNCONFIRMED case needs its suggested expected and basis (source) in {label}."
        )


def _placed(ledger: CoverageLedger, case: PlannedCase, label: str) -> PlannedCase:
    """Check the case's links and give it the Pages of its Obligations when it names none."""
    rows = {row.id: row for row in ledger.obligations}
    ids = case.obligation_ids
    if not ids or len(set(ids)) != len(ids) or not set(ids) <= rows.keys():
        raise SettingsError(f"Link {label}.obligation_ids to one or more distinct Obligations in this plan.")
    pages = case.pages or tuple(dict.fromkeys(rows[key].page for key in ids if rows[key].page))
    if not pages and case.status != "BLOCKED":
        raise SettingsError(f"Name the Page this case opens in {label}.pages.")
    if ledger.default_goal and (ledger.explicit_goal or (not ledger.final and not case.intent_basis)):
        intent, basis = ledger.default_goal
        case = _replace(case, intent=intent, intent_basis=basis)
    case = _replace(case, pages=pages)
    start_case(ledger, case)
    return case


def _merge(first: PlannedCase, repeat: PlannedCase) -> PlannedCase:
    sources = dict.fromkeys(filter(None, (*first.source.split(" + "), *repeat.source.split(" + "))))
    return _replace(
        first,
        obligation_ids=tuple(dict.fromkeys((*first.obligation_ids, *repeat.obligation_ids))),
        priority=min(first.priority, repeat.priority),
        source=" + ".join(sources),
    )


def _cases(ledger: CoverageLedger, new: tuple[PlannedCase, ...]) -> tuple[CoverageLedger, dict[str, str]]:
    if len({case.id for case in new}) != len(new):
        raise SettingsError("Use each cases[].id once.")
    kept = {case.id: case for case in ledger.cases}
    for i, raw in enumerate(new):
        _check_case(raw, f"cases[{i}]")
        case, old = _placed(ledger, raw, f"cases[{i}]"), kept.get(raw.id)
        if ledger.final and old:
            if old.status != "PLANNED" and case.status == "PLANNED":
                raise SettingsError(f"cases[{i}] waits for the user. Use plans confirm after their answer.")
            if case.intent == old.intent and not case.intent_basis:
                case = _replace(case, intent_basis=old.intent_basis)
        kept[case.id] = _replace(case, deferred=old.deferred if old else "")
    distinct: dict[tuple[str, ...], str] = {}
    merged = {}
    unmerged = tuple(kept.values())
    for case in unmerged:
        key = tuple(v if v.endswith("..") else v.removesuffix(".").rstrip() for v in wording(case))
        first = distinct.setdefault(key, case.id)
        if first != case.id:
            kept[first] = _merge(kept[first], kept.pop(case.id))
            merged[case.id] = first
    return settle(ledger, tuple(kept.values()), unmerged=unmerged if merged else ()), merged


def _check_ruling(rule: Ruling, label: str) -> None:
    if not rule.ids:
        raise SettingsError(f"Name one or more Obligations in {label}.ids.")
    if rule.disposition in _NEEDS_REASON and not rule.reason:
        raise SettingsError(f"Give the evidence or the cause in {label}.reason.")
    if (rule.disposition == "outside_browser") != bool(rule.outside):
        raise SettingsError(f"Use {label}.outside (unit, API or manual) exactly with outside_browser.")
    if rule.citation and rule.disposition not in _CITES:
        raise SettingsError(f"Omit {label}.citation unless the Disposition is covered, partial or automated.")
    if rule.disposition == "automated" and not rule.citation:
        raise SettingsError(f"automated needs a verified Existing Test in {label}.citation (ADR-0012).")


def _ruled(row: LedgerObligation, rule: Ruling, linked: list[PlannedCase], label: str) -> LedgerObligation:
    """Apply one decision, unless the Test Cases say otherwise. A deferred row stays deferred."""
    planned = any(case.status == "PLANNED" for case in linked)
    if rule.disposition in _FROM_CASES and not planned:
        raise SettingsError(f"{label} needs a PLANNED case that links this Obligation.")
    if linked and rule.disposition not in _CITES:
        raise SettingsError(f"{label} names an Obligation whose linked case sets its Disposition.")
    kept = from_cases(linked) if rule.disposition == "covered" else rule.disposition
    return _replace(
        row,
        disposition=kept,
        reason=rule.reason,
        citation=rule.citation,
        outside=rule.outside,
        kept_for_confirmation=bool(row.parent and kept == "needs_confirmation"),
    )


def _elsewhere(row: LedgerObligation, citation: Citation) -> bool:
    """Whether the cited test opens a Page that this row is not on. A row without a Page fits any test."""
    pages = row.routes()
    return bool(pages) and page_route(citation.page) not in pages


def _rulings(
    ledger: CoverageLedger, update: PlanUpdate, verified: Results
) -> tuple[CoverageLedger, tuple[str, ...]]:
    rows = {row.id: row for row in ledger.obligations}
    linked = links(ledger.cases)
    named = [key for rule in update.dispositions for key in rule.ids]
    if len(set(named)) != len(named):
        raise SettingsError("Name each Obligation in only one dispositions[] entry.")
    unopened = []
    for i, rule in enumerate(update.dispositions):
        label = f"dispositions[{i}]"
        _check_ruling(rule, label)
        check_now = rule.citation and not (update.final and rule.disposition == "automated")
        for key in rule.ids:
            if key not in rows:
                raise SettingsError(f"{label}.ids holds an ID that is not in this plan.")
            chosen = rule
            if rule.citation and _elsewhere(rows[key], rule.citation):
                raise SettingsError(f"{label}.citation tests another Page than the Obligation is on.")
            if check_now and verified.get(key, False) is None:
                unopened.append(key)
                if rule.disposition == "automated":
                    continue
                chosen = _replace(rule, citation=None)
            elif check_now and not verified.get(key):
                raise SettingsError(
                    f"{label}.citation is not a current assertion in that test. "
                    "Check its page, file, line, revision, declaration and check."
                )
            rows[key] = _ruled(rows[key], chosen, linked.get(key, []), label)
    return _replace(ledger, obligations=tuple(rows.values())), tuple(unopened)


def _named(ids: Sequence[str]) -> str:
    more = f" and {len(ids) - _NAMED} more" if len(ids) > _NAMED else ""
    return ", ".join(ids[:_NAMED]) + more


def _check_automated(ledger: CoverageLedger, verified: Results) -> None:
    automated = [row.id for row in ledger.obligations if row.disposition == "automated"]
    stale, unopened = citation_failures(automated, verified)
    problems = []
    if stale:
        problems.append(f"The automated citation is not a current assertion for {_named(stale)}.")
    if unopened:
        problems.append(
            f"Automated citations were not checked for {_named(unopened)}. "
            f"One save opens at most {CITED_FILE_CAP} test files."
        )
    if problems:
        raise SettingsError(
            " ".join(problems) + " Update the citation or change the Disposition. Nothing was saved."
        )


def _swept(ledger: CoverageLedger, sweeps: tuple[Sweep, ...]) -> CoverageLedger:
    rows, linked = ledger.obligations, links(ledger.cases)
    for i, sweep in enumerate(sweeps):
        if not sweep.reason:
            raise SettingsError(f"Say in rest[{i}].reason why these stay open.")
        swept = {row.id for row in rows if sweep.takes(row)}
        if sweep.disposition != "needs_confirmation":
            swept.update(
                row.id
                for row in rows
                if row.parent in swept
                and row.disposition == "needs_confirmation"
                and row.id not in linked
                and not (row.kept_for_confirmation or row.reason)
            )
        rows = tuple(
            _replace(row, disposition=sweep.disposition, reason=sweep.reason) if row.id in swept else row
            for row in rows
        )
    return _replace(ledger, obligations=rows)


def _check_complete(ledger: CoverageLedger) -> None:
    left = [row.id for row in ledger.obligations if row.disposition == "unknown"]
    if ledger.final and left:
        raise SettingsError(
            f"{len(left)} Obligations have no decision: {_named(left)}. Link a case, "
            "name them in dispositions, or leave mapped rules open with rest and a reason. Nothing was saved."
        )


def apply_save(
    ledger: CoverageLedger,
    update: PlanUpdate,
    *,
    verified: Results | None = None,
    format_check: Callable[[str], str] = str.strip,
) -> tuple[CoverageLedger, SaveSummary]:
    """Return the merged ledger. `verified` gives each cited Obligation's result, None when never opened.

    Once a plan is final, every later save must leave each Obligation with a decision too.
    """
    update = _replace(cleaned(update, format_check), final=ledger.final or update.final)
    result, merged = _cases(_claims(ledger, update.obligations), update.cases)
    verified = verified or {}
    result, unopened = _rulings(result, update, verified)
    if update.final:
        _check_automated(result, verified)
    result = _swept(result, update.rest)
    gaps = {gap.text: gap for gap in (*result.gaps, *update.gaps) if gap.text}
    result = _replace(
        result,
        gaps=tuple(gaps.values()),
        notes=tuple(dict.fromkeys(filter(None, (*result.notes, *update.notes)))),
        final=update.final,
    )
    _check_complete(result)
    result = restamped(ledger, result)
    statuses = Counter[str](case.status for case in result.cases)
    return result, SaveSummary(result.counts(), statuses, merged, unopened)
