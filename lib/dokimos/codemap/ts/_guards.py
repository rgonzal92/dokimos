"""Limits stated by hand-written TypeScript checks: ranges, dates, patterns and named comparisons."""

import itertools
import re
from collections.abc import Iterator

from ast_grep_py import SgNode

from dokimos.codemap import _limits
from dokimos.codemap.ts._inputs import _writes
from dokimos.codemap.ts._modules import expression_value, names
from dokimos.codemap.ts._requests import arguments
from dokimos.core.models import Symbol

_CHECK_NAME = re.compile(r"(?:is|has)?[vV]alid|(?:parse|assert|ensure|check|validate)(?:[A-Z]|$)")
_TYPE_TEST = re.compile(r"\btypeof\s+\w|\bNumber\.is(?:Integer|SafeInteger|Finite|NaN)\(|\bisNaN\(")
_WHOLE = re.compile(r"/\^.*\$/[a-z]*", re.S)
_CONVERT = re.compile(r"Number|parseInt|parseFloat|Number\.parse(?:Int|Float)")
_ERROR_CALL = re.compile(r"(?:\w+\.)*(?:set\w*Errors?|(?:show|add|report)\w*Error|error)")
_NUMBER = re.compile(r"-?(?:\d+|\d*\.\d+)")
_DATE = re.compile(r"""new Date\(\s*["'](\d{4}-\d\d-\d\d)["']\s*\)""")
_TERM = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*")
_RESPONSE_FIELDS = frozenset({"status", "statusCode", "readyState"})
_REJECTED = frozenset({"null", "false", "undefined", "NaN"})
_LOOPS = frozenset("for_statement for_in_statement while_statement do_statement switch_statement".split())
_NESTED = frozenset("arrow_function function_expression function_declaration method_definition".split())


def limit(node: SgNode) -> str:
    """A number or a calendar date written in the source."""
    text = node.text()
    if match := _DATE.fullmatch(text):
        return match[1]
    return text if _NUMBER.fullmatch(text) else ""


def states(root: SgNode) -> set[str]:
    """Component state, which holds what the user entered."""
    return {match["VALUE"].text() for match in root.find_all(pattern="const [$VALUE,$SET]=useState($$$)")}


def _own(body: SgNode, *, callbacks: bool = False) -> Iterator[SgNode]:
    """Everything one function runs itself, without the functions written inside it.

    `callbacks` adds the unnamed functions it passes to others, such as the body of a `map`.
    """
    for child in body.children():
        if child.kind() not in _NESTED or callbacks and body.kind() == "arguments":
            yield child
            yield from _own(child, callbacks=callbacks)


class _Checks:
    def __init__(self, fn: SgNode, body: SgNode, state: set[str]) -> None:
        params = fn.field("parameters")
        found = [p.field("pattern") or p for p in params.children() if p.is_named()] if params else []
        found += [single] if (single := fn.field("parameter")) else []
        changed = _writes(body)
        self._body = body
        self._inputs = {name for p in found for name in names(p) if not changed[name]} | state
        self._nodes = list(_own(body))
        for node in self._nodes:
            if node.kind() == "variable_declarator" and (name := node.field("name")):
                if changed[name.text()] == 1 and self._converted(node.field("value")):
                    self._inputs.add(name.text())
        self._read = _limits.Reader(self._field, limit, self._fact)

    def _converted(self, value: SgNode | None) -> bool:
        fn = value.field("function") if value and value.kind() == "call_expression" else None
        args = arguments(value) if value and fn and _CONVERT.fullmatch(fn.text()) else []
        return bool(args and args[0].text() in self._inputs)

    def _field(self, node: SgNode) -> str:
        path = node.text().split(".") if _TERM.fullmatch(node.text()) else [""]
        if path[0] not in self._inputs or path[-1] in _RESPONSE_FIELDS:
            return ""
        return path[-2] if len(path) > 1 and path[-1] == "length" else path[-1]

    def _fact(self, node: SgNode) -> _limits.Rule | None:
        fn, args = node.field("function"), arguments(node)
        field = self._field(args[0]) if fn and len(args) == 1 else ""
        if not fn or not field:
            return None
        if fn.text() in {"Number.isInteger", "Number.isSafeInteger"}:
            return field, "int", ""
        pattern, method = fn.field("object"), fn.field("property")
        if pattern and method and method.text() == "test" and _WHOLE.fullmatch(pattern.text()):
            return field, "regex", pattern.text()
        return None

    def _judges(self, node: SgNode, named: bool) -> bool:
        """Whether a returned condition decides if input is valid. `days > 30` alone only sorts it."""
        return named or bool(_TYPE_TEST.search(node.text()) or _WHOLE.search(node.text()))

    def returned(self, value: SgNode, named: bool) -> Iterator[_limits.Rule]:
        value = expression_value(value)
        if value.kind() != "ternary_expression":
            if self._judges(value, named):
                yield from _limits.required(value, self._read)
            return
        test, kept, lost = (value.field(k) for k in ("condition", "consequence", "alternative"))
        if test and kept and lost and lost.text() in _REJECTED:
            if self._judges(test, named) or kept.text() in self._inputs:
                yield from _limits.required(test, self._read)

    def _refuses(self, branch: SgNode, named: bool) -> bool:
        """Whether a branch throws, shows an error or, in a checking function, returns nothing."""
        steps = [branch]
        if branch.kind() == "statement_block":
            steps = [c for c in branch.children() if c.is_named() and c.kind() != "comment"]
        if not steps or steps[-1].kind() not in {"throw_statement", "return_statement"}:
            return False
        if steps[-1].kind() == "throw_statement":
            return True
        calls = [fn for s in steps for c in s.find_all(kind="call_expression") if (fn := c.field("function"))]
        returned = steps[-1].text().removeprefix("return").strip(" ;")
        return named and returned in _REJECTED or any(_ERROR_CALL.fullmatch(fn.text()) for fn in calls)

    def _always(self, node: SgNode) -> bool:
        """Whether the statement runs on every call, outside other branches and loops."""
        outer = itertools.takewhile(lambda parent: parent != self._body, node.ancestors())
        return all(parent.kind() in {"statement_block", "try_statement"} for parent in outer)

    def _accepts(self, node: SgNode) -> bool:
        """Whether a branch or loop can return a value, so later checks see only some of the inputs."""
        returns = [n for n in _own(node) if n.kind() == "return_statement"]
        return any(n.text().removeprefix("return").strip(" ;") not in _REJECTED | {""} for n in returns)

    def rules(self, named: bool) -> Iterator[_limits.Rule]:
        for node in self._nodes:
            if node.kind() == "return_statement" and (
                value := next(filter(SgNode.is_named, node.children()), None)
            ):
                yield from self.returned(value, named)
            elif node.kind() == "if_statement" and self._always(node):
                test, branch = node.field("condition"), node.field("consequence")
                if test and branch and self._refuses(branch, named):
                    yield from _limits.required(test, self._read, refused=True)
                elif self._accepts(node):
                    return
            elif node.kind() in _LOOPS and self._accepts(node):
                return


def _sum(node: SgNode) -> str:
    sides = _limits.operands(node)
    if sides and sides[1] in {"-", "+"}:
        left, right = _sum(sides[0]), _sum(sides[2])
        return f"{left} {sides[1]} {right}" if left and right else ""
    text = node.text()
    return text if _TERM.fullmatch(text) or _NUMBER.fullmatch(text) else ""


def _named_check(node: SgNode) -> _limits.Rule | None:
    """A constant that names one side of a fixed limit, such as `const late = days - grace >= 5`."""
    name, value = node.field("name"), node.field("value")
    sides = _limits.operands(value) if value else None
    if not name or not sides or sides[1] not in {"<", "<=", ">", ">="}:
        return None
    left, number = _sum(sides[0]), limit(sides[2])
    if not _TERM.match(left) or not number or left.endswith(".length") and number == "0":
        return None
    return name.text(), "when", f"{left} {sides[1]} {number}"


def rules(item: Symbol, fn: SgNode, state: set[str]) -> None:
    """Add the limits a function's own checks state about its inputs."""
    if not (body := fn.field("body")):
        return
    checks = _Checks(fn, body, state)
    returned = fn.field("return_type")
    named = bool(_CHECK_NAME.match(item.name) or returned and returned.kind() == "type_predicate_annotation")
    found = checks.rules(named) if body.kind() == "statement_block" else checks.returned(body, named)
    constants = (n for n in _own(body, callbacks=True) if n.kind() == "variable_declarator")
    item.rules.extend(_limits.settled([*found, *filter(None, map(_named_check, constants))]))
