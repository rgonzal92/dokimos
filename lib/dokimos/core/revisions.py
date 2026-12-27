"""Shared checks for application revisions, identifiers and fix evidence."""

import re

from dokimos.core.sanitize import mask, private

ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
UNDONE_WORK = re.compile(
    r"revert|roll(?:ed|s|ing)?[ -]?back|known issue|unresolved"
    r"|(?:\bnot|n['’]t)\s+(?:(?:yet|fully)\s+)?(?:been\s+)?"
    r"(?:fixed|included|resolved|deployed|done|shipped)\b"
    r"|\bdeferred(?:\s+(?:to|until|for)\b|[ \t]*(?:[.,:;!)*`\]\n]|$))"
    r"|still (?:open|wrong|broken|fail)",
    re.I,
)
UNKNOWN_REVISIONS = {"unknown", "pending", "unverified"}


def known_revision(value: str) -> bool:
    return bool(ID.fullmatch(value) and value.lower() not in UNKNOWN_REVISIONS)


def safe_revision(value: str) -> bool:
    return known_revision(value) and mask(value) == value and not private(value)
