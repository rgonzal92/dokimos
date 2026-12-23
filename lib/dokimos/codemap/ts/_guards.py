"""Limits stated by hand-written TypeScript checks: ranges, dates, patterns and named comparisons."""

import itertools
import re
from collections.abc import Iterator

from ast_grep_py import SgNode

from dokimos.codemap import _limits
from dokimos.codemap.ts._behavior import properties
from dokimos.codemap.ts._inputs import _writes
from dokimos.codemap.ts._modules import expression_value, names
from dokimos.codemap.ts._requests import arguments
from dokimos.core.models import Symbol
from dokimos.core.obligations import stated_limit

_CHECK_NAME = re.compile(r"(?:is|has)?[vV]alid|(?:parse|assert|ensure|check|validate)(?:[A-Z]|$)")
_PARSE_NAME = re.compile(r"parse(?:[A-Z]|$)")
_VALID_NAME = re.compile(r"(?:(?:is|has)?[vV]alid|validate)(?:[A-Z]|$)")
_FAULT = re.compile(r"error|invalid|fail|reject|message|issue|problem|reason", re.I)
_TYPE_TEST = re.compile(r"\btypeof\s+\w|\bNumber\.is(?:Integer|SafeInteger|Finite|NaN)\(|\bisNaN\(")
_WHOLE = re.compile(r"/\^.*\$/[a-z]*", re.S)
_CONVERT = re.compile(r"Number|parseInt|parseFloat|Number\.parse(?:Int|Float)")
_ERROR_CALL = re.compile(r"(?:\w+\.)*(?:set\w*Errors?|(?:show|add|report)\w*Error|error)")
_DATE = re.compile(r"""new Date\(\s*["'](\d{4}-\d\d-\d\d)["']\s*\)""")
_TERM = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*")
_RESPONSE_FIELDS = frozenset({"status", "statusCode", "readyState"})
_REJECTED = frozenset({"null", "false", "undefined", "NaN"})
_BLANK = frozenset({'""', "''", "``", "null", "undefined", "false", "{}", "[]"})
_MESSAGES = frozenset({"string", "template_string", "new_expression"})
_LOOPS = frozenset("for_statement for_in_statement while_statement do_statement switch_statement".split())
_NESTED = frozenset("arrow_function function_expression function_declaration method_definition".split())


def limit(node: SgNode) -> str:
    """A number or a calendar date written in the source."""
    text = node.text()
    match = _DATE.fullmatch(text)
    return stated_limit(match[1] if match else text)


def states(root: SgNode) -> set[str]:
    """Component state, which holds what the user entered."""
    return {match["VALUE"].text() for match in root.find_all(pattern="const [$VALUE,$SET]=useState($$$)")}


def _own(body: SgNode, *, callbacks: bool = False) -> Iterator[SgNode]:
    """Everything one function runs itself, without the functions written inside it.

    `callbacks` adds the unnamed functions it passes to others, such as the body of a `map`.
    """

    def parts(node: SgNode) -> list[SgNode]:
        every = callbacks and node.kind() == "arguments"
        return [child for child in reversed(node.children()) if every or child.kind() not in _NESTED]

    waiting = parts(body)
    while waiting:
        yield (node := waiting.pop())
        waiting += parts(node)


def _answers(value: SgNode, *, choices: bool = True) -> Iterator[SgNode]:
    """The values an expression can give: both sides of `&&`, `||` and, with `choices`, of a ternary."""
    waiting = [value]
    while waiting:
        node = expression_value(waiting.pop())
        sides = _limits.operands(node)
        if sides and sides[1] in {"&&", "||", "??"}:
            waiting += [sides[2], sides[0]]
        elif choices and node.kind() == "ternary_expression":
            waiting += filter(None, (node.field("alternative"), node.field("consequence")))
        else:
            yield node


def _returned(node: SgNode) -> SgNode | None:
    return next(filter(SgNode.is_named, node.children()), None)


def _blank(value: SgNode) -> bool:
    """Whether an error is set to nothing. A choice between a message and nothing counts as blank."""
    if value.kind() == "object" and (parts := properties(value)):
        return all(node.text() in _BLANK for node in parts.values())
    return value.text() in _BLANK or value.kind() == "ternary_expression"


def _shows_error(branch: SgNode) -> bool:
    """Whether the branch itself reports an error. `setError("")` clears one instead."""
    for call in _own(branch):
        fn, args = call.field("function"), arguments(call)
        if call.kind() != "call_expression" or not fn or not _ERROR_CALL.fullmatch(fn.text()):
            continue
        clears = _blank(args[-1]) if args else fn.text().rpartition(".")[2].startswith("set")
        if not clears:
            return True
    return False


def _swallowed(node: SgNode, body: SgNode) -> bool:
    """Whether a `catch` in the same function ends what this branch throws without reporting it."""
    inner = node
    for parent in itertools.takewhile(lambda parent: parent != body, node.ancestors()):
        handler = parent.field("handler") if parent.kind() == "try_statement" else None
        if handler and parent.field("body") == inner:
            rethrows = any(step.kind() == "throw_statement" for step in _own(handler))
            if not rethrows and not _shows_error(handler):
                return True
        inner = parent
    return False


class _Checks:
    def __init__(self, fn: SgNode, body: SgNode, state: set[str], name: str) -> None:
        params = fn.field("parameters")
        found = [p.field("pattern") or p for p in params.children() if p.is_named()] if params else []
        found += [single] if (single := fn.field("parameter")) else []
        changed = _writes(body)
        self._body = body
        self._inputs = {name for p in found for name in names(p) if not changed[name]} | state
        self._nodes = list(_own(body))
        for node in self._nodes:
            if node.kind() == "variable_declarator" and (ident := node.field("name")):
                if changed[ident.text()] == 1 and self._converted(node.field("value")):
                    self._inputs.add(ident.text())
        self._read = _limits.Reader(self._field, limit, self._fact)
        self._tested = self._conditions()
        shape = fn.field("return_type")
        predicate = bool(shape and shape.kind() == "type_predicate_annotation")
        self._named = predicate or bool(_CHECK_NAME.match(name))
        self._valid = predicate or bool(_VALID_NAME.match(name) and not _FAULT.search(name))
        self._rejects = self._refusing(name)

    def _conditions(self) -> set[str]:
        """The names and paths that the function's own conditions compare."""
        tests = (n.field("condition") for n in (self._body, *self._nodes))
        named = {"identifier", "member_expression"}
        found = (node for test in tests if test for node in (test, *_own(test)))
        return {node.text() for node in found if node.kind() in named}

    def _refusing(self, name: str) -> frozenset[str]:
        """The empty answers that refuse an input. Beside a message, an empty answer accepts it instead."""
        block = self._body.kind() == "statement_block"
        values = [_returned(n) for n in self._nodes if n.kind() == "return_statement"]
        answers = [a for v in (values if block else [self._body]) if v for a in _answers(v)]
        if any(a.kind() in _MESSAGES for a in answers):
            return frozenset()
        if _PARSE_NAME.match(name) or self._named and any(map(self._given, answers)):
            return _REJECTED
        return frozenset({"false"}) if self._valid else frozenset()

    def _given(self, node: SgNode) -> bool:
        """Whether a value is the input that the conditions check, perhaps converted or trimmed."""
        fn = node.field("function") if node.kind() == "call_expression" else None
        source = fn.field("object") if fn else node
        if self._converted(node):
            source = arguments(node)[0]
        text = source.text() if source else ""
        return text in self._tested and text.partition(".")[0] in self._inputs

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

    def _decides(self, node: SgNode) -> bool:
        """Whether one part of a returned condition is a check, not a message or an unrelated value."""
        fn = node.field("function")
        if fn:
            return not _FAULT.search(fn.text())
        return node.kind() in {"binary_expression", "unary_expression"} or self._given(node)

    def returned(self, value: SgNode) -> Iterator[_limits.Rule]:
        """The limits in a returned condition. `days > 30` in a function that only sorts states none."""
        value = expression_value(value)
        if value.kind() != "ternary_expression":
            parts = list(_answers(value, choices=False)) if self._valid else []
            if parts and all(map(self._decides, parts)):
                yield from _limits.required(value, self._read)
            return
        test, kept, lost = (value.field(k) for k in ("condition", "consequence", "alternative"))
        if not test or not kept or not lost:
            return
        judged = self._named or _TYPE_TEST.search(test.text()) or _WHOLE.search(test.text())
        accepts = judged and self._given(kept) and lost.text() in _REJECTED
        if accepts or lost.text() in self._rejects and kept.text() not in _REJECTED:
            yield from _limits.required(test, self._read)

    def _refuses(self, branch: SgNode) -> bool:
        """Whether a branch throws, shows an error or, in a checking function, returns nothing."""
        steps = [branch]
        if branch.kind() == "statement_block":
            steps = [c for c in branch.children() if c.is_named() and c.kind() != "comment"]
        last = steps[-1] if steps else None
        if last and last.kind() == "throw_statement":
            return not _swallowed(branch, self._body)
        if not last or last.kind() != "return_statement":
            return False
        value = _returned(last)
        return bool(value and value.text() in self._rejects) or _shows_error(branch)

    def _always(self, node: SgNode) -> bool:
        """Whether the statement runs on every call, outside other branches and loops."""
        outer = itertools.takewhile(lambda parent: parent != self._body, node.ancestors())
        return all(parent.kind() in {"statement_block", "try_statement"} for parent in outer)

    def _accepts(self, node: SgNode) -> bool:
        """Whether a branch or loop can accept an input, so later checks see only some of the inputs."""
        refusing = self._rejects if self._named else _REJECTED
        values = (_returned(n) for n in _own(node) if n.kind() == "return_statement")
        return any(value.text() not in refusing for value in values if value)

    def rules(self) -> Iterator[_limits.Rule]:
        for node in self._nodes:
            if node.kind() == "return_statement" and (value := _returned(node)):
                yield from self.returned(value)
            elif node.kind() == "if_statement" and self._always(node):
                test, branch = node.field("condition"), node.field("consequence")
                if test and branch and self._refuses(branch):
                    yield from _limits.required(test, self._read, refused=True)
                elif self._accepts(node):
                    return
            elif node.kind() in _LOOPS and self._accepts(node):
                return


def _sum(node: SgNode) -> str:
    """A name or a plain sum of names and numbers, such as `days - grace`."""
    parts = []
    while (sides := _limits.operands(node)) and sides[1] in {"-", "+"}:
        parts += [_term(sides[2]), sides[1]]
        node = sides[0]
    parts.append(_term(node))
    return " ".join(reversed(parts)) if all(parts) else ""


def _term(node: SgNode) -> str:
    return node.text() if _TERM.fullmatch(node.text()) else stated_limit(node.text())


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
    checks = _Checks(fn, body, state, item.name)
    found = checks.rules() if body.kind() == "statement_block" else checks.returned(body)
    constants = (n for n in _own(body, callbacks=True) if n.kind() == "variable_declarator")
    item.rules.extend(_limits.settled([*found, *filter(None, map(_named_check, constants))]))
