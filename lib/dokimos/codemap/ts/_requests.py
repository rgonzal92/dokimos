"""The path and method of a `fetch` or `axios` call."""

import re
from collections.abc import Callable, Iterator

from ast_grep_py import SgNode

from dokimos.core.sanitize import PRIVATE

_PATH = re.compile(r"/[A-Za-z][\w.-]*(?:/(?:[\w.-]*|\{[A-Za-z_]\w*\}))*")
_BASE = re.compile(r"\$\{(\w+\.\w+)\}")
_ENCODERS = frozenset({"encodeURIComponent", "String"})


def arguments(node: SgNode) -> list[SgNode]:
    args = node.field("arguments")
    return [child for child in args.children() if child.is_named()] if args else []


def _parameter(node: SgNode) -> str:
    """An inserted value as `{id}`, named by the variable or last property that supplies it."""
    fn, args = node.field("function"), arguments(node)
    if fn and fn.text() in _ENCODERS and len(args) == 1:
        node = args[0]
    name = node.field("property") if node.kind() == "member_expression" else node
    return f"{{{name.text()}}}" if name and name.kind() in {"identifier", "property_identifier"} else "{}"


def _parts(node: SgNode, base: Callable[[str], str]) -> Iterator[str]:
    kind, operator = node.kind(), node.field("operator")
    left, right = node.field("left"), node.field("right")
    if kind == "string":
        yield node.text()[1:-1]
    elif kind == "template_string":
        for index, child in enumerate(node.children()):
            if child.kind() != "template_substitution":
                yield child.text() if child.is_named() else ""
            elif index == 1 and (match := _BASE.fullmatch(child.text())):
                yield base(match[1]) or _parameter(child.children()[1])
            else:
                yield _parameter(child.children()[1])
    elif kind == "binary_expression" and operator and operator.text() == "+" and left and right:
        yield from _parts(left, base)
        yield from _parts(right, base)
    else:
        yield _parameter(node)


def path(node: SgNode | None, base: Callable[[str], str]) -> str:
    """The path before any query, or `?` unless every part is plain text or one named value.

    `base` gives the known address a store field holds, which can only start the path.
    """
    if not node or node.kind() not in {"string", "template_string", "binary_expression"}:
        return "?"
    text = re.split("[?#]", "".join(_parts(node, base)), maxsplit=1)[0]
    return text if len(text) <= 98 and _PATH.fullmatch(text) and not PRIVATE.search(text) else "?"


def verb(name: str, args: list[SgNode]) -> str:
    found = "GET" if len(args) == 1 else "?"
    if name.startswith("axios."):
        found = name[6:].upper()
    elif len(args) > 1 and args[1].kind() == "object":
        options = args[1].children()
        if any(c.kind() == "spread_element" for c in options):
            return "?"
        methods = [
            c
            for c in options
            if c.kind() == "pair" and (k := c.field("key")) and k.text().strip("'\"") == "method"
        ]
        if len(methods) == 1 and (method := methods[0].field("value")) and method.kind() == "string":
            found = method.text()[1:-1].upper()
    return found if found in {"GET", "POST", "PUT", "PATCH", "DELETE"} else "?"
