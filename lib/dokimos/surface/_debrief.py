"""Find likely private details in a draft without flagging Dokimos's own names or repeating the draft.

Some field names are also internet domain endings. A two-part name such as `batch.build` could be a
real website, so it is accepted only inside a Dokimos error about that field. Add new field names that
are domain endings to `_DOMAIN_ENDINGS`.
"""

import re

from dokimos.core.build import PLUGIN_ROOT
from dokimos.core.report import field_names
from dokimos.core.sanitize import mask

_DOMAIN_ENDINGS = frozenset("agency at build case channel group id live page protection target".split())
_FILES = frozenset(
    (
        ".dokimos/config.toml",
        "counted.allow",
        "effects.allow",
        "report.jsonl",
        "tsconfig.json",
        "jsconfig.json",
    )
)
_PHRASES = ("Component-to-Backend", "parameter-compatible", "--paste @file")
_BEFORE = r"""(?<![^\s("'`])"""
_AFTER = r"""(?=[.,;:!?)"'`]*(?:\s|$))"""
_PHRASE = re.compile(_BEFORE + "(?:" + "|".join(map(re.escape, _PHRASES)) + ")" + _AFTER)
_NAME = re.compile(_BEFORE + r"[\w./-]+(?:\[(?:[0-9]{1,5}|\.{3})?\][\w.-]+)*(?<!\.)" + _AFTER)
_BUILD = re.compile(
    _BEFORE + r"((?:Dokimos |version=)[0-9]{1,4}(?:\.[0-9]{1,4}){2} )"
    r"(?:build=[0-9a-f]{64}|commit=[0-9a-f]{40})" + _AFTER
)
_FIELD = r"[a-z_]+\.[a-z_]+"
_ERROR = re.compile(
    rf"(?<=Invalid ){_FIELD}(?=\. Supply )|(?<=field from ){_FIELD}(?=\. Use )"
    rf"|(?<=[0-9] from ){_FIELD}(?=\. Use )|{_BEFORE}{_FIELD}(?= is required\. Supply )"
)
_PRIVATE = {
    "address": re.compile(
        r"(?i)://|@[\w.-]+|\b(?:\d{1,3}\.){3}\d{1,3}\b|\b[\w-]{1,63}\.[a-z]{2,63}\b",
    ),
    "path": re.compile(r"(?i)/home/|/users/|~/|\\users\\"),
    "identifier": re.compile(r"\b[\w-]{20,}\b|\b\d{8,}\b"),
}


def _known_names(names: frozenset[str]) -> frozenset[str]:
    fields = {
        name
        for name in names
        if "_" in name or name.count(".") > 1 or name.rpartition(".")[2] not in _DOMAIN_ENDINGS
    }
    guides = {path.relative_to(PLUGIN_ROOT).as_posix() for path in PLUGIN_ROOT.glob("skills/*/*.md")}
    return _FILES | fields | guides


def private_details(draft: str) -> list[tuple[int, list[str]]]:
    """Return each line number to review with the categories found there."""
    names = field_names()
    known = _known_names(names)

    def drop_known(match: re.Match[str]) -> str:
        return " " if re.sub(r"\[[^]]+\]", "[]", match[0]) in known else match[0]

    def drop_field(match: re.Match[str]) -> str:
        return " " if match[0] in names else match[0]

    found = []
    for number, line in enumerate(draft.splitlines(), 1):
        rest = _NAME.sub(drop_known, _PHRASE.sub(" ", _ERROR.sub(drop_field, _BUILD.sub(r"\1 ", line))))
        kinds = [kind for kind, pattern in _PRIVATE.items() if pattern.search(rest)]
        if mask(line) != line:
            kinds.append("secret")
        if kinds:
            found.append((number, kinds))
    return found
