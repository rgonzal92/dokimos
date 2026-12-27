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
      (?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*+`|
       “(?:\\.|[^“”\\])*+”|‘(?:\\.|[^‘’\\]|(?<=\w)’(?=\w))*+’|[^\s&,;]+)
    | (?-i:\b(?:gh[pousr]_|github_pat_)\w{20,}|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b)
    | (?<=://)[^/\s:@]+:[^/\s@]+@
    """
)
_TAG = re.compile(r"<(?=/?untrusted_evidence\b)", re.I)
_INVISIBLE = re.compile(
    r"[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e\u2060-\u206f\u2800"
    r"\u3164\ufe00-\ufe0f\ufeff\uffa0\ufff0-\ufff8\U0001bca0-\U0001bca3\U0001d159\U0001d173-\U0001d17a"
    r"\U000e0000-\U000e0fff]"
)
PRIVATE = re.compile(r"secret|password|passwd|credential|cookie|token|api.?key|session.?id|bearer", re.I)
_PHRASE = re.compile(r"\w+(?:\.\w+)*(?: (?:[+-] )?\w+(?:\.\w+)*){1,7}")
_SHOWN = re.compile(r"[\w.:#/-]{1,180}")
LONG_NUM = re.compile(r"\d{6,}|[0-9a-fA-F]{16,}")
_READABLE = re.compile(r"[\w .?!,()/&|<>=\"\[\]-]{1,520}")
_LONGEST = 4_000
_CLOCK = re.compile(r"(?<![\w.:\]-])(?:[01]?\d|2[0-3]):[0-5]\d(?![\w.:-])")
_QUOTED_INPUT = re.compile(
    r"""\\[\\'"`“”‘’] | (?<=\w)' |
        ("(?:[^"\\]|\\.)*+" |
        '(?:[^'\\]|\\.|(?<=\w)'(?=\w))*+' |
        “(?:[^“”\\]|\\.)*+” |
        ‘(?:[^‘’\\]|\\.|(?<=\w)’(?=\w))*+’ |
        `(?:[^`\\]|\\.)*+`)""",
    re.VERBOSE,
)
QUOTED = re.compile(r""""(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`[^`]*`""")
# A quoted value shows only when it names a role, permission or state: it reads like an
# identifier and sits beside one of these fields or inside a permission call.
_LITERAL = re.compile(r"[A-Za-z][\w.-]{0,39}|")
_RULE_FIELDS = frozenset(
    "role roles permission permissions scope status state type kind mode plan tier level".split()
)
_ROUTE = re.compile(r"/(?:[A-Za-z][\w-]{0,39}(?:/:?[A-Za-z][\w-]{0,39}){0,5}/?)?")
_ROUTE_ARG = re.compile(r"\bpathname\.(?:startsWith|endsWith|includes)\(\s*$")
_VERB = re.compile(r"GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS")
_ADDRESS = re.compile(
    r"""(?ix) (?<![\w-]) (?:
      (?:[\w-]+\.)+ (?:com|net|org|io|dev|app|cloud|biz|gov|edu|ai|internal|intranet|corp|local|lan
        |localdomain|localhost|example|invalid)
      | (?:[\w-]+\.){2,} (?:test|home|private|info|co
        |uk|de|fr|nl|eu|us|ca|au|nz|jp|cn|br|es|se|ch|pl|ru|kr|sg|za|ie|dk|fi|cz|pt|mx)
      | (?:(?!v\d)[a-z][a-z-]*\d+|db|sql|srv|server|host|cache|redis|mail|smtp|ldap|vpn|proxy)
        (?:\.[\w-]+){2,}
      | \d{1,3}(?:\.\d{1,3}){3} | ip(?:-\d{1,3}){4}
    ) (?![\w-]|\.\w)"""
)
_DIALLED = re.compile(r"\d(?:[ ().-]{0,3}\d){6,}")
_DAY = re.compile(r"(?<!\d)(?:\d{4}([.-])\d\d\1\d\d|\d\d?([.-])\d\d?\2(?:19|20)\d\d)(?!\d)")
_SPAN = re.compile(r"(?<![\d(])(?<!\d[ ).-])(0|[1-9]\d{0,8})( - |-)([1-9]\d{0,8})(?![ ().-]{0,3}\d)")
_ESCAPED = re.compile(r"\\x([0-9a-f]{2})|\\u00([0-9a-f]{2})|\\(\W)|\[\\?([.-])\]", re.I)
_ANY_CHARACTERS = re.compile(r"(?:\[[^\]]*\]|\\\w|\.(?=[*+?{]))(?:\{[\d,]*\}|[*+?]+)*")
_OCTETS = re.compile(r"(?<![\d{,\\])\d{1,3}(?:\\\.|\[\.\])\d{1,3}(?!\d)")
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
    return any(PRIVATE.search(t) or LONG_NUM.search(t) for t in {text, _INVISIBLE.sub("", text)})


def access_check(condition: str, helpers: tuple[str, ...] = ()) -> bool:
    """Whether a saved condition checks a role or permission, or calls a configured permission helper."""
    calls = _CALL.findall(QUOTED.sub("", condition)) if helpers else ()
    return bool(_ACCESS_CHECK.search(condition)) or any(fnmatchcase(c, h) for c in calls for h in helpers)


def printable(text: str) -> bool:
    return bool(text.strip()) and text.isprintable()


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
    if (
        len(text) > _LONGEST
        or private(_SPAN.sub(_range, text))
        or text.count('"') % 2
        or evidence_text(text) != text
    ):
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
    """Whether a value reads like a host, a network address or a phone number.

    A name with dots is a host only under an ending that networks use, or when it starts like a
    machine, so `orders.read`, `Node.js` and `.pdf` are not.
    """
    return bool(_ADDRESS.search(text) or _DIALLED.search(_SPAN.sub(_range, _DAY.sub("", text))))


def _range(match: re.Match[str]) -> str:
    """Nothing for a range such as `2023-2024` or `501-1000`, and the same text for a phone number.

    A number of six digits or more can be an identifier, so it counts only when it ends in 000.
    """
    low, high = int(match[1]), int(match[3])
    if low >= high or high > 99_999 and (high % 1_000 or 1 < low < 1_000):
        return match[0]
    years = all(1900 <= value < 2100 for value in (low, high))
    follows = low % 50 == 1 and high % 50 == 0
    return "" if match[2] != "-" or years or low % 10 == 0 or follows else match[0]


def _names_host(pattern: str) -> bool:
    """Whether a pattern spells out a host or most of an address, whatever else it accepts around it."""
    text = _ANY_CHARACTERS.sub("1" if _OCTETS.search(pattern) else " ", _ESCAPED.sub(_unescaped, pattern))
    return bool(_ADDRESS.search(re.sub(r"[()^$?*+]", "", text)))


def _unescaped(match: re.Match[str]) -> str:
    code = match[1] or match[2]
    return chr(int(code, 16)) if code else match[3] or match[4]


def _pattern(field: str, pattern: str) -> str:
    """A saved pattern. One that accepts only fixed text shows what `literal` would show of that text."""
    if private(pattern) or not _PATTERN.fullmatch(pattern):
        return "[withheld]"
    body = re.sub(r"^/(.*)/[a-z]*$", r"\1", pattern).replace("(?:", "(")
    if _names_host(body):
        return "[withheld]"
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
        _LITERAL.fullmatch(content)
        and (permission or rule_field and not contact(content))
        and not private(content)
    )
    return f'"{content}"' if plain else "?"


def _quoted(match: re.Match[str], authorize: bool) -> str:
    start, end = match.span()
    before, after = match.string[max(0, start - 200) : start], match.string[end : end + 200]
    value = match[0][1:-1]
    if authorize or _PERMISSION_ARG.search(before):
        return literal(value, permission=True)
    if _ROUTE_ARG.search(before):
        return literal(value, "pathname")
    if field := _FIELD_BEFORE.search(before) or _FIELD_AFTER.search(after):
        return literal(value, field[1])
    return "?"


def choices(value: str) -> str:
    """The listed values of an enum rule, with `?` for those that are not safe to show.

    The rule itself keeps each value as written, so a change to a hidden one still counts.
    """
    values = value.split("|")
    texts = list(dict.fromkeys(item if _shows(item) else "?" for item in values)) if all(values) else []
    text = "|".join(texts)
    return text if texts != ["?"] and readable(text) else ""


def _shows(value: str) -> bool:
    plain = value.strip() == value and len(value) <= 200 and '"' not in value and value.isprintable()
    return plain and bool(readable(value)) and not contact(value)


def describe_rule(field: str, kind: str, value: str) -> str:
    """One Constraint as Trace and the Context Packet both print it."""
    if kind in {"pattern", "regex"}:
        plain = value.removeprefix("@").strip('"') if value.endswith('"') else value
        return f"{_field(field)} {kind} {_pattern(field, plain)}"
    if kind == "enum":
        return f"{_field(field)} enum {choices(value) or 'condition withheld'}"
    value = QUOTED.sub(lambda match: _quoted(match, kind == "authorize"), value)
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


def _replaced(pattern: re.Pattern[str], text: str, new: str) -> str:
    """Replace each match, and look again as a reader sees the text, without its invisible characters.

    `clean` keeps those characters, because emoji and some scripts need them.
    """
    text = pattern.sub(new, text)
    for blank in ("", " "):
        seen = _INVISIBLE.sub(blank, text)
        if seen != text and pattern.search(seen):
            text = pattern.sub(new, seen)
    return text


def mask(text: str) -> str:
    return _replaced(_SECRET, clean(text), "[masked]")


# Lines of untrusted text shown in one block at most.
MAX_LINES = 55


def quoted_parts(text: str) -> list[str]:
    """Alternate prose and quoted values, starting and ending with prose."""
    start = 0
    parts: list[str] = []
    for match in _QUOTED_INPUT.finditer(text):
        if match[1]:
            parts.extend((text[start : match.start()], match[1]))
            start = match.end()
    return [*parts, text[start:]]


def fold_spaces(text: str) -> str:
    """Keep spaces inside quoted inputs while folding prose and line breaks."""
    parts = quoted_parts(" ".join(text.splitlines()))
    parts[::2] = [re.sub(r"\s+", " ", part) for part in parts[::2]]
    return "".join(parts).strip()


def assertion_line(text: str) -> str:
    """Unwrap a Playwright matcher call without reformatting the quoted values."""
    parts = quoted_parts(text)
    for i in range(0, len(parts), 2):
        parts[i] = re.sub(r"(?<=[(\[])\s*\n\s*|,?\s*\n\s*(?=[)\].])", "", parts[i])
    parts[1::2] = [r"\n".join(part.splitlines()) for part in parts[1::2]]
    return fold_spaces("".join(parts))


def spec_text(text: str, *, assertion: bool = False) -> str:
    """Text from a Playwright test as the Source Map saves it. Names of local files are withheld."""
    if _LOCAL_PATH.search(text) or private(text):
        return "[withheld]"
    return assertion_line(mask(text)) if assertion else mask(fold_spaces(text))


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
    return _replaced(_TAG, mask(text), "&lt;")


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


def each_text(value: object, change: Callable[[str], str], **fields: Callable[[str], str]) -> object:
    """Change every text value, applying any named field's formatter at every depth."""
    if isinstance(value, str):
        return change(value)
    if isinstance(value, dict):
        return {key: each_text(item, fields.get(key, change), **fields) for key, item in value.items()}
    return [each_text(item, change, **fields) for item in value] if isinstance(value, list | tuple) else value


def fence_json(value: object) -> str:
    """Fence structured data as valid JSON. Each text is redacted before encoding, never the JSON itself."""
    body = msgspec.json.encode(each_text(msgspec.to_builtins(value), evidence_text)).decode()
    return f"<untrusted_evidence>\n{body}\n</untrusted_evidence>"
