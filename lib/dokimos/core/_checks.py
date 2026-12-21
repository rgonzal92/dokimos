"""Bind independent read-only expectations to one request without saving steps."""

from hashlib import sha256

import msgspec

from dokimos.core.models import BoundCheck, MacroStep
from dokimos.core.run_events import (
    UNKNOWN_REVISIONS,
    Batch,
    Decision,
    Event,
    Fault,
    Observation,
    Review,
    Rollout,
    Start,
)


class Choice(msgspec.Struct, forbid_unknown_fields=True):
    case: str
    attempt: int
    expected: str
    target: str
    value: str
    authorized: bool
    independent: bool


def fingerprint(step: MacroStep) -> str:
    return sha256(msgspec.json.encode(step)).hexdigest()


class Checks(msgspec.Struct, tag="checks", tag_field="kind", forbid_unknown_fields=True):
    batch: Batch
    items: tuple[Choice, ...]

    def bind(self) -> Batch:
        if self.batch.checks or self.batch.visit or not 2 <= len(self.items) <= 3:
            raise ValueError
        if self.batch.case != self.items[0].case:
            raise ValueError
        bindings = []
        for item in self.items:
            if not item.authorized or not item.independent or not item.target or not item.value:
                raise ValueError
            step = MacroStep("check", item.target, item.value, self.batch.row)
            bindings.append(BoundCheck(item.case, item.attempt, item.expected, fingerprint(step)))
        self.batch.checks = tuple(bindings)
        return self.batch


def eligible(d: Decision, batch: Batch) -> bool:
    live = d.live
    return bool(
        d.rule == "Current"
        and d.authorized
        and d.verified
        and d.source == "User this run"
        and not (d.general or d.confirmed_intent or d.intermittent or d.deployment or d.deployment_fix)
        and live
        and live.identity
        and live.release
        and live.release[1] == batch.revision
        and batch.revision.lower() not in UNKNOWN_REVISIONS
        and not live.prepare
        and d.checkpoint in ("", d.expected)
        and batch.bound(live)
        and batch.row
        and not batch.visit
    )


def verify(start: Start, events: list[Event], d: Decision, batch: Batch) -> None:
    first = batch.checks[0]
    if (
        not d.live
        or start.questions
        or start.gaps
        or len(batch.checks) not in (2, 3)
        or (first.case, first.attempt, first.expected) != (d.case, d.attempt, d.expected)
        or len({b.case for b in batch.checks}) != len(batch.checks)
        or len({b.digest for b in batch.checks}) != len(batch.checks)
        or any(isinstance(e, (Fault, Review, Rollout)) for e in events)
    ):
        raise ValueError
    cases = {c.id: c for c in start.cases if c.id in start.selected}
    for b in batch.checks:
        c = cases.get(b.case)
        if (
            not c
            or c.intent != "CHECK BEHAVIOR"
            or not c.protected
            or c.transition
            or c.dependencies
            or c.shared
            or c.criteria != [b.expected]
            or c.pages != [d.live.route]
            or not c.prerequisites
            or c.prerequisites != cases[d.case].prerequisites
            or b.attempt != 1 + sum(isinstance(e, Decision) and e.case == b.case for e in events if e != d)
            or any(
                isinstance(e, Decision) and e != d and e.case == b.case and e.rule != "Prerequisite"
                for e in events
            )
        ):
            raise ValueError
    if any(isinstance(e, Observation) and (e.error or e.activity() or e.errors_observed) for e in events):
        raise ValueError


def validate(start: Start, events: list[Event], d: Decision, batch: Batch) -> None:
    if not eligible(d, batch):
        raise ValueError
    if batch.case == batch.checks[0].case:
        verify(start, events, d, batch)
    if not any((b.case, b.attempt, b.expected) == (d.case, d.attempt, d.expected) for b in batch.checks):
        raise ValueError
