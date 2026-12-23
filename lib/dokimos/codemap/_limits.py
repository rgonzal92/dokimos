"""Turn a comparison that accepts or refuses an input into the limits it states, for any parsed language."""

from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from typing import NamedTuple

from ast_grep_py import SgNode

type Rule = tuple[str, str, str]

_ACCEPTED = {">=": "min", "<=": "max", ">": "GreaterThan", "<": "LessThan"}
_REFUSED = {"<": "min", ">": "max", "<=": "GreaterThan", ">=": "LessThan"}
_MIRROR = {"<": ">", ">": "<", "<=": ">=", ">=": "<="}


class Reader(NamedTuple):
    """How one language names an input, writes a fixed limit and calls its other checks."""

    field: Callable[[SgNode], str]
    limit: Callable[[SgNode], str]
    fact: Callable[[SgNode], Rule | None]


def operands(node: SgNode) -> tuple[SgNode, str, SgNode] | None:
    left, operator, right = node.field("left"), node.field("operator"), node.field("right")
    if node.kind() != "binary_expression" or not left or not operator or not right:
        return None
    return left, operator.text(), right


def _inner(node: SgNode) -> SgNode:
    return next(c for c in node.children() if c.is_named() and c.kind() != "comment")


def required(node: SgNode, read: Reader, *, refused: bool = False) -> Iterator[Rule]:
    """What must hold for this condition to be true, or for it to be false when it refuses the input."""
    waiting = [(node, refused)]
    while waiting:
        node, refused = waiting.pop()
        kind = node.kind()
        if kind == "parenthesized_expression":
            waiting.append((_inner(node), refused))
        elif kind in {"unary_expression", "prefix_unary_expression"} and node.text().startswith("!"):
            waiting.append((_inner(node), not refused))
        elif sides := operands(node):
            if sides[1] == ("||" if refused else "&&"):
                waiting += [(sides[2], refused), (sides[0], refused)]
            elif rule := _bound(sides, read, _REFUSED if refused else _ACCEPTED):
                yield rule
        elif not refused and (found := read.fact(node)):
            yield found


def _bound(sides: tuple[SgNode, str, SgNode], read: Reader, names: dict[str, str]) -> Rule | None:
    left, operator, right = sides
    if operator not in _MIRROR:
        return None
    if (field := read.field(left)) and (limit := read.limit(right)):
        return field, names[operator], limit
    if (field := read.field(right)) and (limit := read.limit(left)):
        return field, names[_MIRROR[operator]], limit
    return None


def settled(rules: Iterable[Rule]) -> list[Rule]:
    """Each rule once. Two different limits for one field leave the real one unclear, so neither stays."""
    found = list(dict.fromkeys(rules))
    counts = Counter((field, rule) for field, rule, _ in found)
    return [rule for rule in found if counts[rule[:2]] == 1]
