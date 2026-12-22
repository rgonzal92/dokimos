"""Decide who may confirm that an expectation still has its approved source."""

import re
from collections.abc import Callable

import msgspec

from dokimos.core import SettingsError
from dokimos.core.report._events import Assessment, Batch, Decision, Event, Input, Review
from dokimos.core.report._render import same_attempt


class ExpectationAuthority(msgspec.Struct, frozen=True):
    """`review` rejects or downgrades a new record in place, before it is saved."""

    review: Callable[[list[Event], Input], None] | None = None

    def check(self, events: list[Event], event: Input) -> None:
        if self.review:
            self.review(events, event)
        elif _needs_source(events, event):
            raise SettingsError("Cannot verify the approved source for this record. Stop here.")


def _needs_source(events: list[Event], event: Input) -> bool:
    if isinstance(event, Review):
        return event.source == "rule"
    if isinstance(event, Batch) and event.visit:
        return True
    rule = event if isinstance(event, Decision) else None
    if isinstance(event, (Batch, Assessment)):
        prior = (e for e in reversed(events) if isinstance(e, Decision) and same_attempt(e, event))
        rule = next(prior, None)
    return bool(rule and (rule.general or re.search(r"(?i)\bjira\b", rule.source)))


UNAVAILABLE_AUTHORITY = ExpectationAuthority()
