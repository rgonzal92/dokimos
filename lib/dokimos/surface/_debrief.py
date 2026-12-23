"""Find likely private details in a draft without flagging Dokimos's own names or repeating the draft.

Some field names are also internet domain endings. A two-part name such as `batch.build` could be a
real website, so it is accepted only inside a Dokimos error about that field. Add new field names that
are domain endings to `_DOMAIN_ENDINGS`.

The plugin's own source is public, so a line equal to a whole shipped line is accepted. Parts of a line
and changed lines get the usual checks.
"""

import os
import re
from contextlib import suppress
from functools import lru_cache
from pathlib import Path

from dokimos.core.build import PLUGIN_ROOT, source_walk
from dokimos.core.files import regular_file
from dokimos.core.report import REPORT_FIELDS
from dokimos.core.sanitize import mask

_DOMAIN_ENDINGS = frozenset("agency at build case channel group id live page protection target".split())
_FILES = frozenset(
    (
        ".dokimos/config.toml",
        "counted.allow",
        "effects.allow",
        "jira.allow",
        "knowledge.allow",
        "console-raw.jsonl",
        "report.jsonl",
        "GLOSSARY.md",
        "tsconfig.json",
        "jsconfig.json",
    )
)
_SOURCE_FOLDERS = ("lib", "hooks", "skills", "scripts", "docs")
_SOURCE_TYPES = frozenset(("", ".json", ".md", ".py", ".sh", ".sql", ".toml"))
_SOURCE_LIMIT = 1_000_000
_PHRASES = ("Component-to-Backend", "parameter-compatible", "--paste @file")
_BEFORE = r"""(?<![^\s("'`])"""
_AFTER = r"""(?=[.,;:!?)"'`]*(?:\s|$))"""
_PHRASE = re.compile(_BEFORE + "(?:" + "|".join(map(re.escape, _PHRASES)) + ")" + _AFTER)
_NAME = re.compile(
    _BEFORE + r"[\w./-]+(?:\[(?:[0-9]{1,5}|\.{3})?\][\w.-]*)*(?<!\.)(?::\d{1,5}(?:-\d{1,5})?)?" + _AFTER
)
_LINE_NUMBER = re.compile(r"\A\d{1,5}(?::|\s)\s*")
_BUILD = re.compile(
    _BEFORE + r"((?:Dokimos |version=)[0-9]{1,4}(?:\.[0-9]{1,4}){2} )"
    r"(?:build=[0-9a-f]{64}|commit=[0-9a-f]{40})" + _AFTER
)
_AUDIT_NAME = re.compile(
    r'"(?:schema_placeholders|pages\.last_tested_ms|row_list_locators|source_seeded_locators'
    r"|browser_verified_locators|verified_fixed_findings|jira_acceptance_criteria_field|console\.allow"
    r"|jira\.allow|settle_timeout_seconds|wait_timeout_seconds|keep_raw_console|frame_load_incomplete|incomplete_requests"
    r"|incomplete_unsupported_content|incomplete_unreadable_json|incomplete_unexpected_shape|"
    r'unassigned_console|unassigned_graphql)(?="\s*:)'
)
_AUDIT_VALUES = re.compile(
    r'"version"\s*:\s*"[0-9]{1,4}(?:\.[0-9]{1,4}){2}"\s*,\s*'
    r'"build"\s*:\s*"[0-9a-f]{64}"(?=[,}])|'
    r'"last_synced_ms"\s*:\s*1[0-9]{12}(?=[,}])|'
    r"\bpages\.last_tested_ms=unbuilt\b"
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


type Inventory = tuple[tuple[Path, int, int, int, int], ...]


def _inventory() -> Inventory:
    paths = [PLUGIN_ROOT / "GLOSSARY.md", PLUGIN_ROOT / ".claude-plugin/plugin.json"]
    for folder in _SOURCE_FOLDERS:
        root = PLUGIN_ROOT / folder
        if not root.is_symlink():
            paths.extend(
                directory / name
                for directory, names in source_walk(root)
                if not any(part.startswith(".") for part in directory.relative_to(root).parts)
                for name in names
                if not name.startswith(".")
            )
    files = []
    for path in paths:
        if path.suffix in _SOURCE_TYPES:
            with suppress(OSError):
                info = path.lstat()
                files.append((path, info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns))
    return tuple(files)


@lru_cache(maxsize=1)
def _shipped_source(inventory: Inventory) -> tuple[set[str], set[str]]:
    """Return shipped file names and their stripped lines. Skip links and unreadable files."""
    files, lines = set[str](), set[str]()
    for path, *_ in inventory:
        with suppress(OSError, ValueError), regular_file(path) as fd:
            if os.fstat(fd).st_nlink != 1:
                continue
            with open(fd, encoding="utf-8", closefd=False) as stream:
                text = stream.read(_SOURCE_LIMIT + 1)
            if len(text) <= _SOURCE_LIMIT:
                files.add(path.relative_to(PLUGIN_ROOT).as_posix())
                lines.update(line.strip() for line in text.splitlines())
    return files, lines


def _known_names(names: frozenset[str]) -> frozenset[str]:
    return _FILES | {
        name
        for name in names | {name.rpartition(".")[2] for name in names}
        if "_" in name or name.count(".") > 1 or name.rpartition(".")[2] not in _DOMAIN_ENDINGS
    }


_KNOWN = _known_names(REPORT_FIELDS)


def private_details(draft: str) -> list[tuple[int, list[str]]]:
    """Return each line number to review with the categories found there."""
    files, source = _shipped_source(_inventory())

    def drop_known(match: re.Match[str]) -> str:
        name = re.sub(r"\[[^]]+\]", "[]", match[0])
        return " " if name in _KNOWN or name.partition(":")[0] in files else match[0]

    def drop_field(match: re.Match[str]) -> str:
        return " " if match[0] in REPORT_FIELDS else match[0]

    found = []
    for number, line in enumerate(draft.splitlines(), 1):
        if line.strip() in source or _LINE_NUMBER.sub("", line.strip(), count=1) in source:
            continue
        rest = _AUDIT_NAME.sub(" ", _AUDIT_VALUES.sub(" ", line))
        rest = _NAME.sub(drop_known, _PHRASE.sub(" ", _ERROR.sub(drop_field, _BUILD.sub(r"\1 ", rest))))
        kinds = [kind for kind, pattern in _PRIVATE.items() if pattern.search(rest)]
        if mask(line) != line:
            kinds.append("secret")
        if kinds:
            found.append((number, kinds))
    return found
