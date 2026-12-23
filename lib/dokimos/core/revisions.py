"""Shared shape of known application revisions and identifiers."""

import re

from dokimos.core.sanitize import mask, private

ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
UNKNOWN_REVISIONS = {"unknown", "pending", "unverified"}


def known_revision(value: str) -> bool:
    return bool(ID.fullmatch(value) and value.lower() not in UNKNOWN_REVISIONS)


def safe_revision(value: str) -> bool:
    return known_revision(value) and mask(value) == value and not private(value)
