"""What the Source Map asks a tester to consider, as typed data with identities that survive small edits."""

import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from datetime import date, timedelta
from decimal import Decimal
from typing import Literal, get_args

import msgspec
from blake3 import blake3

from dokimos.core.sanitize import EXPONENT, choices, fence_json, private, readable

DYNAMIC_CONTROL = "dynamic control or unsafe identity"
KEYWORD_GAP = "Gap: additional keyword matches omitted"
PARENT_INPUT_GAP = "Gap: additional parent inputs omitted"

type Kind = Literal["declaration", "rule", "prerequisite", "request", "effect", "condition", "display"]
_KINDS: tuple[Kind, ...] = get_args(Kind.__value__)
_LINE_MARK = re.compile(r"_L\d+_C\d+\b|(?<=\binput):\d+\b")
_THRESHOLD = re.compile(r"(?<![\w.])-?\d+(?:\.\d+)?(?![\w.])|[<>]=?")
_NUMBER = re.compile(r"-?\d{1,15}(?:\.\d{1,9})?")
_SCIENTIFIC = re.compile(rf"(?:{_NUMBER.pattern}|-?\.\d{{1,9}}){EXPONENT}\d{{1,2}}")
_DAY = re.compile(r"\d{4}-\d\d-\d\d")
_NAMED_CHECK = re.compile(rf"[\w.]+(?: [-+] [\w.]+)* ([<>]=?) ({_NUMBER.pattern}|{_DAY.pattern})")
_NUMERIC = {"step", "int", "positive"}
_TEXTUAL = {"regex", "pattern", "email", "url"}
_ENUM_SEEDS = 20


class TicketTerms(msgspec.Struct, frozen=True):
    """The words of a ticket. `explicit` holds what it names outright, `words` every other term."""

    query: str = ""
    explicit: tuple[str, ...] = ()
    words: tuple[str, ...] = ()


class InventoryLimits(msgspec.Struct, frozen=True):
    """How much one inventory holds. Tests and Findings are counted for each Page."""

    obligations: int = 150
    tests: int = 100
    findings: int = 20
    fixed_findings: int = 3
    details: bool = False


class EdgeSeed(msgspec.Struct, frozen=True):
    """A value worth trying. `case` is unique in its Obligation and survives a threshold edit."""

    case: str
    value: str = ""
    measure: str = ""
    status: Literal["UNCONFIRMED"] = "UNCONFIRMED"


class Obligation(msgspec.Struct, frozen=True, omit_defaults=True):
    """One thing to cover. `id` survives moved lines and threshold edits. `digest` follows the meaning.

    `also` names the other shown Pages that reach the same code.
    """

    id: str
    digest: str
    kind: Kind
    text: str
    source: str = ""
    also: tuple[str, ...] = ()
    seeds: tuple[EdgeSeed, ...] = ()


class ExistingTest(msgspec.Struct, frozen=True, omit_defaults=True):
    """One linked test. `more` counts assertions its summary leaves out."""

    file: str
    title: str
    line: int = 0
    revision: str = ""
    checks: tuple[str, ...] = ()
    more: int = 0


class KnownFinding(msgspec.Struct, frozen=True):
    id: str
    status: str
    severity: str
    title: str


class PageObligations(msgspec.Struct, frozen=True, omit_defaults=True):
    """One affected Page. `views` names the components on it that the lookup reached."""

    route: str
    reason: str = ""
    component: str = ""
    views: tuple[str, ...] = ()
    obligations: tuple[Obligation, ...] = ()
    tests: tuple[ExistingTest, ...] = ()
    findings: tuple[KnownFinding, ...] = ()
    samples: tuple[str, ...] = ()
    controls: tuple[str, ...] = ()
    frame: str = ""


class OmittedCounts(msgspec.Struct, frozen=True):
    pages: int = 0
    obligations: dict[str, int] = {}
    tests: int = 0
    findings: int = 0


class ObligationInventory(msgspec.Struct, frozen=True, tag_field="schema_version", tag=1):
    """Everything found for one request. `general` holds Obligations that no shown Page reaches."""

    generation: str = ""
    pages: tuple[PageObligations, ...] = ()
    general: tuple[Obligation, ...] = ()
    gaps: tuple[str, ...] = ()
    omitted: OmittedCounts = OmittedCounts()
    omitted_routes: tuple[str, ...] = ()


def _hash(*parts: object) -> str:
    return blake3(msgspec.json.encode(parts)).hexdigest()[:16]


def _stable(text: str) -> str:
    return " ".join(_LINE_MARK.sub("", text).split())


def obligation(
    kind: Kind, place: str, meaning: str, text: str, *, source: str = "", subject: str = ""
) -> Obligation:
    """Name one Obligation by where it is defined and its `subject`, or its meaning without thresholds."""
    meaning = _stable(meaning)
    key = _stable(subject) or _THRESHOLD.sub("~", meaning)
    return Obligation(_hash(kind, _stable(place), key), _hash(meaning), kind, text, source)


def with_hidden(item: Obligation, hidden: str) -> Obligation:
    """The Obligation with a digest that also follows what its text cannot show."""
    return msgspec.structs.replace(item, digest=_hash(item.digest, hidden)) if hidden else item


def in_form(item: Obligation, form_id: str) -> Obligation:
    """Keep a named form's rule and its suggestions together when controls move."""
    return msgspec.structs.replace(item, id=_hash(item.id, form_id)) if form_id else item


def numbered(base: str, position: int) -> str:
    """The ID of one of several Obligations that share `base`, by source order. The first keeps it."""
    return _hash(base, position) if position else base


def distinct[T](found: Iterable[tuple[T, Obligation]]) -> list[tuple[T, Obligation]]:
    """Drop exact repeats, then number different Obligations that share an ID in the order given."""
    groups: dict[str, dict[tuple[str, tuple[EdgeSeed, ...]], tuple[T, Obligation]]] = {}
    for key, item in found:
        groups.setdefault(item.id, {}).setdefault((item.digest, item.seeds), (key, item))
    return [
        (key, msgspec.structs.replace(item, id=numbered(item.id, n)))
        for group in groups.values()
        for n, (key, item) in enumerate(group.values())
    ]


def _shown(value: str) -> str:
    return readable(value) or "[withheld]"


def stated_limit(text: str) -> str:
    """A number or calendar date as every saved limit writes it, or nothing for any other text."""
    text = re.sub(r"^(-?)\.", r"\g<1>0.", text.strip())
    return text if _NUMBER.fullmatch(text) or _DAY.fullmatch(text) else ""


def calendar_day(text: str) -> date | None:
    """Accept a real YYYY-MM-DD date, excluding compact and week dates."""
    try:
        return date.fromisoformat(text) if _DAY.fullmatch(text) else None
    except ValueError:
        return None


def _limit(text: str) -> Decimal | None:
    """Bound the exponent before expanding, then apply the same precision limits as plain decimals."""
    if _NUMBER.fullmatch(text := text.strip()):
        return Decimal(text)
    if not _SCIENTIFIC.fullmatch(text) or private(text):
        return None
    value = Decimal(text)
    return value if _NUMBER.fullmatch(f"{value:f}") else None


def _measure(limit: Decimal, siblings: Mapping[str, str]) -> str:
    """Whether a limit counts characters. Extraction saves `minLength` and `min` as the same rule."""
    kind = siblings.get("type", "")
    if kind == "number" or siblings.keys() & _NUMERIC or limit < 0 or limit != int(limit):
        return "value"
    return "length" if kind or siblings.keys() & _TEXTUAL else "value or length"


def _bound(value: str, siblings: Mapping[str, str], outside: int, measure: str = "") -> list[EdgeSeed]:
    """The limit itself and the nearest value past it, below for -1 and above for 1."""
    if day := calendar_day(value):
        return _days(day, outside)
    if (limit := _limit(value)) is None:
        return []
    measure = measure or _measure(limit, siblings)
    step = _limit(siblings.get("step", "")) if measure == "value" else None
    past = limit + outside * (step if step is not None and step > 0 else 1)
    at = EdgeSeed("min" if outside < 0 else "max", _shown(f"{limit:f}"), measure)
    if past < 0 and measure == "length":
        return [at]
    beyond = EdgeSeed(
        "below" if outside < 0 else "above", _shown(f"{past:f}"), "value" if past < 0 else measure
    )
    return [beyond, at] if outside < 0 else [at, beyond]


def _days(limit: date, outside: int) -> list[EdgeSeed]:
    at = EdgeSeed("min" if outside < 0 else "max", limit.isoformat(), "date")
    if limit in {date.min, date.max}:
        return [at]
    past = (limit + timedelta(days=outside)).isoformat()
    return [EdgeSeed("below", past, "date"), at] if outside < 0 else [at, EdgeSeed("above", past, "date")]


def _excluded(value: str, siblings: Mapping[str, str]) -> list[EdgeSeed]:
    """The limit of a rule such as `GreaterThan 0`, which must itself be refused."""
    return [EdgeSeed("limit", _shown(value), "value")] if _limit(value) is not None else []


def _named_check(value: str, siblings: Mapping[str, str]) -> list[EdgeSeed]:
    """The values on each side of the point where a named comparison changes."""
    match = _NAMED_CHECK.fullmatch(value)
    return _bound(match[2], {}, -1 if match[1] in {">=", "<"} else 1, "value") if match else []


def _between(value: str, siblings: Mapping[str, str], measure: str) -> list[EdgeSeed]:
    low, _, high = value.partition(",")
    return [*_bound(low, siblings, -1, measure), *_bound(high, siblings, 1, measure)]


def _enum(value: str, _: Mapping[str, str]) -> list[EdgeSeed]:
    visible = choices(value)
    listed = [v for part in (visible or value).split("|") if (v := part.strip())]
    values = [item for item in listed if item != "?"]
    seeds = []
    for n, item in enumerate(values[:_ENUM_SEEDS], 1):
        text = item if visible else readable(item)
        seeds.append(EdgeSeed(f"valid:{text or n}", text or "[withheld]"))
    if len(values) > _ENUM_SEEDS:
        seeds.append(EdgeSeed("overflow", f"{len(values) - _ENUM_SEEDS} more listed values"))
    whole = values == listed
    return [*seeds, EdgeSeed("invalid", "a value outside the list")] if seeds and whole else seeds


def _format(value: str, siblings: Mapping[str, str]) -> list[EdgeSeed]:
    """Hints only. The pattern comes from untrusted source, so nothing here compiles or runs it."""
    return [EdgeSeed("match", "text that fits the pattern"), EdgeSeed("fail", "text that breaks the pattern")]


_SEEDERS: dict[str, Callable[[str, Mapping[str, str]], list[EdgeSeed]]] = {
    "min": lambda value, siblings: _bound(value, siblings, -1),
    "max": lambda value, siblings: _bound(value, siblings, 1),
    "InclusiveBetween": lambda value, siblings: _between(value, siblings, "value"),
    "Length": lambda value, siblings: _between(value, siblings, "length"),
    "GreaterThan": _excluded,
    "LessThan": _excluded,
    "when": _named_check,
    "enum": _enum,
    "required": lambda value, siblings: [EdgeSeed("empty")],
    **dict.fromkeys(("regex", "pattern", "email", "url"), _format),
}


def derive_seeds(rule: str, value: str, siblings: Mapping[str, str]) -> tuple[EdgeSeed, ...]:
    """Values on each side of one saved Constraint, given the field's other rules. None is a Requirement."""
    seeder = _SEEDERS.get(rule)
    return tuple(seeder(value, siblings)) if seeder else ()


def boundary_measure(seeds: tuple[EdgeSeed, ...], rule: str) -> str:
    """Use the limit's own unit, which can differ from the suggested value just beyond it."""
    return next((seed.measure for seed in seeds if seed.case == rule), "")


def arrange(
    inventory: ObligationInventory, found: Iterable[tuple[str, Obligation]], limits: InventoryLimits
) -> ObligationInventory:
    """Place each Obligation under its route, most useful kinds first, and count what the limit drops."""
    ranked = sorted(found, key=lambda pair: _KINDS.index(pair[1].kind))
    kept: dict[str, list[Obligation]] = {}
    for route, item in ranked[: limits.obligations]:
        kept.setdefault(route, []).append(item)
    dropped = Counter[str](item.kind for _, item in ranked[limits.obligations :])
    replace = msgspec.structs.replace
    return replace(
        inventory,
        pages=tuple(replace(p, obligations=tuple(kept.get(p.route, ()))) for p in inventory.pages),
        general=tuple(kept.get("", ())),
        omitted=replace(inventory.omitted, pages=len(inventory.omitted_routes), obligations=dict(dropped)),
    )


def render_inventory(inventory: ObligationInventory) -> str:
    """The whole inventory as redacted JSON in Fenced Output. Limits apply to entries, never to bytes."""
    return fence_json(inventory)
