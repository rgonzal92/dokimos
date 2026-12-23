"""Prepare external text for display without trusting embedded instructions."""

import re
from collections.abc import Callable
from fnmatch import fnmatchcase

import msgspec

from dokimos.core.endpoints import OPTIONAL_PARAMETER
from dokimos.core.models import SHORT_REF, Effect, Locator, Symbol

_CONTROL = re.compile(
    r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u00ad\u034f\u061c\u180e\u200b-\u200f"
    r"\u202a-\u202e\u2060-\u206f\ud800-\udfff\ufeff\U000e0000-\U000e007f]"
)
_SECRET = re.compile(
    r"""(?ix)
    \b(?:authorization|(?:set-)?cookie|x-api-key)["']?\s*[:=][^\n]*
    | \bbearer\s+[\w.~+/=-]+
    | (?<![\w-])(?=[\w-]*\beyJ[\w-])[\w-]++\.[\w-]++\.[\w-]*+
    | \b\w*(?:token|passw(?:or)?d|pwd|secret|session_?id|(?:api|access|private|secret)[_-]?key)["']?\s*[:=]\s*
      (?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[^\s&,;]+)
    | (?-i:\b(?:gh[pousr]_|github_pat_)\w{20,}|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b)
    | (?<=://)[^/\s:@]+:[^/\s@]+@
    """
)
_TAG = re.compile(r"<(?=/?untrusted_evidence\b)", re.I)
PRIVATE = re.compile(r"secret|password|passwd|credential|cookie|token|api.?key|session.?id|bearer", re.I)
_PHRASE = re.compile(r"\w+(?:\.\w+)*(?: (?:[+-] )?\w+(?:\.\w+)*){1,7}")
_SHOWN = re.compile(r"[\w.:#/-]{1,180}")
LONG_NUM = re.compile(r"\d{6,}|[0-9a-fA-F]{16,}")
_READABLE = re.compile(r"[\w .?!,()/&|<>=\"\[\]-]{1,520}")
_CLOCK = re.compile(r"(?<![\w.:\]-])(?:[01]?\d|2[0-3]):[0-5]\d(?![\w.:-])")
_QUOTED = re.compile(r""""(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`[^`]*`""")
# A quoted value shows only when it names a role, permission or state: it reads like an
# identifier and sits beside one of these fields or inside a permission call.
_LITERAL = re.compile(r"[A-Za-z][\w.-]{0,39}|")
_RULE_FIELDS = frozenset(
    "role roles permission permissions scope status state type kind mode plan tier level".split()
)
_ROUTE = re.compile(r"/(?:[A-Za-z][\w-]{0,39}(?:/:?[A-Za-z][\w-]{0,39}){0,5}/?)?")
_ROUTE_ARG = re.compile(r"\bpathname\.(?:startsWith|endsWith|includes)\(\s*$")
_VERB = re.compile(r"GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS")
_ADDRESS = re.compile(r"\.[a-z]{2,63}(?![\w.-])|(?<![\w.])\d{1,3}(?:\.\d{1,3}){3}(?![\w.])", re.I)
_DIALLED = re.compile(r"\d(?:[ ().-]{0,3}\d){6,}")
_ISO_DAY = re.compile(r"\d{4}-\d\d-\d\d")
_FIXED = re.compile(r"(?:[\w ,/.-]|\\\W)*\w(?:[\w ,/.-]|\\\W)*")
PERMISSION_CALL = re.compile(
    r"(?:\w+\.)*(?:can(?:[A-Z]\w*)?|(?:use|has)Permissions?|has(?:Any)?Roles?|isAdmin\w*)"
)
_ACCESS_CHECK = re.compile(rf"(?i:\broles?\b|\bpermissions?\b)|\b{PERMISSION_CALL.pattern}\(")
_CALL = re.compile(r"(?<![\w$.])([A-Za-z_$][\w$]*)\(")
_PERMISSION_ARG = re.compile(rf"\b{PERMISSION_CALL.pattern}\((?:[^()]*,)?\s*$")
_FIELD_BEFORE = re.compile(r"([\w.]+)\)?\s*[!=]==?\s*$")
_FIELD_AFTER = re.compile(r"^\s*[!=]==?\s*\(?([\w.]+)")
_PLAIN_TYPES = {"", "true", "false", "String", "Int", "Boolean", "Float", "ID"}


_NON_WORD = re.compile(r"\W+")
_PATTERN = re.compile(r"[\w .?+*^$|(){}\\[\],/-]{1,120}")
_LOCAL_PATH = re.compile(r"(?:^|[\s=(\"'])(?:~|[A-Za-z]:|\.\.?)?/[^/\s]+/")
_PARAMETER = re.compile(r"\(\w+(?:\|\w+)+\)|\{\w+(?::\w+)?\}")
_DELIMITER = re.compile(r"[()|{}]")
NUMBER = re.compile(r"^[0-9]+\s+")


def intent_name(identity: str) -> str:
    name = _NON_WORD.sub("_", identity.lower()).strip("_")
    return "control_" + name if SHORT_REF.fullmatch(name) else name


def source_locator(test_id: str, role: str, name: str, selector: str, chain: str = "") -> Locator | None:
    identity = test_id or selector or (f"{role}_{name}" if role and name else "")
    intent = intent_name(identity)
    if not intent or any(
        private(s) or mask(s) != s or len(s) > 300 for s in (intent, test_id, role, name, selector, chain)
    ):
        return None
    if role == "button" and NUMBER.match(name.strip()):
        return None
    return Locator(0, intent, chain, test_id or None, role or None, name or None, selector or None)


def private(text: str) -> bool:
    """Whether text looks like a secret or a long identifier number, which is never shown."""
    return bool(PRIVATE.search(text) or LONG_NUM.search(text))


def access_check(condition: str, helpers: tuple[str, ...] = ()) -> bool:
    """Whether a saved condition checks a role or permission, or calls a configured permission helper."""
    calls = _CALL.findall(_QUOTED.sub("", condition)) if helpers else ()
    return bool(_ACCESS_CHECK.search(condition)) or any(fnmatchcase(c, h) for c in calls for h in helpers)


def shown(text: str) -> str:
    if not _SHOWN.fullmatch(text) or private(text) or ".." in text:
        return "[withheld]"
    return text


def _field(name: str) -> str:
    """The name of a Constraint's field, which can also be a control label or a simple sum."""
    return name if len(name) <= 80 and _PHRASE.fullmatch(name) and not private(name) else shown(name)


def operation_kind(item: Symbol | None) -> str:
    if item and item.kind == "operation" and item.category in {"query", "mutation", "subscription"}:
        return f" [{item.category}]"
    return ""


def readable(text: str) -> str | None:
    """The privacy filter for conditions and effects: the text, or None when it must be withheld.

    A colon can start a port, address, URL or header value, so it shows only in a choice or clock time.
    A plus can start a phone number or sit in a key, so it shows only between spaces.
    """
    text = " ".join(text.split())
    if private(text) or text.count('"') % 2 or mask(text) != text or _TAG.search(text):
        return None
    plain = " ".join(_choices(_CLOCK.sub("0", text).replace(" + ", " ").split(" ")))
    return text if _READABLE.fullmatch(plain) else None


def _choices(words: list[str]) -> list[str]:
    """The words without each `:` that ends a choice opened by an earlier `?`. Any other `:` stays."""
    opened, kept = 0, list[str]()
    for index, word in enumerate(words[:-1]):
        before = words[index - 1] if index else "?"
        if word == ":" and opened > (before == "?") and not words[index + 1].startswith(":"):
            opened -= 1
        else:
            kept.append(word)
            opened += word == "?" and index > 0
    return [*kept, *words[-1:]]


def contact(text: str) -> bool:
    """Whether a value reads like a host, a network address or a phone number."""
    return bool(_ADDRESS.search(text) or _DIALLED.search(_ISO_DAY.sub("", text)))


def _pattern(field: str, pattern: str) -> str:
    """A saved pattern. One that accepts only fixed text shows what `literal` would show of that text."""
    if private(pattern) or not _PATTERN.fullmatch(pattern):
        return "[withheld]"
    body = re.sub(r"^/(.*)/[a-z]*$", r"\1", pattern).replace("(?:", "(")
    choices = re.sub(r"(?<!\\)[()^$]", "", body).split("|")
    if not all(map(_FIXED.fullmatch, choices)):
        return pattern
    values = [re.sub(r"\\(\W)", r"\1", choice) for choice in choices]
    exact = body.startswith("^") and body.endswith("$")
    hidden = any(contact(value) or exact and literal(value, field) == "?" for value in values)
    return "[withheld]" if hidden else pattern


def literal(content: str, field: str = "", *, permission: bool = False) -> str:
    """A string value compared with `field`, or passed to a permission call, as conditions show it.

    Anything that may name a person, host or secret prints as `?`. A `pathname` shows plain routes
    and a `method` shows HTTP methods.
    """
    name = field.rpartition(".")[2].lower()
    if (form := {"pathname": _ROUTE, "method": _VERB}.get(name)) and form.fullmatch(content):
        return "?" if private(content) else f'"{content}"'
    rule_field = name in _RULE_FIELDS
    plain = (
        (permission or rule_field and not contact(content))
        and _LITERAL.fullmatch(content)
        and not private(content)
    )
    return f'"{content}"' if plain else "?"


def _quoted(match: re.Match[str], authorize: bool) -> str:
    text, start, end = match.string, match.start(), match.end()
    value = match[0][1:-1]
    if authorize or _PERMISSION_ARG.search(text[:start]):
        return literal(value, permission=True)
    if _ROUTE_ARG.search(text[:start]):
        return literal(value, "pathname")
    if field := _FIELD_BEFORE.search(text[:start]) or _FIELD_AFTER.search(text[end:]):
        return literal(value, field[1])
    return "?"


def describe_rule(field: str, kind: str, value: str) -> str:
    """One Constraint as Trace and the Context Packet both print it."""
    if kind in {"pattern", "regex"}:
        plain = value.removeprefix("@").strip('"') if value.endswith('"') else value
        return f"{_field(field)} {kind} {_pattern(field, plain)}"
    value = _QUOTED.sub(lambda match: _quoted(match, kind == "authorize"), value)
    if kind == "guard":
        # A TypeScript `if` condition is saved with the parentheses that wrap all of it.
        # Other saved conditions, such as `blocks if ...`, read as a whole sentence.
        text = value.strip()
        wrapped = text[:1] + text[-1:] == "()"
        condition = readable(text[1:-1] if wrapped else text)
        return ("checks " if wrapped else "") + condition if condition else "condition withheld"
    if kind == "authorize":
        detail = readable(value)
        return "authorization required" + (
            "" if value == "required" else f": {detail or 'condition withheld'}"
        )
    if kind in {"required", "optional"} and value in _PLAIN_TYPES or not value:
        return f"{_field(field)} {shown(kind)}"
    return f"{_field(field)} {shown(kind)} {readable(value) or 'condition withheld'}"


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
    checked = detail
    if effect.action == "requests" and shown_pattern(effect.subject) == effect.subject:
        checked = detail.replace(effect.subject, _DELIMITER.sub("_", effect.subject), 1)
    shown_detail = " ".join(detail.split()) if readable(checked) else None
    return (shown_detail, False) if shown_detail else ("condition or effect withheld", True)


def shown_pattern(path: str) -> str:
    # Only admit literal alternatives and named route parameters through the same redaction checks.
    plain = _PARAMETER.sub(lambda m: _DELIMITER.sub("_", m[0]), path)
    plain = OPTIONAL_PARAMETER.sub(r"\1_", plain).removesuffix("/*")
    return path if shown(plain) == plain else "[withheld]"


def clean(text: str) -> str:
    """Drop every character that shows nothing, so none can hide a secret or a tag from later checks."""
    text = _CONTROL.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))
    return text if text.isprintable() else "".join(c for c in text if c.isprintable() or c.isspace())


def mask(text: str) -> str:
    return _SECRET.sub("[masked]", clean(text))


# Lines of untrusted text shown in one block at most.
MAX_LINES = 55


def spec_text(text: str) -> str:
    """Text from a Playwright test as the Source Map saves it. Names of local files are withheld."""
    if _LOCAL_PATH.search(text) or private(text):
        return "[withheld]"
    return mask(" ".join(text.split()))


def cap_lines(
    text: str,
    max_lines: int = MAX_LINES,
    max_chars: int = 6000,
    *,
    max_bytes: int | None = None,
    whole_lines: bool = False,
) -> str:
    if max_lines < 1 or max_chars < 1 or (max_bytes is not None and max_bytes < 3):
        raise ValueError("Output limits must be positive")
    lines = text.splitlines()
    if len(lines) > max_lines:
        lines = [*lines[: max_lines - 1], f"... (+{len(lines) - max_lines + 1} lines)"]
    body = "\n".join(lines)
    if len(body) <= max_chars and (max_bytes is None or len(body.encode()) <= max_bytes):
        return body
    prefix = body[: max_chars - 1]
    if max_bytes is not None:
        prefix = prefix.encode()[: max_bytes - len("…".encode())].decode(errors="ignore")
    if whole_lines:
        notice = "Additional lines omitted."
        head = prefix[: -len(notice)].rpartition("\n")[0]
        if head:
            return head + "\n" + notice
    return prefix + "…"


def evidence_text(text: str) -> str:
    return _TAG.sub("&lt;", mask(text))


def fence(
    text: str,
    max_lines: int = MAX_LINES,
    max_chars: int = 6000,
    *,
    whole_lines: bool = False,
    max_bytes: int | None = None,
) -> str:
    body = cap_lines(evidence_text(text), max_lines, max_chars, max_bytes=max_bytes, whole_lines=whole_lines)
    return f"<untrusted_evidence>\n{body}\n</untrusted_evidence>"


def each_text(value: object, change: Callable[[str], str]) -> object:
    """The same plain data with every text value changed. Keys stay."""
    if isinstance(value, str):
        return change(value)
    if isinstance(value, dict):
        return {key: each_text(item, change) for key, item in value.items()}
    return [each_text(item, change) for item in value] if isinstance(value, list | tuple) else value


def fence_json(value: object) -> str:
    """Fence structured data as valid JSON. Each text is redacted before encoding, never the JSON itself."""
    body = msgspec.json.encode(each_text(msgspec.to_builtins(value), evidence_text)).decode()
    return f"<untrusted_evidence>\n{body}\n</untrusted_evidence>"
