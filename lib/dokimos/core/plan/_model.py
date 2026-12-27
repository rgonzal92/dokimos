"""The Coverage Ledger and the links between its Test Cases and Obligations."""

import re
from collections import Counter
from collections.abc import Iterable, Iterator
from hashlib import sha256
from typing import Literal, get_args

import msgspec

from dokimos.core import SettingsError
from dokimos.core.accessibility import AccessibilityCheck
from dokimos.core.api import ApiCheck
from dokimos.core.config import SourceLine
from dokimos.core.endpoints import page_route
from dokimos.core.obligations import Kind, PageObligations
from dokimos.core.report import Intent
from dokimos.core.sanitize import each_text, evidence_text, fence, shown

type Disposition = Literal[
    "covered",
    "automated",
    "partial",
    "uncovered",
    "deferred",
    "blocked",
    "needs_confirmation",
    "outside_browser",
    "excluded",
    "unknown",
]
DISPOSITIONS: tuple[Disposition, ...] = get_args(Disposition.__value__)
type Advisory = Literal["", "mapping", "automation", "lead"]
TEXT_LIMIT = 2_000
_LABELS = frozenset("id obligation_ids priority category source deferred after_runs edited".split())
_CASE_PART = re.compile(
    r"""\\[\\'"`“”‘’] | (?<=\w)' |
        "(?:[^"\\]|\\.)*+" |
        '(?:[^'\\]|\\.|(?<=\w)'(?=\w))*+' |
        “(?:[^“”\\]|\\.)*+” |
        ‘(?:[^‘’\\]|\\.|(?<=\w)’(?=\w))*+’ |
        `(?:[^`\\]|\\.)*+` |
        \s+""",
    re.VERBOSE,
)


class Record(msgspec.Struct, frozen=True, forbid_unknown_fields=True, omit_defaults=True):
    pass


class Citation(Record, frozen=True):
    """An assertion in an Existing Test, as the Source Map locates it."""

    page: str
    file: str
    line: int
    revision: str
    declaration: int
    check: str = ""


class LedgerObligation(Record, frozen=True):
    """One thing to cover. A row with a `parent` is a value suggested by that rule."""

    id: str
    text: str
    origin: Literal["map", "jira", "ai"]
    disposition: Disposition = "unknown"
    kind: Kind | None = None
    digest: str = ""
    page: str = ""
    also: tuple[str, ...] = ()
    source: str = ""
    parent: str = ""
    reason: str = ""
    citation: Citation | None = None
    outside: Literal["", "unit", "API", "manual"] = ""
    kept_for_confirmation: bool = False

    def routes(self) -> set[str]:
        return {page_route(page) for page in (self.page, *self.also) if page}

    def reset(self) -> "LedgerObligation":
        """Forget every decision about this row."""
        start: Disposition = "needs_confirmation" if self.parent else "unknown"
        return msgspec.structs.replace(
            self, disposition=start, reason="", citation=None, outside="", kept_for_confirmation=False
        )


class PlannedCase(Record, frozen=True):
    """One Test Case. It alone records which Obligations it checks.

    `deferred` says why the latest batch left it out. Only runs linked at or after position `after_runs`
    tested its present meaning. `edited` marks a case that changed, or was added, after its plan could
    start runs.
    """

    id: str
    obligation_ids: tuple[str, ...]
    status: Literal["PLANNED", "UNCONFIRMED", "BLOCKED"]
    intent: Intent | Literal["UNCONFIRMED"]
    priority: Literal["P0", "P1", "P2", "P3"]
    category: str = ""
    source: str = ""
    pages: tuple[str, ...] = ()
    prerequisites: tuple[str, ...] = ()
    steps: str = ""
    expected: str = ""
    proof: str = ""
    reason: str = ""
    transition: bool = False
    protected: bool = False
    shared: tuple[str, ...] = ()
    dependencies: tuple[str, ...] = ()
    fix_components: tuple[str, ...] = ()
    intent_basis: str = ""
    deferred: str = ""
    after_runs: int = 0
    edited: bool = False
    infer: bool = False
    code: SourceLine | None = None
    api: ApiCheck | None = None
    accessibility: AccessibilityCheck | None = None

    def required_checks(self) -> list[str]:
        if self.blocker():
            return []
        api = self.api.label() if self.api else ""
        return list(filter(None, (api, self.accessibility.confirmation() if self.accessibility else "")))

    def routes(self) -> set[str]:
        return set(map(page_route, self.pages))

    def blocker(self) -> str:
        if self.api and (gap := self.api.gap()):
            return " ".join(filter(None, (self.reason, gap)))
        if self.status == "BLOCKED":
            return self.reason or "No reason recorded."
        if not self.steps.strip():
            return "Use plans save to add steps."
        if not self.source or not self.expected:
            return "Use plans save to supply source and expected."
        return ""

    def check_planned(self, label: str) -> None:
        if reason := self.blocker():
            raise SettingsError(f"{label} cannot be PLANNED. {reason}")

    def for_run(self) -> "PlannedCase":
        if reason := self.blocker():
            return msgspec.structs.replace(self, status="BLOCKED", reason=reason)
        return self

    def can_infer(self) -> bool:
        return (
            self.infer and self.status == "UNCONFIRMED" and not self.blocker() and not self.required_checks()
        )


class LedgerGap(Record, frozen=True):
    """A Gap. An `advisory` kind marks one that cannot affect the requested checks."""

    text: str
    advisory: Advisory = ""


class CoverageLedger(Record, frozen=True, tag_field="schema_version", tag=1):
    plan_id: str
    ticket: str
    target: str
    dokimos_build: str
    generation: str = ""
    created_ms: int = 0
    base: str = ""
    pasted: bool = False
    final: bool = False
    pages: tuple[PageObligations, ...] = ()
    obligations: tuple[LedgerObligation, ...] = ()
    cases: tuple[PlannedCase, ...] = ()
    gaps: tuple[LedgerGap, ...] = ()
    notes: tuple[str, ...] = ()
    run_ids: tuple[str, ...] = ()
    run_links: tuple[str, ...] = ()
    default_goal: tuple[Intent, str] | None = None
    explicit_goal: bool = False
    inferred: dict[str, str] = {}

    def linked(self, run: str, link: str) -> "CoverageLedger":
        links = self.run_links if len(self.run_links) == len(self.run_ids) else ("",) * len(self.run_ids)
        return msgspec.structs.replace(self, run_ids=(*self.run_ids, run), run_links=(*links, link))

    def owns(self, run: str, link: str, after: int = 0) -> bool:
        return bool(link) and (run, link) in zip(self.run_ids[after:], self.run_links[after:], strict=False)

    def counts(self) -> dict[Disposition, int]:
        found = Counter(row.disposition for row in self.obligations)
        return {name: found[name] for name in DISPOSITIONS}

    def tally(self) -> str:
        counts = " · ".join(f"{name} {count}" for name, count in self.counts().items())
        return f"{len(self.obligations)} Obligations: {counts}"


def wording(case: PlannedCase, *ignored: str) -> tuple[str, ...]:
    """What the case does, without its labels. Letter case counts, because a check can depend on it."""
    names = (n for n in PlannedCase.__struct_fields__ if n not in _LABELS and n not in ignored)
    values = (getattr(case, n) for n in names if n not in ("api", "accessibility") or getattr(case, n))
    return tuple(v if isinstance(v, str) else repr(v) for v in values)


def case_pages(pages: Iterable[str]) -> tuple[str, ...]:
    """Normalize ID names without dropping application names or changing the case's Page order."""

    def normalize(page: str) -> str:
        if page.startswith("/"):
            return page_route(page)
        app, _, path = page.partition(":")
        return app + ":" + page_route(path) if path.startswith("/") else page

    return tuple(map(normalize, pages))


def case_digest(ledger: CoverageLedger, case: PlannedCase) -> str:
    """What a result for the case proves: its wording and everything it checks.

    The text of a rule can withhold a value, so its digest counts too.
    A single matching Page is already in the case. Otherwise record where each rule applies.
    """
    routes = case.routes()

    def checked(row: LedgerObligation) -> tuple[str, ...]:
        key = row.id, row.origin, row.text, row.digest
        pages = row.routes()
        applicable = pages & routes
        if len(case.pages) == 1 and applicable:
            return key
        return (*key, *sorted(applicable or pages))

    rows = [r for r in ledger.obligations if r.id in case.obligation_ids]
    if any(row.origin == "map" for row in rows):
        case = msgspec.structs.replace(case, pages=case_pages(case.pages))
    meaning = wording(case, "status", "reason"), sorted(map(checked, rows))
    return sha256(msgspec.json.encode(meaning)).hexdigest()[:32]


def one_line(text: str) -> str:
    """Untrusted text as one masked, printable line."""
    return " ".join(evidence_text(text).split())


def _case_line(text: str) -> str:
    """Keep spaces inside quoted inputs while folding prose and line breaks."""
    line = " ".join(evidence_text(text).splitlines())
    return _CASE_PART.sub(lambda m: " " if m[0].isspace() else m[0], line).strip()


def _bounded(text: str, *, quoted: bool = False) -> str:
    text = _case_line(text) if quoted else one_line(text)
    if len(text) > TEXT_LIMIT:
        raise SettingsError(f"Shorten each text to at most {TEXT_LIMIT:,} characters.")
    return text


def cleaned[T: msgspec.Struct](value: T) -> T:
    """The same record with every text made safe to store and show."""
    fields = msgspec.to_builtins(value)
    for name, item in fields.items():
        fields[name] = (
            _bounded(item, quoted=True) if name in {"steps", "expected"} else each_text(item, _bounded)
        )
    return msgspec.convert(fields, type(value))


def links(cases: Iterable[PlannedCase]) -> dict[str, list[PlannedCase]]:
    """The Test Cases that check each Obligation."""
    found: dict[str, list[PlannedCase]] = {}
    for case in cases:
        for key in case.obligation_ids:
            found.setdefault(key, []).append(case)
    return found


def from_cases(cases: list[PlannedCase]) -> Disposition:
    """The Disposition that the linked cases give an Obligation."""
    planned = [case for case in cases if case.status == "PLANNED"]
    if planned:
        return "deferred" if all(case.deferred for case in planned) else "covered"
    return "needs_confirmation" if any(case.status == "UNCONFIRMED" for case in cases) else "blocked"


def misplaced(
    rows: Iterable[LedgerObligation], linked: dict[str, list[PlannedCase]]
) -> Iterator[tuple[str, LedgerObligation]]:
    """Cases that name none of a rule's Pages. Mapped leads may wait for confirmation."""
    for row in rows:
        if row.id not in linked or not (pages := row.routes()):
            continue
        for case in linked[row.id]:
            if row.origin == "map" and case.status != "PLANNED":
                continue
            if pages.isdisjoint(case.routes()):
                yield case.id, row


def settle(
    ledger: CoverageLedger, cases: tuple[PlannedCase, ...], *, unmerged: tuple[PlannedCase, ...] = ()
) -> CoverageLedger:
    """Recalculate Dispositions, naming the case that supplied each link before any merge."""
    before, now = links(ledger.cases), links(cases)
    for case_id, rule in misplaced(ledger.obligations, links(unmerged) if unmerged else now):
        routes = ", ".join((rule.page, *rule.also))
        raise SettingsError(
            f"Case {shown(case_id)} needs a Page where this Obligation applies. "
            "Update pages or remove the link.\n" + fence(f"{rule.id} {rule.text}\n{routes}")
        )

    def settled(row: LedgerObligation) -> LedgerObligation:
        linked = now.get(row.id, [])
        if row.disposition == "automated" or not linked and row.id not in before:
            return row
        if not linked:
            return row.reset()
        found = from_cases(linked)
        if row.disposition == "partial" and found in ("covered", "deferred"):
            return row
        return msgspec.structs.replace(row.reset(), disposition=found)

    rows = tuple(map(settled, ledger.obligations))
    return msgspec.structs.replace(ledger, cases=cases, obligations=rows)
