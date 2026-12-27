"""Recognize formal sections and screen Jira lines independently of source grants."""

import re
from collections import Counter
from collections.abc import Iterable, Iterator
from decimal import Decimal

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
_COMPARISONS = {
    "at least": ">=",
    "at most": "<=",
    "greater than": ">",
    "more than": ">",
    "less than": "<",
    "fewer than": "<",
}
_BOUND = re.compile(rf"(\b(?:{'|'.join(_COMPARISONS)})|[<>]=?) *([$£€]?)({_NUMBER.pattern})")
type _Endpoints = dict[str, tuple[Decimal, int]]
_OPPOSITES = {
    "unchecked": "checked",
    "off": "on",
    "collapsed": "expanded",
    "closed": "open",
    "deselected": "selected",
}
_STATE = re.compile(r"\b(is|are|be) (" + "|".join(_OPPOSITES) + r")\b")
_CONDITION = r"\b(?:if|when|unless|while)\b"
_CHOICE = re.compile(rf"^({_CONDITION} .*?\b(?:select|choose|pick) option \d+) ", re.I)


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
    text = _LIST_PREFIX.sub("", fold_spaces(text))
    return text[:1].lower() + text[1:]


def _statement(line: str) -> str:
    text = _normalize(line).rstrip(" .,:;!?…")
    parts = quoted_parts(text)
    parts[::2] = map(_expand, parts[::2])
    if "," not in parts[0]:
        parts[0] = _CHOICE.sub(r"\1, ", parts[0])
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
    impossible = _incompatible_bounds(subjects)
    return {line for line, text in statements.items() if counts[subjects[text]] > 1 or text in impossible}


def _outcome_bound(prose: str) -> re.Match[str] | None:
    start = 0
    for begin, end in _conditions(prose):
        if match := _BOUND.search(prose, start, begin):
            return match
        start = end
    return _BOUND.search(prose, start)


def _incompatible_bounds(statements: Iterable[str]) -> set[str]:
    """Compare each bound against the tightest opposing limit, ordering < x before x before > x."""
    groups: dict[tuple[str, str, str], tuple[_Endpoints, _Endpoints]] = {}
    for statement in statements:
        parts = quoted_parts(statement)
        parts[::2] = map(str.casefold, parts[::2])
        if not (match := _outcome_bound(_unquoted(parts))):
            continue
        text = "".join(parts)
        key = text[: match.start()].rstrip(), match[2], text[match.end() :]
        lower, upper = groups.setdefault(key, ({}, {}))
        op = _COMPARISONS.get(match[1], match[1])
        limits = lower if op.startswith(">") else upper
        limits[statement] = Decimal(match[3]), {">": 1, "<": -1}.get(op, 0)
    disputed = set[str]()
    for lower, upper in groups.values():
        if lower and upper:
            minimum, maximum = max(lower.values()), min(upper.values())
            disputed.update(line for line, value in lower.items() if value > maximum)
            disputed.update(line for line, value in upper.items() if value < minimum)
    return disputed


def _expand(text: str) -> str:
    text = text.replace("≥", ">=").replace("≤", "<=")
    text = _NUMBER.sub(lambda m: m[0].replace(",", "").replace("−", "-").removeprefix("+"), text)
    text = re.sub(r"\b(can)(?:not|['’]t)\b", r"\1 not", text, flags=re.I)
    text = re.sub(r"\b(w)on['’]t\b", r"\1ill not", text, flags=re.I)
    return re.sub(
        r"\b(do|does|did|is|are|was|were|should|must|could|would|has|have|had)n['’]t\b",
        r"\1 not",
        text,
        flags=re.I,
    )


def _conditions(prose: str) -> Iterator[tuple[int, int]]:
    for condition in re.finditer(_CONDITION + r"[^,]*", prose):
        if condition.span() == (0, len(prose)):
            state = re.search(r"\b(?:is|are|be) (?:not )?(?!not )\S+ ", prose)
            yield 0, state.end() if state else 0
        else:
            yield condition.span()


def _unquoted(parts: list[str]) -> str:
    return "".join("_" * len(part) if i % 2 else part for i, part in enumerate(parts))


def _subject(text: str) -> str:
    values = quoted_parts(text.casefold())
    values[1::2] = [part[0] + " ".join(part[1:-1].split()) + part[-1] for part in values[1::2]]
    text = "".join(values)
    start = 0
    parts: list[str] = []
    for begin, end in _conditions(_unquoted(values)):
        parts.extend((_outcome(text[start:begin]), text[begin:end]))
        start = end
    return "".join(parts) + _outcome(text[start:])


def _outcome(text: str) -> str:
    text = _expand(_NUMBER.sub("#", text))
    text = re.sub(r"\b(?:do )?(?:not|never)\s+", "", text)
    text = re.sub(r"\bdoes ([a-z]+)\b", r"\1s", text)
    text = re.sub(r"\b(?:show|hide)\b", "show", text)
    text = re.sub(r"\b(?:visible|hidden)\b", "visible", text)
    text = re.sub(r"\b(?:disable|enable)(d?)\b", r"enable\1", text)
    parts = quoted_parts(text)
    for index in range(0, len(parts), 2):
        parts[index] = _STATE.sub(lambda m: f"{m[1]} {_OPPOSITES[m[2]]}", parts[index])
    return re.sub(r"\b(?:one|two|three|four|five|six|seven|eight|nine|ten)\b", "#", "".join(parts))
