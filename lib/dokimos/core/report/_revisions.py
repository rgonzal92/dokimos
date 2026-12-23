"""One deployed part of the application, and which revision names count as known."""

from typing import Literal

import msgspec

from dokimos.core.revisions import ID as ID
from dokimos.core.revisions import UNKNOWN_REVISIONS as UNKNOWN_REVISIONS
from dokimos.core.revisions import known_revision as known_revision


class Deployment(msgspec.Struct, frozen=True, forbid_unknown_fields=True, omit_defaults=True):
    source: Literal["visible", "history", "user"]
    observed_ms: int
    environment: str
    component: str
    revision: str
    correction: str
    links: tuple[str, ...] = ()

    def current(self, target: str, build: str, at: int) -> bool:
        return bool(
            0 < self.observed_ms <= at
            and self.environment
            and self.environment == target
            and known_revision(self.component)
            and known_revision(self.revision)
            and self.revision != build
        )

    def matches(self, target: str, correction: str, build: str, at: int) -> bool:
        return bool(
            self.current(target, build, at) and known_revision(correction) and self.correction == correction
        )
