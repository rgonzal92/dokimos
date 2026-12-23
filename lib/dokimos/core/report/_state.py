"""Keep everything derived from one run's entries, updated one entry at a time.

Replaying a journal and recording a new entry build the same state, so neither may read a clock,
a setting or an approval here (ADR-0015, ADR-0016).
"""

from copy import copy
from dataclasses import dataclass, field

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
    Review,
    Rollout,
    Start,
)

SETUP = ("Prerequisite", "Preparation")

type AttemptKey = tuple[str, int]
type Change = tuple[Batch, Live, bool]


def attempt_of(e: Batch | Decision | Fault | Assessment) -> AttemptKey:
    return e.case, e.attempt


def case_id(e: Event) -> str | None:
    if isinstance(e, (Start, Began, Review, Rollout)):
        return None
    return e.began.binding.case if isinstance(e, Observation) else e.case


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


@dataclass
class Attempt:
    decision: Decision
    epoch: int
    issued: int = 0
    proof: list[Observation] = field(default_factory=list)
    assessment: Assessment | None = None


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
        self.began: dict[str, Began] = {}
        self.saves: dict[str, str] = {}
        self.uncertain: dict[str, Began] = {}
        self.observed: dict[str, Observation] = {}
        self.claims: dict[AttemptKey, Assessment] = {}
        self.assessed: dict[str, Attempt] = {}
        self.attempts: dict[str, list[Attempt]] = {}
        self.rollouts: list[Rollout] = []
        self.changes: list[Change] = []
        self.shared: dict[str, Change] = {}
        self.revision = ""
        self.faults = Faults()
        self.cleared: dict[str, int] = {}
        self._open: dict[str, Attempt] = {}
        self._stops: dict[tuple[str, bool], tuple[AttemptKey, set[AttemptKey]]] = {}
        self._activity: dict[str, AttemptKey | None] = {}
        self._checkpoint: tuple[AttemptKey, Faults] = ("", 0), self.faults
        self._outcomes: list[str] = []

    @property
    def start(self) -> Start:
        if not self.events or not isinstance(start := self.events[0], Start):
            raise ValueError
        return start

    def recovery(self, batch: Batch, *, refusals: bool = False) -> AttemptKey | None:
        """Return the Attempt whose failed read still limits this record. No later Attempt has read it."""
        prior, clean = self._stops.get((batch.record, refusals), (None, set[AttemptKey]()))
        return prior if clean <= {attempt_of(batch)} else None

    def is_open(self, activity: str) -> bool:
        if activity not in self._activity or activity in self.cleared:
            return False
        owner = self._activity[activity]
        claim = owner and self.claims.get(owner)
        return not claim or not claim.explanation.strip()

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
        if attempt := self._open.get(batch.case):
            attempt.issued += 1

    def _act(self, event: Began) -> None:
        b, d = event.binding, self.active
        self.began[b.batch] = self.uncertain[b.record] = event
        if "click" in event.ops:
            self.saves.setdefault(b.case, b.batch)
        setup = self.start.started_ms > 0 and d and d.rule in SETUP
        if not setup or b.revision.lower() not in UNKNOWN_REVISIONS:
            self.revision = b.revision
        if d and d.live and d.live.prepare:
            self._change((b, d.live, False))

    def _observe(self, o: Observation) -> None:
        b = o.began.binding
        self.observed[b.batch] = o
        self.generations[b.case, b.revision] = max(
            o.generation, self.generations.get((b.case, b.revision), 0)
        )
        if attempt := self._open.get(b.case):
            attempt.proof.append(o)
        if _settled(o):
            self.uncertain.pop(b.record, None)
        if o.error == "preflight" and self.saves.get(b.case) == b.batch:
            del self.saves[b.case]
        for refusals, errors in ((False, READ_RECOVERY), (True, RECOVERABLE)):
            if o.error in errors:
                self._stops[b.record, refusals] = attempt_of(b), set()
            elif not o.error and (stop := self._stops.get((b.record, refusals))):
                stop[1].add(attempt_of(b))
        for kind in sorted(o.activity()):
            lasting = self.start.scoped or needs_review(kind) or kind in INCOMPLETE
            self._activity[f"{kind} in {b.batch}"] = None if lasting else attempt_of(b)
        self._verify_change(o)

    def _change(self, change: Change) -> None:
        batch, live, _ = change
        self.changes.append(change)
        if live.prepare and live.prepare.shared:
            self.shared[batch.record] = change

    def _verify_change(self, o: Observation) -> None:
        if not (self.active and (live := self.active.live) and (change := live.prepare)):
            return
        batch, _, _ = self.changes.pop()
        if not change.shared and not o.completed and o.error in ("preflight", "prerequisite", "safety"):
            return
        proved = o.live_checked and not o.error and o.completed == 1
        result = not change.shared or o.setting_result == live.row(result=True)
        self._change((batch, live, proved and result))

    def _assess(self, a: Assessment) -> None:
        self.claims[attempt_of(a)] = a
        if a.decisive and a.conclusion != "uncertain":
            self.faults.fold(a.case, None)
            self._outcomes.append(a.case)
        attempt = self._open.get(a.case)
        if attempt and len(attempt.proof) == attempt.issued:
            attempt.assessment = a
            self.assessed[a.batch] = attempt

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
        if review.item:
            self.answered[review.item] = -entry if review.source == "correction" else entry
            return
        for key, text in self.opening.items():
            if text in review.resolved:
                self.answered[key] = entry
        if review.source == "correction":
            for old in self.events[review.after - 1 : review.after]:
                for text in old.resolved if isinstance(old, Review) else ():
                    if self.cleared.get(text) == review.after:
                        del self.cleared[text]
        elif clears_activity(review):
            self.cleared.update(dict.fromkeys(review.resolved, entry))
        if any(review.counts.values()) and not review.evidence.strip():
            self._activity[f"Unexplained reset activity at entry {entry}"] = None


def opening_items(start: Start) -> dict[str, str]:
    return {
        f"{prefix}{i}": text
        for prefix, entries in (("g", start.gaps), ("q", start.questions))
        for i, text in enumerate(entries, 1)
        if f"{prefix}{i}" not in start.advisories
    }
