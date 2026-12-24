"""Verified criteria carried by the journal, separate from action approval."""

import msgspec


class JiraCriterion(msgspec.Struct, frozen=True):
    status: str
    source: str
    expected: str


class JiraTicketCriteria(msgspec.Struct, frozen=True, omit_defaults=True):
    """One live read of a ticket. Leave `site` empty unless the read proved the site and issue key."""

    site: str = ""
    claims: tuple[JiraCriterion, ...] = ()
    inferred: dict[str, tuple[str, str]] = {}
