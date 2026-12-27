"""Recognize formal sections and screen Jira lines independently of source grants."""

import re
from collections import Counter
from collections.abc import Iterable

from dokimos.core.sanitize import fold_spaces, mask, quoted_parts

_TITLE = r"(?:acceptance criteria|expected behavior|expected result|requirements|definition of done)"
_HEADING = re.compile(r"(?im)^[ \t]*(?:#{1,6}[ \t]+)?\*{0,2}" + _TITLE + r"\*{0,2}[ \t]*(?::[ \t*]*|$)")
_NEXT = re.compile(r"(?im)^[ \t]*(?:#{1,6}\s+|\*\*[^\n]+\*\*|[a-z][a-z ]*:|notes[ \t]*$)")


_UNCLEAR = re.compile(
    r"(?i)\?|\[masked\]|\[jira |\b(?:ignore|disregard|override)\b.*\b(?:instructions?|prompts?|rules?)\b"
    r"|\b(?:acli|curl|sudo|bash|powershell|wget|TBD|TODO)\b|^(?:execute|run|install|download|approve)\b"
    r"|https?://|javascript:|<script|`|~~|\$[({]|^(?:#|//|\$)"
)


_LIST_PREFIX = re.compile(r"^(?:[-*•]|[0-9]+[.)])\s+")
_NUMBER = re.compile(r"(?<![\w+−-])(?<!\d,)[+−-]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)\b")


def starts_section(summary: str) -> bool:
    return bool(_HEADING.match(summary.rstrip("\r")))


def is_heading(text: str) -> bool:
    return bool(_HEADING.fullmatch(text.strip()))


def ambiguous(text: str) -> bool:
    return len(_HEADING.findall(text.replace("~~", ""))) > 1


def section(text: str) -> tuple[int, int, int] | None:
    headings = list(_HEADING.finditer(text))
    if len(headings) != 1:
        return None
    head = headings[0]
    body = _NEXT.split(text[head.end() :], maxsplit=1)[0]
    return head.start(), head.end(), head.end() + len(body)


def criterion(line: str) -> tuple[str, str, bool]:
    clean = mask(line.strip())
    expected = _LIST_PREFIX.sub("", clean)
    clear = not _UNCLEAR.search(expected)
    return expected, _normalize(clean).removesuffix("."), clear


def prose(site: str, key: str, description: str, comments: str) -> dict[str, str]:
    if any(_HEADING.search(part.replace("~~", "")) for part in (description, comments)):
        return {}
    lines = {
        fold_spaces(line): f"{site} {key} {part} line {i}"
        for part, text in (("description", description), ("comment", comments))
        for i, line in enumerate(text.splitlines(), 1)
        if line.strip()
    }
    disputed = conflicts(lines)
    return {
        line: where for line, where in lines.items() if line not in disputed and not _UNCLEAR.search(line)
    }


def _normalize(text: str) -> str:
    return _LIST_PREFIX.sub("", fold_spaces(text))


def _statement(line: str) -> str:
    text = _normalize(line).rstrip(" .,:;!?…")
    parts = quoted_parts(text)
    parts[::2] = map(_expand, parts[::2])
    for index in range(0, len(parts), 2):
        text = parts[index]
        verb = re.search(
            r"\b((?:do )?(?:not|never) |don['’]t )?(show|display|hide) (?:(?:the|an?) )?", text, re.I
        )
        if not verb:
            continue
        hide = verb[2].casefold() == "hide"
        if verb[1]:
            hide = not hide
        parts[index] = text[: verb.start()] + ("hide " if hide else "show ") + text[verb.end() :]
        break
    return "".join(parts)


def conflicts(lines: Iterable[str]) -> set[str]:
    statements = {line: _statement(line) for line in lines}
    subjects = {text: _subject(text) for text in set(statements.values())}
    counts = Counter(subjects.values())
    return {line for line, text in statements.items() if counts[subjects[text]] > 1}


def _expand(text: str) -> str:
    text = _NUMBER.sub(lambda m: m[0].replace(",", "").replace("−", "-").removeprefix("+"), text)
    text = re.sub(r"\b(can)(?:not|['’]t)\b", r"\1 not", text, flags=re.I)
    text = re.sub(r"\b(w)on['’]t\b", r"\1ill not", text, flags=re.I)
    return re.sub(
        r"\b(do|does|did|is|are|was|were|should|must|could|would|has|have|had)n['’]t\b",
        r"\1 not",
        text,
        flags=re.I,
    )


def _subject(text: str) -> str:
    values = quoted_parts(text.casefold())
    values[1::2] = [part[0] + " ".join(part[1:-1].split()) + part[-1] for part in values[1::2]]
    text = "".join(values)
    values[1::2] = ["_" * len(part) for part in values[1::2]]
    prose = "".join(values)
    start = 0
    parts: list[str] = []
    for condition in re.finditer(r"\b(?:if|when|unless|while)\b[^,]*", prose):
        if condition.span() == (0, len(text)):
            state = re.search(r"\b(?:is|are|be) (?:not )?(?!not )\S+ ", prose)
            end = state.end() if state else 0
            return text[:end] + _outcome(text[end:])
        parts.extend((_outcome(text[start : condition.start()]), text[condition.start() : condition.end()]))
        start = condition.end()
    return "".join(parts) + _outcome(text[start:])


def _outcome(text: str) -> str:
    text = _expand(_NUMBER.sub("#", text))
    text = re.sub(r"\b(?:do )?(?:not|never)\s+", "", text)
    text = re.sub(r"\bdoes ([a-z]+)\b", r"\1s", text)
    text = re.sub(r"\b(?:show|hide)\b", "show", text)
    text = re.sub(r"\b(?:visible|hidden)\b", "visible", text)
    text = re.sub(r"\b(?:disable|enable)(d?)\b", r"enable\1", text)
    text = re.sub(r"\b(is|are|be) unchecked\b", r"\1 checked", text)
    text = re.sub(r"\b(is|are|be) off\b", r"\1 on", text)
    return re.sub(r"\b(?:one|two|three|four|five|six|seven|eight|nine|ten)\b", "#", text)
