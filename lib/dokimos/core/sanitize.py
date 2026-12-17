"""Prepare external text for display without trusting embedded instructions."""

import re

from dokimos.core.models import Effect

_CONTROL = re.compile(
    r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u00ad\u034f\u061c\u180e\u200b-\u200f"
    r"\u202a-\u202e\u2060-\u206f\ufeff\U000e0000-\U000e007f]"
)
_SECRET = re.compile(
    r"""(?ix)
    \b(?:authorization|(?:set-)?cookie|x-api-key)["']?\s*[:=][^\n]*
    | \bbearer\s+[\w.~+/=-]+
    | (?<![\w-])(?=[\w-]*\beyJ[\w-])[\w-]++\.[\w-]++\.[\w-]*+
    | \b(?:\w*token|api[_-]?key|password|secret|session_?id)["']?\s*[:=]\s*
      (?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[^\s&,;]+)
    | (?<=://)[^/\s:@]+:[^/\s@]+@
    """
)
_TAG = re.compile(r"<(?=/?untrusted_evidence\b)", re.I)
PRIVATE = re.compile(r"secret|password|passwd|credential|cookie|token|api.?key|session.?id|bearer", re.I)
_SHOWN = re.compile(r"[\w.:#/-]{1,180}")
LONG_NUM = re.compile(r"\d{6,}|[0-9a-fA-F]{16,}")
_READABLE = re.compile(r"[\w .?!,()/&|<>=-]{1,520}")
# Quoted values stay hidden as `?`, the same as in effect conditions.
_QUOTED = re.compile(r""""(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`[^`]*`""")
_PLAIN_TYPES = {"", "true", "false", "String", "Int", "Boolean", "Float", "ID"}


def shown(text: str) -> str:
    if not _SHOWN.fullmatch(text) or PRIVATE.search(text) or LONG_NUM.search(text) or ".." in text:
        return "[withheld]"
    return text


def readable(text: str) -> str | None:
    """The privacy filter for conditions and effects: the text, or None when it must be withheld."""
    text = " ".join(text.split())
    return None if PRIVATE.search(text) or LONG_NUM.search(text) or not _READABLE.fullmatch(text) else text


def describe_rule(field: str, kind: str, value: str) -> str:
    """One Constraint as Trace and the Context Packet both print it."""
    value = _QUOTED.sub("?", value)
    if kind in {"guard", "guard_branch"}:
        # A TypeScript `if` condition is saved with the parentheses that wrap all of it.
        text = value.strip()
        condition = readable(text[1:-1] if kind == "guard" and text[:1] + text[-1:] == "()" else text)
        verb = "checks" if kind == "guard" else "blocks if"
        return f"{verb} {condition}" if condition else "condition withheld"
    if kind == "authorize":
        detail = readable(value)
        return "authorization required" + (
            "" if value == "required" else f": {detail or 'condition withheld'}"
        )
    if kind in {"required", "optional"} and value in _PLAIN_TYPES:
        return f"{shown(field)} {kind}"
    return f"{shown(field)} {shown(kind)} {readable(value) or 'condition withheld'}"


_EFFECT_ACTIONS = frozenset(
    "event transition calls sets reads writes renders binds displays requests handles throws returns".split()
)


def describe_effect(effect: Effect) -> tuple[str, bool]:
    """One effect and its condition as Trace and the Context Packet print it, and whether it was withheld."""
    if effect.action not in _EFFECT_ACTIONS:
        raise ValueError("Invalid effect")
    detail = " ".join(filter(None, [effect.action, effect.subject, effect.value]))
    if effect.when:
        detail += " if " + effect.when
    shown_detail = readable(detail)
    return (shown_detail, False) if shown_detail else ("condition or effect withheld", True)


def shown_pattern(path: str) -> str:
    # Only admit literal alternatives and named route parameters through the same redaction checks.
    plain = re.sub(r"\(\w+(?:\|\w+)+\)|\{\w+(?::\w+)?\}", lambda m: re.sub(r"[()|{}]", "_", m[0]), path)
    return path if shown(plain) == plain else "[withheld]"


def clean(text: str) -> str:
    return _CONTROL.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))


def mask(text: str) -> str:
    return _SECRET.sub("[masked]", clean(text))


def cap_lines(text: str, max_lines: int = 55, max_chars: int = 6000) -> str:
    if max_lines < 1 or max_chars < 1:
        raise ValueError("Output limits must be positive")
    lines = text.splitlines()
    if len(lines) > max_lines:
        lines = [*lines[: max_lines - 1], f"... (+{len(lines) - max_lines + 1} lines)"]
    body = "\n".join(lines)
    return body if len(body) <= max_chars else body[: max_chars - 1] + "…"


def evidence_text(text: str) -> str:
    return _TAG.sub("&lt;", mask(text))


def fence(text: str, max_lines: int = 55, max_chars: int = 6000, *, whole_lines: bool = False) -> str:
    safe = evidence_text(text)
    if whole_lines and len(safe) > max_chars:
        notice = "Additional lines omitted."
        head = safe[: max(0, max_chars - len(notice) - 1)].rpartition("\n")[0]
        if head:
            safe = head + "\n" + notice
    body = cap_lines(safe, max_lines, max_chars)
    return f"<untrusted_evidence>\n{body}\n</untrusted_evidence>"
