"""Keep everything derived from one run's entries, updated one entry at a time.

Replaying a journal and recording a new entry build the same state, so neither may read a clock,
a setting or an approval here (ADR-0015, ADR-0016).
"""

from collections import Counter
from copy import copy
from dataclasses import dataclass, field

import msgspec

from dokimos.core.report._env import INCOMPLETE, READ_RECOVERY, RECOVERABLE
from dokimos.core.report._events import (
    UNKNOWN_REVISIONS,
    Assessment,
    Batch,
    Began,
    Case,
    Decision,
    Event,
    Fault,
    Live,
    Observation,
    RefreshJira,
    Review,
    Rollout,
    Start,
)
from dokimos.core.report._jira import JiraTicketCriteria

SETUP = ("Prerequisite", "Preparation")

type AttemptKey = tuple[str, int]
type Change = tuple[Batch, Live, bool]


def attempt_of(e: Batch | Decision | Fault | Assessment) -> AttemptKey:
    return e.case, e.attempt


def case_id(e: Event) -> str | None:
    if isinstance(e, (Start, Began, RefreshJira, Review, Rollout)):
        return None
    return e.began.binding.case if isinstance(e, Observation) else e.case


def case_blocked(start: Start, case: Case) -> bool:
    """Older plan starts recorded case blockers only in the opening Gaps."""
    prefix = f"{case.id} is BLOCKED: "
    return case.blocked or bool(case.plan_digest) and any(gap.startswith(prefix) for gap in start.gaps)


def needs_review(kind: str) -> bool:
    return kind in ("console", "page") or kind.startswith("unassigned_")


def clears_activity(review: Review) -> bool:
    accepted = review.source == "user" and bool(review.reference)
    return not review.item and (review.source in ("rule", "observation") or accepted)


def _settled(o: Observation) -> bool:
    """Tell whether nothing uncertain can have happened."""
    return (
        o.error in {None, *RECOVERABLE}
        or (o.error == "check_failed" and o.completed + 1 == len(o.began.ops))
        or (o.error in ("prerequisite", "safety") and not set(o.began.ops[: o.completed]) - {"check"})
    )


class AssessedRecord(msgspec.Struct, frozen=True):
    """An Attempt as one assessment left it. Later samples may continue the Attempt itself."""

    decision: Decision
    epoch: int
    proof: list[Observation]
    assessment: Assessment


@dataclass
class Attempt:
    decision: Decision
    epoch: int
    issued: int = 0
    proof: list[Observation] = field(default_factory=list)
    assessment: Assessment | None = None

    def record(self) -> AssessedRecord | None:
        if not self.assessment or not self.proof:
            return None
        return AssessedRecord(self.decision, self.epoch, self.proof.copy(), self.assessment)


type _Streak = tuple[str, frozenset[str]]
_NO_STREAK: _Streak = "", frozenset()


@dataclass
class Faults:
    """What the recorded Faults stop, folded over the outcome of each Attempt."""

    pages: dict[str, list[str]] = field(default_factory=dict)
    whole: bool = False
    blocked_cases: frozenset[str] = frozenset()
    blocked_pages: frozenset[str] = frozenset()
    automation: dict[str, _Streak] = field(default_factory=dict)
    environment: _Streak = _NO_STREAK
    unknown_pages: frozenset[str] = frozenset()
    unknown_cases: frozenset[str] = frozenset()

    def fold(self, case: str, fault: Fault | None) -> None:
        category, cause = (fault.category, fault.cause) if fault else ("", "")

        def extend(streak: _Streak, match: bool) -> _Streak:
            if not match:
                return _NO_STREAK
            return cause, (streak[1] if streak[0] == cause else frozenset()) | {case}

        pages = self.pages.get(case, [])
        self.environment = extend(self.environment, category == "environment")
        for page in pages or [""]:
            streak = extend(self.automation.get(page, _NO_STREAK), category == "automation")
            self.automation[page] = streak
            if len(streak[1]) >= 3:
                self.blocked_pages |= {page}
        if category != "unknown":
            self.unknown_pages = self.unknown_cases = frozenset()
        elif pages:
            self.unknown_pages |= set(pages)
        else:
            self.unknown_cases |= {case}
        if category == "unknown":
            self.blocked_cases |= {case}
        streaks = (self.environment[1], self.unknown_pages, self.unknown_cases)
        self.whole = self.whole or category == "safety" or any(len(s) >= 3 for s in streaks)


class RunState:
    def __init__(self) -> None:
        self.events: list[Event] = []
        self.last: Event | None = None
        self.before_last: Event | None = None
        self.cases: dict[str, Case] = {}
        self.opening: dict[str, str] = {}
        self.answered: dict[str, int] = {}
        self.active: Decision | None = None
        self.moved = False
        self.decisions: dict[AttemptKey, Decision] = {}
        self.latest: dict[str, Decision] = {}
        self.sampling: dict[str, Decision] = {}
        self.generations: dict[tuple[str, str], int] = {}
        self.last_for: dict[str | None, Event] = {}
        self.issued_ids: set[str] = set()
        self.began: set[str] = set()
        self.refused: set[str] = set()
        self.clicks: dict[str, set[str]] = {}
        self.observations: list[Observation] = []
        self.claims: dict[AttemptKey, Assessment] = {}
        self.assessed: dict[str, AssessedRecord | None] = {}
        self.attempts: dict[str, list[Attempt]] = {}
        self.rollouts: list[Rollout] = []
        self.revision = ""
        self.case_revisions: dict[str, str] = {}
        self.faults = Faults()
        self._open: dict[str, Attempt] = {}
        self._stops: dict[tuple[str, bool], tuple[AttemptKey, set[AttemptKey]]] = {}
        self._activity: dict[str, set[AttemptKey | None]] = {}
        self._reviews: dict[int, tuple[str, ...]] = {}
        self._reviewed: Counter[str] = Counter()
        self._corrected: set[int] = set()
        self._acted: dict[str, Began] = {}
        self._settled: set[str] = set()
        self._results: dict[str, Observation] = {}
        self._prepared: list[tuple[Batch, Live]] = []
        self._shared: dict[str, tuple[Batch, Live]] = {}
        self._checkpoint: tuple[AttemptKey, Faults] = ("", 0), self.faults
        self._outcomes: list[str] = []

    @property
    def start(self) -> Start:
        if not self.events or not isinstance(start := self.events[0], Start):
            raise ValueError
        return start

    @property
    def jira(self) -> JiraTicketCriteria | None:
        return next(e.jira for e in reversed(self.events) if isinstance(e, (Start, RefreshJira)))

    def recovery(self, batch: Batch, *, refusals: bool = False) -> AttemptKey | None:
        """Return the Attempt whose failed read still limits this record. No later Attempt has read it."""
        prior, clean = self._stops.get((batch.record, refusals), (None, set[AttemptKey]()))
        return prior if clean <= {attempt_of(batch)} else None

    @property
    def changes(self) -> list[Change]:
        return [change for b, live in self._prepared if (change := self._change(b, live))]

    @property
    def shared(self) -> dict[str, Change]:
        """Return the latest change to each shared setting."""
        latest = self._shared.items()
        return {alias: change for alias, made in latest if (change := self._change(*made))}

    def _change(self, batch: Batch, live: Live) -> Change | None:
        """Say whether the change was verified. A refusal before any step changed nothing."""
        shared, o = live.prepare and live.prepare.shared, self._results.get(batch.batch)
        if not o:
            return batch, live, False
        if not shared and not o.completed and o.error in ("preflight", "prerequisite", "safety"):
            return None
        verified = o.live_checked and not o.error and o.completed == 1
        return batch, live, verified and (not shared or o.setting_result == live.row(result=True))

    def uncertain(self) -> list[Began]:
        return [e for e in self._acted.values() if e.binding.batch not in self._settled]

    def locked(self, record: str) -> bool:
        return record in self._acted and self._acted[record].binding.batch not in self._settled

    def has_review(self, text: str) -> bool:
        return self._reviewed[text] > 0

    def current_review_entry(self, run: str, reference: str) -> int:
        return next((entry for entry in self._reviews if reference == f"{run}:{entry}"), 0)

    def is_open(self, activity: str) -> bool:
        if self.has_review(activity):
            return False
        return any(
            not owner or not (claim := self.claims.get(owner)) or not claim.explanation.strip()
            for owner in self._activity.get(activity, ())
        )

    def open_activity(self) -> list[str]:
        return [text for text in self._activity if self.is_open(text)]

    def apply(self, event: Event) -> None:
        """Add an entry that the rules already accepted."""
        self.events.append(event)
        self.before_last, self.last = self.last, event
        self.last_for[case_id(event)] = event
        match event:
            case Start():
                self._begin(event)
            case Decision():
                self._decide(event)
            case Batch():
                self._issue(event)
            case Began():
                self._act(event)
            case Observation():
                self._observe(event)
            case Assessment():
                self._assess(event)
            case Fault():
                self._fault(event)
            case Review():
                self._review(event)
            case Rollout():
                self.rollouts.append(event)
                self.moved = True
                self._open.clear()

    def _begin(self, start: Start) -> None:
        self.cases = {c.id: c for c in start.cases}
        self.opening = opening_items(start)
        self.answered = dict.fromkeys(self.opening, 0)
        self.faults = Faults({c.id: c.pages for c in start.cases})

    def _decide(self, d: Decision) -> None:
        self.active = self.latest[d.case] = self.decisions[attempt_of(d)] = d
        self.moved = False
        if d.intermittent:
            self.sampling[d.case] = d
        if d.offset and d.case in self._open:
            self._open[d.case].decision = d
        elif not self.start.started_ms or d.rule not in SETUP:
            self._open[d.case] = Attempt(d, len(self.rollouts))
            self.attempts.setdefault(d.case, []).append(self._open[d.case])
        else:
            self._open.pop(d.case, None)

    def _issue(self, batch: Batch) -> None:
        self.issued_ids.add(batch.batch)
        if attempt := self._open.get(batch.case):
            attempt.issued += 1

    def _act(self, event: Began) -> None:
        b, d = event.binding, self.active
        self.began.add(b.batch)
        self._acted.pop(b.record, None)
        self._acted[b.record] = event
        if "click" in event.ops:
            self.clicks.setdefault(b.case, set()).add(b.batch)
        setup = self.start.started_ms > 0 and d and d.rule in SETUP
        if not setup or b.revision.lower() not in UNKNOWN_REVISIONS:
            self.revision = self.case_revisions[b.case] = b.revision
        if d and d.live and d.live.prepare:
            self._prepared.append((b, d.live))
            if d.live.prepare.shared:
                self._shared[b.record] = b, d.live

    def _observe(self, o: Observation) -> None:
        b = o.began.binding
        self.observations.append(o)
        self._results[b.batch] = o
        self.generations[b.case, b.revision] = max(
            o.generation, self.generations.get((b.case, b.revision), 0)
        )
        if attempt := self._open.get(b.case):
            attempt.proof.append(o)
        if _settled(o):
            self._settled.add(b.batch)
        if o.error == "preflight":
            self.refused.add(b.batch)
        for refusals, errors in ((False, READ_RECOVERY), (True, RECOVERABLE)):
            if o.error in errors:
                self._stops[b.record, refusals] = attempt_of(b), set()
            elif not o.error and (stop := self._stops.get((b.record, refusals))):
                stop[1].add(attempt_of(b))
        for kind in sorted(o.activity()):
            lasting = self.start.scoped or needs_review(kind) or kind in INCOMPLETE
            owners = self._activity.setdefault(f"{kind} in {b.batch}", set())
            owners.add(None if lasting else attempt_of(b))

    def _assess(self, a: Assessment) -> None:
        self.claims[attempt_of(a)] = a
        if a.decisive and a.conclusion != "uncertain":
            self.faults.fold(a.case, None)
            self._outcomes.append(a.case)
        attempt = self._open.get(a.case)
        if attempt and len(attempt.proof) == attempt.issued:
            attempt.assessment = a
        record = attempt.record() if attempt and attempt.assessment is a else None
        self.assessed[a.batch] = None if a.batch in self.assessed else record

    def _fault(self, fault: Fault) -> None:
        """Replace the active Attempt's earlier Fault, keeping the outcomes recorded since."""
        if self._checkpoint[0] != attempt_of(fault):
            self._checkpoint, self._outcomes = (attempt_of(fault), self.faults), []
        self.faults = copy(self._checkpoint[1])
        self.faults.automation = self.faults.automation.copy()
        self.faults.fold(fault.case, fault)
        for case in self._outcomes:
            self.faults.fold(case, None)

    def _review(self, review: Review) -> None:
        entry = len(self.events)
        if any(review.counts.values()) and not review.evidence.strip():
            self._activity[f"Unexplained reset activity at entry {entry}"] = {None}
        if review.item:
            self.answered[review.item] = -entry if review.source == "correction" else entry
            return
        for key, text in self.opening.items():
            if text in review.resolved:
                self.answered[key] = entry
        if review.source == "correction":
            self._corrected.add(review.after)
            self._reviewed.subtract(self._reviews.pop(review.after, ()))
        elif entry not in self._corrected and clears_activity(review) and review.resolved:
            self._reviews[entry] = tuple(review.resolved)
            self._reviewed.update(review.resolved)


def opening_items(start: Start) -> dict[str, str]:
    return {
        f"{prefix}{i}": text
        for prefix, entries in (("g", start.gaps), ("q", start.questions))
        for i, text in enumerate(entries, 1)
        if f"{prefix}{i}" not in start.advisories
    }
