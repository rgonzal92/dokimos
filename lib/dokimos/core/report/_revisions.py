"""One deployed part of the application, and which revision names count as known."""

import re
from typing import Literal

import msgspec

ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
UNKNOWN_REVISIONS = {"unknown", "pending", "unverified"}


def known_revision(value: str) -> bool:
    return bool(ID.fullmatch(value) and value.lower() not in UNKNOWN_REVISIONS)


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
